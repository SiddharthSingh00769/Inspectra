"""
AWS IoT Core MQTT link for inspection results (optional).

Off unless INSPECTRA_IOT_ENABLED=1. When on, the backend:

- publishes one message per completed inspection (its verdict) to
  {topic_prefix}/{inspection_id}/result, QoS 1;
- subscribes to {topic_prefix}/+/result through IoT Core and keeps the
  messages it actually receives back, so the dashboard shows what went
  through AWS, not what was sent.

Authentication is SigV4 over MQTT-on-WebSockets with the default AWS
credential chain (local AWS CLI credentials now; an EC2 instance role
later). No IoT thing, certificate or policy is needed, only IAM
permissions for iot:Connect / Publish / Subscribe / Receive.

Never raises into the caller: a broken or missing IoT connection never
changes an inspection, and S3 / DynamoDB are not touched here.

Settings (environment):
  INSPECTRA_IOT_ENABLED       1 to turn on (default off)
  INSPECTRA_IOT_ENDPOINT      ...-ats.iot.<region>.amazonaws.com
                              (default: looked up with iot:DescribeEndpoint)
  INSPECTRA_IOT_REGION        default ap-southeast-2
  INSPECTRA_IOT_TOPIC_PREFIX  default inspectra/inspections
  INSPECTRA_IOT_CLIENT_ID     default inspectra-backend-<host>-<pid>
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Optional

from backend.services.verdict import normalize_verdict

logger = logging.getLogger("inspectra.iot")

MAX_MESSAGES = 500


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class IotLink:
    def __init__(self, env: Optional[dict] = None):
        env = os.environ if env is None else env
        self.enabled = env.get("INSPECTRA_IOT_ENABLED", "").strip().lower() in ("1", "true", "yes")
        self.region = env.get("INSPECTRA_IOT_REGION", "ap-southeast-2")
        self.endpoint = env.get("INSPECTRA_IOT_ENDPOINT") or None
        self.topic_prefix = env.get("INSPECTRA_IOT_TOPIC_PREFIX", "inspectra/inspections").rstrip("/")
        self.client_id = env.get("INSPECTRA_IOT_CLIENT_ID") or (
            f"inspectra-backend-{socket.gethostname()}-{os.getpid()}"
        )
        self.connection = None
        self.connected = False
        self.last_error: Optional[str] = None
        self.reconnects = 0
        self.published = 0
        self.duplicates = 0
        # message_id -> received message (newest last); duplicates dropped.
        self._messages: "OrderedDict[str, dict]" = OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------ topics

    def result_topic(self, inspection_id: str) -> str:
        return f"{self.topic_prefix}/{inspection_id}/result"

    @property
    def subscription(self) -> str:
        return f"{self.topic_prefix}/+/result"

    # ------------------------------------------------------------ connection

    def start(self) -> None:
        """Connects in the background (startup never waits for AWS)."""
        if not self.enabled:
            return
        threading.Thread(target=self._connect, name="inspectra-iot", daemon=True).start()

    def _connect(self) -> None:
        try:
            from awscrt import auth, mqtt
            from awsiot import mqtt_connection_builder

            if not self.endpoint:
                import boto3

                self.endpoint = boto3.client("iot", region_name=self.region).describe_endpoint(
                    endpointType="iot:Data-ATS"
                )["endpointAddress"]

            self.connection = mqtt_connection_builder.websockets_with_default_aws_signing(
                endpoint=self.endpoint,
                region=self.region,
                credentials_provider=auth.AwsCredentialsProvider.new_default_chain(),
                client_id=self.client_id,
                # The broker keeps the subscription and QoS 1 messages
                # across short disconnects.
                clean_session=False,
                keep_alive_secs=30,
                on_connection_interrupted=self._on_interrupted,
                on_connection_resumed=self._on_resumed,
            )
            self.connection.connect().result(timeout=20)
            self._subscribe(mqtt)
            self.connected = True
            self.last_error = None
            logger.info("IoT Core connected: %s as %s, subscribed to %s",
                        self.endpoint, self.client_id, self.subscription)
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            self.connected = False
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.error("IoT Core connection failed (inspections are unaffected): %s", self.last_error)

    def _subscribe(self, mqtt) -> None:
        future, _ = self.connection.subscribe(
            topic=self.subscription, qos=mqtt.QoS.AT_LEAST_ONCE, callback=self._on_message
        )
        future.result(timeout=20)

    def _on_interrupted(self, connection, error, **kwargs) -> None:
        self.connected = False
        self.last_error = f"interrupted: {error}"
        logger.warning("IoT Core connection interrupted: %s (the SDK reconnects)", error)

    def _on_resumed(self, connection, return_code, session_present, **kwargs) -> None:
        self.connected = True
        self.reconnects += 1
        self.last_error = None
        logger.info("IoT Core connection resumed (session present: %s)", session_present)
        if not session_present:
            # The broker forgot the subscription: subscribe again.
            try:
                from awscrt import mqtt

                self._subscribe(mqtt)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"resubscribe failed: {exc}"
                logger.error("IoT Core resubscribe failed: %s", exc)

    def stop(self) -> None:
        if self.connection is not None:
            try:
                self.connection.disconnect().result(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        self.connected = False

    # ------------------------------------------------------------ publish

    @staticmethod
    def result_message(inspection: dict) -> dict:
        """The message for a completed inspection. message_id is the same
        for the same result, so a republished result is a duplicate."""
        inspection = normalize_verdict(inspection)
        decision = inspection.get("decision")
        if decision not in ("PASS", "FAIL"):
            raise ValueError("Only a completed PASS or FAIL can be sent to the sorter")
        message = {
            "message_id": f"{inspection['inspection_id']}:{inspection.get('completed_at')}",
            "inspection_id": inspection["inspection_id"],
            "board_id": inspection.get("board_id"),
            "decision": decision,
            **({"failure_stage": inspection.get("failure_stage"),
                "failure_reason": inspection["failure_reason"]}
               if decision == "FAIL" and inspection.get("failure_reason") else {}),
            "tray": decision,
            "completed_at": inspection.get("completed_at"),
            "published_at": _now(),
            "source": "inspectra-backend",
        }
        # The ESP32 discards payloads over 1536 bytes. Keep the full reason
        # in History and shorten only the MQTT copy for long diagnostics.
        if "failure_reason" in message and len(json.dumps(message)) > 1536:
            reason = message["failure_reason"]
            message["failure_reason"] = "..."
            budget = 1536 - len(json.dumps(message))
            if budget < 0:
                raise ValueError("Inspection metadata exceeds ESP32 message limit")
            while len(json.dumps(reason)) - 2 > budget:
                reason = reason[:len(reason) * 3 // 4]
            message["failure_reason"] = reason + "..."
        return message

    def publish_result(self, inspection: dict) -> Optional[dict]:
        """Publishes the inspection's verdict; returns the message, or None
        when off or not connected. Never raises, never blocks."""
        if not self.enabled or self.connection is None:
            return None
        try:
            from awscrt import mqtt

            message = self.result_message(inspection)
            self.connection.publish(
                topic=self.result_topic(inspection["inspection_id"]),
                payload=json.dumps(message),
                qos=mqtt.QoS.AT_LEAST_ONCE,
            )
            self.published += 1
            return message
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            self.last_error = f"publish failed: {exc}"
            logger.error("IoT publish of %s failed: %s", inspection.get("inspection_id"), exc)
            return None

    # ------------------------------------------------------------ receive

    def _on_message(self, topic, payload, dup=False, qos=None, retain=False, **kwargs) -> None:
        try:
            body = json.loads(payload)
        except (ValueError, TypeError):
            logger.warning("IoT message on %s is not JSON; ignored", topic)
            return
        parts = topic.split("/")
        topic_inspection = parts[-2] if len(parts) >= 2 else None
        message_id = body.get("message_id") or f"{topic}:{body.get('published_at')}"
        with self._lock:
            if message_id in self._messages:
                # QoS 1 redelivery or a republished result.
                self._messages[message_id]["duplicates"] += 1
                self.duplicates += 1
                return
            self._messages[message_id] = {
                "topic": topic,
                "payload": body,
                "received_at": _now(),
                # The inspection ID in the topic and in the payload agree.
                "inspection_id_matches": topic_inspection == body.get("inspection_id"),
                "duplicates": 0,
            }
            while len(self._messages) > MAX_MESSAGES:
                self._messages.popitem(last=False)

    def messages(self, inspection_id: Optional[str] = None) -> list[dict]:
        with self._lock:
            items = list(self._messages.values())
        if inspection_id:
            items = [m for m in items if m["payload"].get("inspection_id") == inspection_id]
        return items

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "connected": self.connected,
            "endpoint": self.endpoint,
            "region": self.region,
            "client_id": self.client_id,
            "subscription": self.subscription if self.enabled else None,
            "published": self.published,
            "received": len(self._messages),
            "duplicates_dropped": self.duplicates,
            "reconnects": self.reconnects,
            "last_error": self.last_error,
        }


link = IotLink()
