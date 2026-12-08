"""
In-memory stand-ins for the DynamoDB table and S3 client the backend
uses, so tests exercise the real helper code without calling AWS.

They copy the behaviour the helpers depend on: conditional puts,
paginated queries sorted by the sort key, boto3 refusing Python floats,
and S3 overwriting an object with the same key.
"""

from decimal import Decimal
from pathlib import Path

from botocore.exceptions import ClientError, EndpointConnectionError


def _client_error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


def _check_types(value, path="Item"):
    """boto3 raises TypeError for float (and anything it cannot serialise)."""

    if isinstance(value, float):
        raise TypeError(f"Float types are not supported. Use Decimal types instead ({path})")
    if isinstance(value, dict):
        for key, item in value.items():
            _check_types(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _check_types(item, f"{path}[{index}]")
    elif not (value is None or isinstance(value, (str, int, bool, Decimal))):
        raise TypeError(f"Unsupported type {type(value).__name__} ({path})")


class FakeTable:
    """A DynamoDB table with key (partition_key, sort_key)."""

    def __init__(self, partition_key="inspection_id", sort_key="event_key", page_size=3):
        self.partition_key = partition_key
        self.sort_key = sort_key
        self.page_size = page_size   # small, so pagination is exercised
        self.items = {}
        self.available = True
        self.put_calls = 0

    def _key(self, item):
        return (item[self.partition_key], item[self.sort_key])

    def put_item(self, Item, ConditionExpression=None):
        self.put_calls += 1
        if not self.available:
            raise EndpointConnectionError(endpoint_url="https://dynamodb.ap-south-1.amazonaws.com")
        _check_types(Item)
        key = self._key(Item)
        if ConditionExpression and "attribute_not_exists" in ConditionExpression and key in self.items:
            raise _client_error("ConditionalCheckFailedException", "PutItem")
        self.items[key] = dict(Item)
        return {}

    def query(self, KeyConditionExpression, ScanIndexForward=True, ExclusiveStartKey=None, **_):
        if not self.available:
            raise EndpointConnectionError(endpoint_url="https://dynamodb.ap-south-1.amazonaws.com")
        value = KeyConditionExpression.get_expression()["values"][1]
        keys = sorted(key for key in self.items if key[0] == value)
        if not ScanIndexForward:
            keys.reverse()
        if ExclusiveStartKey is not None:
            start = (ExclusiveStartKey[self.partition_key], ExclusiveStartKey[self.sort_key])
            keys = keys[keys.index(start) + 1:]
        page = keys[:self.page_size]
        response = {"Items": [dict(self.items[key]) for key in page]}
        if len(keys) > self.page_size:
            last = page[-1]
            response["LastEvaluatedKey"] = {self.partition_key: last[0], self.sort_key: last[1]}
        return response


class FakeS3Client:
    """upload_file / download_file / list_objects_v2 on one in-memory bucket."""

    def __init__(self):
        self.objects = {}          # (bucket, key) -> bytes
        self.fail_keys = set()     # keys whose upload fails
        self.available = True
        self.upload_calls = []

    def upload_file(self, filename, bucket, key):
        self.upload_calls.append(key)
        if not self.available:
            raise EndpointConnectionError(endpoint_url="https://s3.ap-south-1.amazonaws.com")
        if key in self.fail_keys:
            raise _client_error("AccessDenied", "PutObject")
        self.objects[(bucket, key)] = Path(filename).read_bytes()

    def download_file(self, bucket, key, filename):
        if (bucket, key) not in self.objects:
            raise _client_error("404", "HeadObject")
        Path(filename).write_bytes(self.objects[(bucket, key)])

    def get_paginator(self, name):
        assert name == "list_objects_v2"
        objects = self.objects

        class Paginator:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [
                    {"Key": key} for (bucket, key) in sorted(objects)
                    if bucket == Bucket and key.startswith(Prefix)
                ]}

        return Paginator()

