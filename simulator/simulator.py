#!/usr/bin/env python3
"""Submit golden references and sequential photos to Inspectra over HTTP.

This is a client, not an inspection engine. In particular, a POST is never
repeated automatically: a lost response may conceal an accepted operation.
"""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass, field
import math
import mimetypes
import os
from pathlib import Path
import sys
import time
from typing import Callable
from urllib.parse import quote, urlsplit
from uuid import uuid4
import warnings

import requests
from PIL import Image, UnidentifiedImageError


HERE = Path(__file__).resolve().parent
EXTENSIONS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024  # Current backend default; it may be configured differently.


class SimulatorError(Exception):
    """A known failure for which the operator can choose whether to continue."""


class UnknownState(SimulatorError):
    """An operation may still be running or may have changed backend state."""


@dataclass(frozen=True)
class Registration:
    line: int
    board_type: str
    width_mm: float
    height_mm: float
    image: Path
    description: str = ""


@dataclass(frozen=True)
class Inspection:
    line: int
    pcb_id: str
    image: Path
    board_type: str
    delay_seconds: float


@dataclass
class InputRows:
    total: int = 0
    valid: list = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class Summary:
    total: int
    completed: int = 0
    passed: int = 0
    failed: int = 0
    review: int = 0
    unidentified: int = 0
    errors: int = 0
    upload_failures: int = 0
    not_processed: int = 0

    def print(self, elapsed: float) -> None:
        print("\n================ INSPECTION SUMMARY ================")
        for label, value in (
            ("Total queued PCBs", self.total), ("Completed inspections", self.completed),
            ("Passed", self.passed), ("Failed", self.failed), ("Review", self.review),
            ("Unidentified", self.unidentified), ("Execution errors", self.errors),
            ("Image upload failures", self.upload_failures),
            ("Not processed", self.not_processed),
        ):
            print(f"{label + ':':<25} {value}")
        print(f"Total client elapsed time: {elapsed:.1f} seconds")


def positive_number(value: str, label: str, *, allow_zero: bool = False) -> float:
    try:
        number = float(value)
    except (ValueError, TypeError) as exc:
        raise SimulatorError(f"{label} must be a number") from exc
    if not math.isfinite(number) or number < 0 or (not allow_zero and number == 0):
        raise SimulatorError(f"{label} must be {'non-negative' if allow_zero else 'positive'} and finite")
    return number


def validate_image(value: str, directory: Path) -> Path:
    if not value.strip():
        raise SimulatorError("image is required")
    candidate = Path(value.strip()).expanduser()
    path = candidate if candidate.is_absolute() else directory / candidate
    path = path.resolve()
    expected = EXTENSIONS.get(path.suffix.lower())
    if not expected:
        raise SimulatorError(f"unsupported image format: {path.name}; use JPG, PNG or WEBP")
    try:
        if not path.is_file():
            raise SimulatorError(f"image not found: {path}")
        size = path.stat().st_size
        if size == 0 or size > MAX_IMAGE_BYTES:
            raise SimulatorError(f"image must be non-empty and at most 15 MiB: {path}")
        # Verify the file structure and decode pixels; extension alone is insufficient.
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                if image.format != expected:
                    raise SimulatorError(f"image content does not match its extension: {path}")
                image.verify()
            with Image.open(path) as image:
                image.load()
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError,
            Image.DecompressionBombWarning) as exc:
        raise SimulatorError(f"image is unreadable or corrupted: {path}: {exc}") from exc
    return path


def read_rows(path: Path, required: set[str]) -> list[tuple[int, dict]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file)
            headers = reader.fieldnames
            if not headers:
                raise SimulatorError(f"CSV has no header: {path}")
            cleaned = [name.strip() if name else "" for name in headers]
            if len(set(cleaned)) != len(cleaned) or "" in cleaned:
                raise SimulatorError(f"CSV has duplicate or empty headers: {path}")
            missing = required - set(cleaned)
            if missing:
                raise SimulatorError(f"CSV {path} is missing columns: {', '.join(sorted(missing))}")
            reader.fieldnames = cleaned
            rows = []
            for row in reader:
                if None in row:
                    raise SimulatorError(f"CSV {path}, line {reader.line_num}: too many fields")
                if all(not (value or "").strip() for value in row.values()):
                    continue
                rows.append((reader.line_num, {key: (value or "").strip() for key, value in row.items()}))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise SimulatorError(f"Cannot read CSV {path}: {exc}") from exc
    if not rows:
        raise SimulatorError(f"CSV has no data rows: {path}")
    return rows


