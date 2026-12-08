
import os
import uuid
import boto3

os.environ["AWS_PROFILE"] = "inspectra"
os.environ["INSPECTRA_AWS_REGION"] = "ap-south-1"

from backend.aws import dynamodb_client

# Generate a unique temporary test ID.
test_id = f"TEST-{uuid.uuid4().hex[:12]}"

test_record = {
    "board_id": test_id,
    "board_name": "Inspectra AWS Connection Test",
    "test_record": True,
}

try:
    # Test the existing wrapper's write function.
    result = dynamodb_client.save_board(test_record)
    print("Save result:", result)

    # Test the existing wrapper's read function.
    retrieved = dynamodb_client.get_board(test_id)
    print("Retrieved record:", retrieved)

    assert retrieved == test_record, "Record verification failed"

    print("DynamoDB read/write test successful!")

finally:
    # Delete only our temporary test record.
    session = boto3.Session(
        profile_name="inspectra",
        region_name="ap-south-1"
    )

    table = session.resource("dynamodb").Table("Boards")
    table.delete_item(Key={"board_id": test_id})

    print("Temporary test record deleted.")
