
"""
S3 storage helpers for Inspectra. main.py keeps its images under
STORAGE_ROOT; this module uploads files that must leave the machine, such
as the machine-node CSV logs (services/machine_event_storage.py).

Every helper raises RuntimeError when the S3 operation did not succeed,
whatever boto3 raised (an AWS error, no network or credentials, a failed
multipart upload), so a caller never reports success it did not get.

Bucket and region come from the environment so other deployments (and
tests) need no code change:
    INSPECTRA_S3_BUCKET   default inspectra-pcb-storage-2026
    INSPECTRA_AWS_REGION  default AWS_REGION, then ap-south-1
"""

import os
from functools import lru_cache
from pathlib import Path

import boto3
from boto3.exceptions import Boto3Error
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

# Everything boto3 raises when a transfer fails.
S3_ERRORS = (ClientError, BotoCoreError, Boto3Error)

BUCKET_NAME = os.environ.get("INSPECTRA_S3_BUCKET", "inspectra-pcb-storage-2026")
AWS_REGION = os.environ.get(
    "INSPECTRA_AWS_REGION", os.environ.get("AWS_REGION", "ap-south-1")
)


@lru_cache(maxsize=1)
def client():
    """The S3 client, created on first use (not at import)."""

    return boto3.client(
        "s3",
        region_name=AWS_REGION,
        config=Config(
            connect_timeout=5,
            read_timeout=30,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def upload_file(local_path: str, s3_key: str) -> str:
    """Upload a local file to the private Inspectra S3 bucket."""

    file_path = Path(local_path)

    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {local_path}")

    try:
        client().upload_file(str(file_path), BUCKET_NAME, s3_key)
        return f"s3://{BUCKET_NAME}/{s3_key}"

    except S3_ERRORS as error:
        raise RuntimeError(f"S3 upload failed: {error}") from error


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