def read_registrations(path: Path, image_dir: Path) -> InputRows:
    rows = read_rows(path, {"board_type", "width_mm", "height_mm", "image"})
    result = InputRows(total=len(rows))
    used = set()
    for line, row in rows:
        try:
            name = row["board_type"]
            if not name:
                raise SimulatorError("board_type is required")
            key = name.casefold()
            if key in used:
                raise SimulatorError(f"duplicate board_type in CSV: {name}")
            used.add(key)
            description = row.get("description", "")
            if len(description) > 500:
                raise SimulatorError("description must be at most 500 characters")
            result.valid.append(Registration(
                line, name, positive_number(row["width_mm"], "width_mm"),
                positive_number(row["height_mm"], "height_mm"),
                validate_image(row["image"], image_dir), description,
            ))
        except SimulatorError as exc:
            result.errors.append(f"registration line {line}: {exc}")
    return result


def read_inspections(path: Path, image_dir: Path, default_delay: float,
                     override_delay: float | None) -> InputRows:
    rows = read_rows(path, {"pcb_id", "image", "board_type", "delay_seconds"})
    result = InputRows(total=len(rows))
    used = set()
    for line, row in rows:
        try:
            pcb_id, board_type = row["pcb_id"], row["board_type"]
            if not pcb_id or not board_type:
                raise SimulatorError("pcb_id and board_type are required")
            if pcb_id.casefold() in used:
                raise SimulatorError(f"duplicate simulator PCB ID: {pcb_id}")
            used.add(pcb_id.casefold())
            configured = positive_number(row["delay_seconds"], "delay_seconds", allow_zero=True) if row["delay_seconds"] else default_delay
            result.valid.append(Inspection(line, pcb_id, validate_image(row["image"], image_dir),
                                           board_type, override_delay if override_delay is not None else configured))
        except SimulatorError as exc:
            result.errors.append(f"inspection line {line}: {exc}")
    return result


def response_detail(response: requests.Response) -> str:
    try:
        data = response.json()
        detail = data.get("detail") if isinstance(data, dict) else None
        return str(detail)[:500] if detail is not None else f"HTTP {response.status_code}"
    except (ValueError, requests.exceptions.JSONDecodeError):
        return f"HTTP {response.status_code}"


