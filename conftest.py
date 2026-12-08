"""
pytest settings for the repository root.

The scripts below are manual checks against the real AWS account: they
read and write the team's DynamoDB table and S3 bucket as soon as they
are imported. Their names start with "test_", so a plain `pytest` from
the root would import (and run) them. They are excluded here; run one
on purpose with `python <script>.py`. The automated tests are in
backend/tests, inspection/tests and sim/tests and never call AWS.
"""

collect_ignore = [
    "dynamodb_connection_test.py",
    "test_dynamodb_connection.py",
    "test_machine_event_csv.py",
    "test_machine_event_s3_download.py",
    "test_machine_event_storage.py",
    "test_machine_events.py",
    "test_machine_events_api.py",
]
