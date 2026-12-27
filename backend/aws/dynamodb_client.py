
"""
DynamoDB helpers for Inspectra. DynamoDB is the source of truth for
boards, inspections and identifications (services/persistence.py).

Names come from the environment so they can match the tables actually
created (check the index name against the AWS console):
    INSPECTRA_AWS_REGION             default AWS_REGION, then ap-south-1
    INSPECTRA_BOARDS_TABLE           default Boards
    INSPECTRA_INSPECTIONS_TABLE      default Inspections
    INSPECTRA_MODELS_TABLE           default Models
    INSPECTRA_BOARD_INSPECTIONS_INDEX
                                     default board_id-created_at-index
    INSPECTRA_IDENTIFICATIONS_TABLE  default InspectraIdentifications
                                     (key: identification_id). Optional:
                                     while it does not exist (or the
                                     variable is set empty) identifications
                                     are kept in memory only.
"""

import math
import os
from decimal import Decimal
from functools import lru_cache

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

AWS_REGION = os.environ.get(
    "INSPECTRA_AWS_REGION", os.environ.get("AWS_REGION", "ap-south-1")
)

BOARDS_TABLE = os.environ.get("INSPECTRA_BOARDS_TABLE", "Boards")
INSPECTIONS_TABLE = os.environ.get("INSPECTRA_INSPECTIONS_TABLE", "Inspections")
MODELS_TABLE = os.environ.get("INSPECTRA_MODELS_TABLE", "Models")
BOARD_INSPECTIONS_INDEX = os.environ.get(
    "INSPECTRA_BOARD_INSPECTIONS_INDEX", "board_id-created_at-index"
)
IDENTIFICATIONS_TABLE = os.environ.get(
    "INSPECTRA_IDENTIFICATIONS_TABLE",
    "InspectraIdentifications"
)


class AlreadyExists(Exception):
    """A conditional put found an item with the same key."""


class TableMissing(RuntimeError):
    """The table does not exist (ResourceNotFoundException)."""


def _failure(action: str, table_name: str, error) -> RuntimeError:
    """The error to raise for a failed call: TableMissing for a table
    that does not exist, RuntimeError otherwise."""

    if isinstance(error, ClientError) and (
        error.response.get("Error", {}).get("Code") == "ResourceNotFoundException"
    ):
        return TableMissing(f"DynamoDB table {table_name} does not exist: {error}")
    return RuntimeError(f"DynamoDB {action} {table_name} failed: {error}")


@lru_cache(maxsize=1)
def resource():
    """The DynamoDB resource, created on first use (not at import)."""

    # Short timeouts: events are written inside API requests, so an
    # unreachable DynamoDB must fail fast rather than stall the workflow.
    return boto3.resource(
        "dynamodb",
        region_name=AWS_REGION,
        config=Config(
            connect_timeout=3,
            read_timeout=10,
            retries={"max_attempts": 3, "mode": "standard"},
        ),
    )


def table(name: str):
    return resource().Table(name)


def convert_floats(data):
    """Convert Python floats to Decimal for DynamoDB compatibility."""

    if isinstance(data, float):
        return Decimal(str(data))

    if isinstance(data, dict):
        return {key: convert_floats(value) for key, value in data.items()}

    if isinstance(data, (list, tuple)):
        return [convert_floats(value) for value in data]

    return data


def convert_decimals(data):
    """Convert DynamoDB Decimals back to int / float for JSON responses."""

    if isinstance(data, Decimal):
        return int(data) if data == data.to_integral_value() else float(data)

    if isinstance(data, dict):
        return {key: convert_decimals(value) for key, value in data.items()}

    if isinstance(data, list):
        return [convert_decimals(value) for value in data]

    return data


def save_item(table_name: str, item: dict) -> bool:
    """Save an item to a DynamoDB table."""

    try:
        table(table_name).put_item(Item=convert_floats(item))
        return True

    except ClientError as error:
        raise RuntimeError(
            f"DynamoDB save failed: {error}"
        ) from error


def get_item(table_name: str, key: dict):
    """Retrieve an item using its primary key (None if absent)."""

    try:
        response = table(table_name).get_item(Key=key)
        item = response.get("Item")
        return convert_decimals(item) if item is not None else None

    except ClientError as error:
        raise RuntimeError(
            f"DynamoDB retrieval failed: {error}"
        ) from error


def put_record(table_name: str, item: dict, key_name: str,
               only_if_new: bool = False, newer_than_stored: bool = False) -> None:
    """
    Writes a whole record (already converted with to_dynamodb).
    only_if_new: fails with AlreadyExists instead of replacing an item
    with the same key. newer_than_stored: fails with AlreadyExists when
    the stored item's record_version is not older than the item's (a
    delayed retry never overwrites a later change). Other failures raise
    RuntimeError.
    """

    request = {"Item": item}

    if only_if_new:
        request["ConditionExpression"] = f"attribute_not_exists({key_name})"
    elif newer_than_stored:
        request["ConditionExpression"] = (
            f"attribute_not_exists({key_name}) OR "
            "attribute_not_exists(record_version) OR record_version < :version"
        )
        request["ExpressionAttributeValues"] = {":version": item["record_version"]}

    try:
        table(table_name).put_item(**request)

    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise AlreadyExists(item.get(key_name)) from error
        raise _failure("save to", table_name, error) from error

    except BotoCoreError as error:
        raise _failure("save to", table_name, error) from error