class InspectraClient:
    def __init__(self, base_url: str, request_timeout: float, session: requests.Session | None = None):
        try:
            parts = urlsplit(base_url)
            host, port = parts.hostname, parts.port
        except ValueError as exc:
            raise SimulatorError(f"invalid backend URL: {exc}") from exc
        if parts.scheme not in ("http", "https") or not host or parts.username or parts.password or parts.query or parts.fragment or port == 0:
            raise SimulatorError("base URL must be an http(s) URL without credentials, query, or fragment")
        self.base_url = base_url.rstrip("/")
        self.request_timeout = request_timeout
        self.session = session or requests.Session()

    def close(self) -> None:
        self.session.close()

    def get(self, path: str, *, timeout: float | None = None) -> dict:
        try:
            response = self.session.get(self.base_url + path, timeout=timeout or self.request_timeout,
                                        allow_redirects=False)
        except requests.RequestException as exc:
            raise SimulatorError(f"GET {path} failed: {exc}") from exc
        if not 200 <= response.status_code < 300:
            raise SimulatorError(f"GET {path}: {response_detail(response)}")
        try:
            value = response.json()
        except ValueError as exc:
            raise SimulatorError(f"GET {path} returned invalid JSON") from exc
        if not isinstance(value, dict):
            raise SimulatorError(f"GET {path} returned an unexpected response")
        return value

    def post(self, path: str, *, fields: dict | None = None, image: Path | None = None,
             json_body: dict | None = None, mutating: bool = True, timeout: float | None = None) -> dict:
        file = None
        if image is not None:
            try:
                file = image.open("rb")
            except OSError as exc:
                raise SimulatorError(f"Cannot open image {image}: {exc}") from exc
        try:
            if image is None:
                response = self.session.post(self.base_url + path, json=json_body, data=fields,
                                             timeout=timeout or self.request_timeout, allow_redirects=False)
            else:
                response = self.session.post(
                    self.base_url + path, data=fields,
                    files={"file": (image.name, file, mimetypes.guess_type(image.name)[0] or "application/octet-stream")},
                    timeout=timeout or self.request_timeout, allow_redirects=False,
                )
        except (requests.RequestException, OSError) as exc:
            error = UnknownState if mutating else SimulatorError
            raise error(f"POST {path} failed or timed out; {'the backend may have accepted it; do not retry blindly' if mutating else 'no registration was submitted'}: {exc}") from exc
        finally:
            if file is not None:
                file.close()
        if not 200 <= response.status_code < 300:
            # A timeout, early-data rejection, or rate limit may come from an
            # intermediary after the origin accepted the request.
            definite_rejection = 400 <= response.status_code < 500 and response.status_code not in (408, 425, 429)
            error = SimulatorError if not mutating or definite_rejection else UnknownState
            raise error(f"POST {path}: {response_detail(response)} (HTTP {response.status_code})")
        try:
            value = response.json()
        except ValueError as exc:
            error = UnknownState if mutating else SimulatorError
            raise error(f"POST {path} succeeded but returned invalid JSON; outcome cannot be confirmed") from exc
        if not isinstance(value, dict):
            error = UnknownState if mutating else SimulatorError
            raise error(f"POST {path} returned an unexpected response; outcome cannot be confirmed")
        return value


def get_boards(client: InspectraClient) -> list[dict]:
    value = client.get("/boards?source=cloud")
    boards = value.get("boards")
    if not isinstance(boards, list) or any(not isinstance(board, dict) or not isinstance(board.get("board_id"), str)
                                           or not isinstance(board.get("board_name"), str) for board in boards):
        raise SimulatorError("GET /boards?source=cloud returned an invalid board list")
    return boards


def find_board(boards: list[dict], value: str) -> dict | None:
    by_id = [board for board in boards if board["board_id"].casefold() == value.casefold()]
    matches = by_id or [board for board in boards if board["board_name"].casefold() == value.casefold()]
    if len(matches) > 1:
        raise SimulatorError(f"PCB type '{value}' is ambiguous; use its exact backend board ID")
    return matches[0] if matches else None


def print_warnings(response: dict) -> None:
    values = response.get("warnings") or []
    if isinstance(values, list):
        for warning in values:
            print(f"  Warning: {warning}")


def preflight_inspections(rows: InputRows, boards: list[dict]) -> None:
    """Resolve every explicitly selected type before any photo is submitted."""
    valid = []
    for row in rows.valid:
        try:
            if row.board_type.upper() != "AUTO":
                board = find_board(boards, row.board_type)
                if board is None:
                    raise SimulatorError(f"PCB type '{row.board_type}' is not registered")
                if not board.get("golden"):
                    raise SimulatorError(f"PCB {board['board_id']} has no whole-board golden reference")
            valid.append(row)
        except SimulatorError as exc:
            rows.errors.append(f"inspection line {row.line}: {exc}")
    rows.valid = valid


