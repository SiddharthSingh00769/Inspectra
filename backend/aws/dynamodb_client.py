
"""
DynamoDB helpers for Inspectra. Not yet used by main.py, which still
keeps boards and inspections in memory.

Names come from the environment so they can match the tables actually
created (check the index name against the AWS console):
    INSPECTRA_AWS_REGION             default AWS_REGION, then ap-south-1
    INSPECTRA_BOARDS_TABLE           default Boards
    INSPECTRA_INSPECTIONS_TABLE      default Inspections
    INSPECTRA_MODELS_TABLE           default Models
    INSPECTRA_BOARD_INSPECTIONS_INDEX
                                     default board_id-created_at-index
"""

import os
from decimal import Decimal
from functools import lru_cache

import boto3
from botocore.exceptions import ClientError

AWS_REGION = os.environ.get(
    "INSPECTRA_AWS_REGION", os.environ.get("AWS_REGION", "ap-south-1")
)

BOARDS_TABLE = os.environ.get("INSPECTRA_BOARDS_TABLE", "Boards")
INSPECTIONS_TABLE = os.environ.get("INSPECTRA_INSPECTIONS_TABLE", "Inspections")
MODELS_TABLE = os.environ.get("INSPECTRA_MODELS_TABLE", "Models")
BOARD_INSPECTIONS_INDEX = os.environ.get(
    "INSPECTRA_BOARD_INSPECTIONS_INDEX", "board_id-created_at-index"
)


@lru_cache(maxsize=1)
def resource():
    """The DynamoDB resource, created on first use (not at import)."""

    return boto3.resource("dynamodb", region_name=AWS_REGION)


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