def scan_all(table_name: str, *, consistent_read: bool = False) -> list:
    """Every item of a table, all pages, Decimals converted back."""

    request = {"ConsistentRead": True} if consistent_read else {}
    items = []

    try:
        while True:
            response = table(table_name).scan(**request)
            items.extend(response.get("Items", []))

            if "LastEvaluatedKey" not in response:
                return convert_decimals(items)

            request["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    except (ClientError, BotoCoreError) as error:
        raise _failure("scan of", table_name, error) from error


def get_record(table_name: str, key: dict, *, consistent_read: bool = False):
    """One item by key, or None (RuntimeError when DynamoDB fails)."""

    try:
        options = {"Key": key}
        if consistent_read:
            options["ConsistentRead"] = True
        item = table(table_name).get_item(**options).get("Item")
        return convert_decimals(item) if item is not None else None

    except (ClientError, BotoCoreError) as error:
        raise _failure("read from", table_name, error) from error


def delete_registration(board_id: str, name: str, created_at: str, version: int | None,
                        inspection_ids=(), *, final=True) -> None:
    """Bind each inspection batch to the confirmed registration, deleting it in the last batch."""
    condition = "created_at = :created AND board_name = :name"
    values = {":created": created_at, ":name": name}
    if version is None:
        condition += " AND attribute_not_exists(record_version)"
    else:
        condition += " AND record_version = :version"
        values[":version"] = version
    registration = dict(Key={"board_id": board_id}, ConditionExpression=condition,
                        ExpressionAttributeValues=values)
    try:
        if inspection_ids or not final:
            operations = [{"Delete" if final else "ConditionCheck": {
                "TableName": BOARDS_TABLE, **registration,
            }}]
            for identifier in inspection_ids:
                operations.append({"Delete": {
                    "TableName": INSPECTIONS_TABLE, "Key": {"inspection_id": identifier},
                    "ConditionExpression": "board_id = :board AND #state IN (:done, :error)",
                    "ExpressionAttributeNames": {"#state": "status"},
                    "ExpressionAttributeValues": {":board": board_id, ":done": "done", ":error": "error"},
                }})
            table(BOARDS_TABLE).meta.client.transact_write_items(TransactItems=operations)
        else:
            table(BOARDS_TABLE).delete_item(**registration)
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException" or any(
            reason.get("Code") == "ConditionalCheckFailed"
            for reason in error.response.get("CancellationReasons", [])
        ):
            raise AlreadyExists(board_id) from error
        raise _failure("delete from", BOARDS_TABLE, error) from error
    except BotoCoreError as error:
        raise _failure("delete from", BOARDS_TABLE, error) from error


def delete_record(table_name: str, key: dict) -> None:
    """Deletes one item by key: only used to undo a record this backend
    created in the same, failed, request."""

    try:
        table(table_name).delete_item(Key=key)

    except (ClientError, BotoCoreError) as error:
        raise _failure("delete from", table_name, error) from error


def save_board(board):
    return save_item(BOARDS_TABLE, board)


def get_board(board_id):
    return get_item(BOARDS_TABLE, {"board_id": board_id})


def save_inspection(inspection):
    return save_item(INSPECTIONS_TABLE, inspection)


def get_inspection(inspection_id):
    return get_item(INSPECTIONS_TABLE, {"inspection_id": inspection_id})


def save_model(model):
    return save_item(MODELS_TABLE, model)


def get_model(model_version):
    return get_item(MODELS_TABLE, {"model_version": model_version})


def get_board_inspections(board_id):
    """Get all inspections for a board, newest first (every page)."""

    query = {
        "IndexName": BOARD_INSPECTIONS_INDEX,
        "KeyConditionExpression": "board_id = :board_id",
        "ExpressionAttributeValues": {":board_id": board_id},
        "ScanIndexForward": False,
    }

    items = []

    try:
        while True:
            response = table(INSPECTIONS_TABLE).query(**query)
            items.extend(response.get("Items", []))

            if "LastEvaluatedKey" not in response:
                return convert_decimals(items)

            query["ExclusiveStartKey"] = response["LastEvaluatedKey"]

    except ClientError as error:
        raise RuntimeError(
            f"DynamoDB query failed: {error}"
        ) from error



def to_dynamodb(value):
    """
    Any JSON-like value as DynamoDB accepts it: finite floats as Decimal,
    NaN / infinity and unknown types as text, numpy scalars as Python
    numbers, tuples and sets as lists. (boto3 rejects float, numpy types
    and NaN outright.)
    """

    if value is None or isinstance(value, (bool, str, Decimal)):
        return value

    if isinstance(value, int):
        return value

    if isinstance(value, float):
        return Decimal(str(value)) if math.isfinite(value) else str(value)

    if isinstance(value, dict):
        return {str(key): to_dynamodb(item) for key, item in value.items()}

    if isinstance(value, (list, tuple, set)):
        return [to_dynamodb(item) for item in value]

    if hasattr(value, "item") and callable(value.item):  # numpy scalar
        try:
            return to_dynamodb(value.item())
        except (TypeError, ValueError):
            pass

    return str(value)