def register_rows(client: InspectraClient, rows: list[Registration], boards: list[dict],
                  *, continue_on_error: bool, reuse_existing: bool) -> tuple[int, int, int]:
    registered = skipped = failed = 0
    for index, row in enumerate(rows, 1):
        print(f"\n[{index}/{len(rows)}] Registering {row.board_type}: {row.image.name}")
        try:
            existing = find_board(boards, row.board_type)
            if existing:
                exact_id = existing["board_id"].casefold() == row.board_type.casefold()
                try:
                    same_size = (math.isclose(float(existing["width_mm"]), row.width_mm, abs_tol=0.02) and
                                 math.isclose(float(existing["height_mm"]), row.height_mm, abs_tol=0.02))
                except (KeyError, ValueError, TypeError):
                    same_size = False
                if not same_size or not existing.get("golden"):
                    raise SimulatorError(f"existing {existing['board_id']} has different dimensions or no whole-board golden reference")
                if not exact_id and not reuse_existing:
                    raise SimulatorError(f"name matches existing {existing['board_id']}, but the API cannot verify that the source image is identical. Verify it, then use --reuse-existing or put the exact board ID in board_type")
                print(f"  Reusing existing {existing['board_id']} ({existing['board_name']}); source-image identity is not verified by the API.")
                skipped += 1
                continue

            fields = {"width_mm": str(row.width_mm), "height_mm": str(row.height_mm)}
            report = client.post("/boards/golden/analyze", fields=fields, image=row.image, mutating=False)
            print_warnings(report)
            if report.get("ready") is not True:
                raise SimulatorError(f"golden image is not ready: {report.get('plan_error') or 'backend analysis did not approve it'}")
            similar = report.get("similar_designs")
            if not isinstance(similar, list):
                raise SimulatorError("golden analysis did not provide its duplicate-check results")
            likely = [item for item in similar if isinstance(item, dict) and item.get("likely_same_design")]
            if likely:
                names = ", ".join(str(item.get("board_id", "unknown")) for item in likely)
                raise SimulatorError(f"backend reports a likely duplicate design ({names}); verify the reference before registering")
            fields["board_name"] = row.board_type
            if row.description:
                fields["description"] = row.description
            created = client.post("/boards/golden", fields=fields, image=row.image)
            if not isinstance(created.get("board_id"), str) or not created["board_id"]:
                raise UnknownState("registration response omitted board_id; the board may have been created")
            if not isinstance(created.get("board_name"), str):
                raise UnknownState(f"registration {created['board_id']} returned an incomplete board record; verify it before continuing")
            boards.append(created)
            registered += 1
            print(f"  Registered: {created['board_name']} -> {created['board_id']}")
            print_warnings(created)
        except UnknownState:
            raise
        except SimulatorError as exc:
            failed += 1
            print(f"  ERROR: {exc}")
            if not continue_on_error:
                break
    return registered, skipped, failed


def poll_inspection(client: InspectraClient, inspection_id: str, deadline: float,
                    *, interval: float, monotonic: Callable = time.monotonic,
                    sleep: Callable = time.sleep) -> dict:
    path = "/inspections/" + quote(inspection_id, safe="")
    last_error = None
    last_status = None
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            state = ("the last reported inspection decision was complete, but the image upload outcome is unconfirmed"
                     if last_status == "done" else "its current state is unknown")
            raise UnknownState(f"inspection {inspection_id} timed out; {state}. Check it before starting another PCB" + (f" (last error: {last_error})" if last_error else ""))
        try:
            result = client.get(path, timeout=min(client.request_timeout, remaining))
        except SimulatorError as exc:
            last_error = str(exc)
        else:
            if result.get("inspection_id") != inspection_id:
                raise UnknownState(f"status response did not match {inspection_id}; stop and verify the inspection")
            status = result.get("status")
            last_status = status
            if status == "done":
                if result.get("decision") not in ("PASS", "FAIL", "REVIEW"):
                    raise UnknownState(f"inspection {inspection_id} is done but its decision is missing or unknown")
                # The manual photo queue also waits for the annotated image's
                # upload outcome, which is recorded after the decision.
                image = result.get("stitched_image")
                if image is not None:
                    if not isinstance(image, dict) or image.get("status") not in ("uploaded", "failed"):
                        raise UnknownState(f"inspection {inspection_id} has an unknown image upload status")
                    return result
            if status == "error":
                return result
            if status not in ("receiving", "inspecting", "done"):
                raise UnknownState(f"inspection {inspection_id} returned unknown state {status!r}; stop and verify it")
            last_error = None
        remaining = deadline - monotonic()
        if remaining > 0:
            sleep(min(interval, remaining))


