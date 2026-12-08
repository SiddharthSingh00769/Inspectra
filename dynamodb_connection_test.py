
import boto3
from botocore.exceptions import ClientError

try:
    dynamodb = boto3.client(
        "dynamodb",
        region_name="ap-south-1"
    )

    response = dynamodb.list_tables()

    tables = response.get("TableNames", [])

    print("DYNAMODB CONNECTION SUCCESSFUL")

    if tables:
        print("\nExisting DynamoDB tables:")

        for table_name in tables:
            print(f"\nTable: {table_name}")

            details = dynamodb.describe_table(
                TableName=table_name
            )["Table"]

            print("Status:", details["TableStatus"])

            print("Primary key:")
            for key in details["KeySchema"]:
                print(
                    key["AttributeName"],
                    key["KeyType"]
                )
    else:
        print("\nNo DynamoDB tables found.")

except ClientError as e:
    print("AWS Error:", e.response["Error"]["Message"])

except Exception as e:
    print("Unexpected error:", str(e))
