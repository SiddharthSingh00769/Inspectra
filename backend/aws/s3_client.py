
"""
Optional S3 upload helpers for Inspectra. The backend stores files locally
under STORAGE_ROOT by default and mirrors reference images to S3 only when
INSPECTRA_STORAGE_MODE=s3.

Bucket and region come from the environment so other deployments (and
tests) need no code change:
    INSPECTRA_S3_BUCKET   default inspectra-pcb-storage-2026
    INSPECTRA_AWS_REGION  default AWS_REGION, then ap-south-1
"""

import os
import logging
import time
from functools import lru_cache
from pathlib import Path

import boto3
from boto3.exceptions import Boto3Error
from botocore.config import Config
from botocore.exceptions import (BotoCoreError, ClientError, ConnectionClosedError,
                                 ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError)

# Everything boto3 raises when a transfer fails.
S3_ERRORS = (ClientError, BotoCoreError, Boto3Error)
TRANSIENT_UPLOAD_ERRORS = (ConnectionClosedError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError)
logger = logging.getLogger("inspectra")

BUCKET_NAME = os.environ.get("INSPECTRA_S3_BUCKET", "inspectra-pcb-storage-2026")
AWS_REGION = os.environ.get(
    "INSPECTRA_AWS_REGION", os.environ.get("AWS_REGION", "ap-south-1")
)


@lru_cache(maxsize=2)
def client(live: bool = False):
    """The S3 client, created on first use (not at import)."""

    return boto3.client(
        "s3",
        region_name=AWS_REGION,
        config=Config(
            connect_timeout=3 if live else 5,
            read_timeout=8 if live else 30,
            retries={"max_attempts": 1 if live else 3, "mode": "standard"},
        ),
    )


def upload_file(local_path: str, s3_key: str, *, live: bool = False) -> str:
    """Upload a local file to the private Inspectra S3 bucket."""

    file_path = Path(local_path)

    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {local_path}")

    # The SDK already retries requests. If its retries are exhausted by a
    # transient connection failure, try the same object again before falling
    # back to the inspection's background retry. Reusing the key is safe.
    attempts = 1 if live else 3
    for attempt in range(attempts):
        try:
            storage = client(True) if live else client()
            storage.upload_file(str(file_path), BUCKET_NAME, s3_key)
            return f"s3://{BUCKET_NAME}/{s3_key}"
        except S3_ERRORS as error:
            cause = error
            transient = False
            seen = set()
            while cause is not None and id(cause) not in seen:
                seen.add(id(cause))
                if isinstance(cause, TRANSIENT_UPLOAD_ERRORS):
                    transient = True
                    break
                cause = cause.__cause__ or cause.__context__
            if not transient or attempt == attempts - 1:
                raise RuntimeError(f"S3 upload failed: {error}") from error
            delay = attempt + 1
            logger.warning("S3 connection interrupted uploading %s; retrying in %ss", s3_key, delay)
            time.sleep(delay)


def download_file(s3_key: str, local_path: str) -> str:
    """Download an S3 object to a local file."""

    destination = Path(local_path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    try:
        client().download_file(BUCKET_NAME, s3_key, str(destination))
        return str(destination)

    except S3_ERRORS as error:
        raise RuntimeError(f"S3 download failed: {error}") from error


def list_files(prefix: str) -> list:
    """List every key under an S3 prefix (all pages, not just 1000)."""

    try:
        paginator = client().get_paginator("list_objects_v2")

        return [
            item["Key"]
            for page in paginator.paginate(Bucket=BUCKET_NAME, Prefix=prefix)
            for item in page.get("Contents", [])
        ]

    except S3_ERRORS as error:
        raise RuntimeError(f"S3 listing failed: {error}") from error


def delete_file(s3_key: str) -> None:
    """Delete an S3 object."""

    try:
        client().delete_object(
            Bucket=BUCKET_NAME,
            Key=s3_key
        )

    except S3_ERRORS as error:
        raise RuntimeError(f"S3 deletion failed: {error}") from error