def start_batch(client: InspectraClient, total: int) -> str | None:
    try:
        response = client.post("/photo-progress/batches", json_body={"total": total})
        batch_id = response.get("batch_id")
        if not isinstance(batch_id, str) or not batch_id:
            raise SimulatorError("backend did not return a batch ID")
        return batch_id
    except SimulatorError as exc:
        # Batch creation cannot start a PCB inspection. Match the manual page's
        # best-effort counter behaviour and continue without a batch ID.
        print(f"Warning: shared dashboard counter unavailable ({exc}); inspections will continue.")
        return None


def inspect_rows(client: InspectraClient, rows: InputRows, boards: list[dict], *,
                 continue_on_error: bool, inspection_timeout: float, poll_interval: float,
                 sleep: Callable = time.sleep, monotonic: Callable = time.monotonic) -> Summary:
    summary = Summary(total=rows.total, errors=len(rows.errors))
    started = monotonic()
    processed = 0
    in_flight = False
    try:
        batch_id = start_batch(client, len(rows.valid)) if rows.valid else None
        for index, row in enumerate(rows.valid):
            print(f"\n[{index + 1}/{len(rows.valid)}] PCB: {row.pcb_id} | Image: {row.image.name} | Type: {row.board_type}")
            terminal = False
            try:
                fields = {"progress_token": uuid4().hex}
                if batch_id:
                    fields.update({"batch_id": batch_id, "batch_item": str(index)})
                if row.board_type.upper() != "AUTO":
                    board = find_board(boards, row.board_type)
                    if board is None:
                        raise SimulatorError(f"PCB type '{row.board_type}' is not registered")
                    if not board.get("golden"):
                        raise SimulatorError(f"PCB {board['board_id']} has no whole-board golden reference")
                    fields["board_id"] = board["board_id"]
                    print(f"  Selected design: {board['board_name']} ({board['board_id']})")
                deadline = monotonic() + inspection_timeout
                print("  Uploading photo and starting the existing inspection workflow...")
                in_flight = True
                try:
                    response = client.post("/inspections/from-photo", fields=fields, image=row.image,
                                           timeout=min(client.request_timeout, inspection_timeout))
                except UnknownState as exc:
                    raise UnknownState(f"{exc}; progress token: {fields['progress_token']}") from exc
                print_warnings(response)
                result = response.get("result")
                if not isinstance(result, dict):
                    raise UnknownState("photo response omitted identification result; an inspection may have started")
                identification = result.get("result")
                inspection_id = response.get("inspection_id")
                print(f"  Identification: {identification or 'not supplied'} | Identification ID: {response.get('identification_id') or 'not supplied'}")
                if inspection_id is None and identification in ("UNKNOWN", "UNCERTAIN"):
                    in_flight = False
                    summary.unidentified += 1
                    processed += 1
                    terminal = True
                    print("  No inspection started: PCB was not identified confidently.")
                else:
                    if not isinstance(inspection_id, str) or not inspection_id or identification not in ("MATCH", "SKIPPED"):
                        raise UnknownState("photo response did not confirm an inspection ID and valid identification; stop and verify it")
                    print(f"  Inspection ID: {inspection_id} | Board ID: {response.get('board_id') or result.get('board_id') or 'not supplied'}")
                    print("  Waiting for terminal inspection status...")
                    result = poll_inspection(client, inspection_id, deadline, interval=poll_interval,
                                             monotonic=monotonic, sleep=sleep)
                    in_flight = False
                    terminal = True
                    processed += 1
                    if result["status"] == "error":
                        summary.errors += 1
                        print(f"  Inspection error: {result.get('error') or 'no details supplied'}")
                        if not continue_on_error:
                            break
                    else:
                        decision = result["decision"]
                        summary.completed += 1
                        if decision == "PASS": summary.passed += 1
                        elif decision == "FAIL": summary.failed += 1
                        else: summary.review += 1
                        print(f"  Result: {decision}")
                        if isinstance(result.get("defects"), list):
                            print(f"  AI-classified defects: {len(result['defects'])}")
                        if isinstance(result.get("cv_candidates"), list):
                            print(f"  OpenCV visual differences: {len(result['cv_candidates'])}")
                        timings = result.get("timings")
                        if isinstance(timings, dict) and isinstance(timings.get("total_inspection_ms"), (int, float)):
                            print(f"  Backend inspection time: {timings['total_inspection_ms'] / 1000:.2f} seconds")
                        image = result.get("stitched_image")
                        print(f"  Annotated image upload: {image.get('status', 'unknown') if isinstance(image, dict) else 'pending or not reported'}")
                        if isinstance(image, dict) and image.get("status") == "failed":
                            summary.upload_failures += 1
                            print("  ERROR: image upload failed; the existing backend retry mechanism may retry it.")
                            if not continue_on_error:
                                break
            except UnknownState as exc:
                in_flight = False
                summary.errors += 1
                processed += 1
                print(f"  STOP: {exc}")
                print("  No further PCB will be submitted, even with --continue-on-error.")
                break
            except SimulatorError as exc:
                in_flight = False
                summary.errors += 1
                processed += 1
                print(f"  ERROR: {exc}")
                if not continue_on_error:
                    break
            if terminal and index + 1 < len(rows.valid) and row.delay_seconds:
                print(f"  Waiting {row.delay_seconds:g} seconds before the next PCB...")
                sleep(row.delay_seconds)
    except KeyboardInterrupt:
        if in_flight:
            summary.errors += 1
            processed += 1
            print("\nInterrupted. A submitted inspection may still be running; check its ID before restarting the queue.")
        else:
            print("\nInterrupted before the next inspection was submitted.")
        raise
    finally:
        summary.not_processed = max(0, rows.total - len(rows.errors) - processed)
        summary.print(monotonic() - started)
    return summary


def read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        result = {}
        for line_no, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise SimulatorError(f"{path}:{line_no}: expected NAME=value")
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if not key:
                raise SimulatorError(f"{path}:{line_no}: missing setting name")
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                value = value[1:-1]
            result[key] = value
        return result
    except (OSError, UnicodeError) as exc:
        raise SimulatorError(f"Cannot read configuration {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    try:
        file_env = read_env_file(HERE / ".env")
        def setting(name: str, fallback: str) -> str:
            return os.environ.get(name, file_env.get(name, fallback))

        parser = argparse.ArgumentParser(description="Sequential external client for the existing Inspectra API")
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--register", action="store_true", help="register golden references from CSV")
        mode.add_argument("--inspect", action="store_true", help="run the sequential photo queue")
        mode.add_argument("--all", action="store_true", help="register references, then inspect")
        parser.add_argument("--base-url", default=setting("INSPECTRA_BASE_URL", "http://localhost:8000"))
        parser.add_argument("--registration", type=Path, default=HERE / "registration.csv")
        parser.add_argument("--queue", type=Path, default=HERE / "inspection_queue_type_provided.csv")
        parser.add_argument("--golden-dir", type=Path, default=HERE / "golden_images")
        parser.add_argument("--inspection-dir", type=Path, default=HERE / "inspection_images_type_provided")
        parser.add_argument("--request-timeout", default=setting("REQUEST_TIMEOUT_SECONDS", "120"))
        parser.add_argument("--inspection-timeout", default=setting("INSPECTION_TIMEOUT_SECONDS", "300"))
        parser.add_argument("--poll-interval", default=setting("POLL_INTERVAL_SECONDS", "2"))
        parser.add_argument("--default-delay", default=setting("DEFAULT_DELAY_SECONDS", "3"))
        parser.add_argument("--delay", default=None, help="override each CSV inter-PCB delay in seconds")
        parser.add_argument("--dry-run", action="store_true", help="validate local inputs without network requests")
        parser.add_argument("--continue-on-error", action="store_true", help="continue after known, safe errors")
        parser.add_argument("--reuse-existing", action="store_true", help="reuse a uniquely named board only after manually verifying its golden reference")
        args = parser.parse_args(argv)

        request_timeout = positive_number(args.request_timeout, "request timeout")
        inspection_timeout = positive_number(args.inspection_timeout, "inspection timeout")
        poll_interval = positive_number(args.poll_interval, "poll interval")
        default_delay = positive_number(args.default_delay, "default delay", allow_zero=True)
        override_delay = positive_number(args.delay, "delay", allow_zero=True) if args.delay is not None else None
        # Validate URL locally even in dry-run; constructing a session sends no requests.
        client = InspectraClient(args.base_url, request_timeout)
        try:
            registrations = read_registrations(args.registration, args.golden_dir) if args.register or args.all else None
            inspections = read_inspections(args.queue, args.inspection_dir, default_delay, override_delay) if args.inspect or args.all else None
            invalid = (registrations.errors if registrations else []) + (inspections.errors if inspections else [])
            print("\n================ INSPECTRA SIMULATOR ================")
            print(f"Backend: {client.base_url} | Mode: {'register + inspect' if args.all else 'register' if args.register else 'inspect'}")
            for error in invalid:
                print(f"Input error: {error}")
            if args.dry_run:
                print(f"Dry run only: {len(registrations.valid) if registrations else 0} valid registrations; {len(inspections.valid) if inspections else 0} valid inspections. No network requests were sent. Registered board types and image suitability were not checked by the backend.")
                return 1 if invalid else 0
            if invalid and (not args.continue_on_error or (args.all and registrations and registrations.errors)):
                print("Stopped before any submissions. Fix the CSV or use --continue-on-error for safe, independent rows.")
                if inspections:
                    Summary(total=inspections.total, errors=len(inspections.errors),
                            not_processed=len(inspections.valid)).print(0)
                return 1
            if not (registrations and registrations.valid) and not (inspections and inspections.valid):
                print("No valid rows to process.")
                return 1
            try:
                health = client.get("/health")
                if health.get("status") != "healthy":
                    raise SimulatorError("backend health is not healthy")
                boards = get_boards(client)
                registration_errors = bool(registrations and registrations.errors)
                if registrations:
                    registered, skipped, failed = register_rows(client, registrations.valid, boards,
                        continue_on_error=args.continue_on_error, reuse_existing=args.reuse_existing)
                    registration_errors = registration_errors or bool(failed)
                    not_attempted = len(registrations.valid) - registered - skipped - failed
                    print(f"\nRegistration summary: {registered} registered, {skipped} reused, "
                          f"{failed + len(registrations.errors)} errors, {not_attempted} not attempted.")
                    if registration_errors and args.all:
                        print("Registration did not fully succeed; inspection phase will not start.")
                        if inspections:
                            Summary(total=inspections.total, errors=len(inspections.errors),
                                    not_processed=len(inspections.valid)).print(0)
                        return 1
                if inspections:
                    # Refresh cloud boards before inspection, including any just registered.
                    boards = get_boards(client)
                    before = len(inspections.errors)
                    preflight_inspections(inspections, boards)
                    for error in inspections.errors[before:]:
                        print(f"Input error: {error}")
                    if inspections.errors and not args.continue_on_error:
                        print("Stopped before submitting any inspection photos.")
                        Summary(total=inspections.total, errors=len(inspections.errors),
                                not_processed=len(inspections.valid)).print(0)
                        return 1
                    summary = inspect_rows(client, inspections, boards, continue_on_error=args.continue_on_error,
                                           inspection_timeout=inspection_timeout, poll_interval=poll_interval)
                    return 1 if summary.errors or summary.upload_failures or summary.unidentified or summary.not_processed else 0
                return 1 if registration_errors else 0
            except UnknownState as exc:
                print(f"STOP: {exc}. Verify the backend before trying again.")
                return 2
            except SimulatorError as exc:
                print(f"ERROR: {exc}")
                return 1
        finally:
            client.close()
    except SimulatorError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped by user. A submitted operation may still be running; verify its state before retrying.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
