"""Create or validate the Shop table in DynamoDB Local only."""

import sys

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


ENDPOINT = "http://127.0.0.1:8000"
TABLE_NAME = "Shop"
KEY_SCHEMA = [
    {"AttributeName": "PK", "KeyType": "HASH"},
    {"AttributeName": "SK", "KeyType": "RANGE"},
]
ATTRIBUTE_DEFINITIONS = [
    {"AttributeName": "PK", "AttributeType": "S"},
    {"AttributeName": "SK", "AttributeType": "S"},
]


def validate_schema(table: dict) -> None:
    """Reject a table with different key names, roles, or attribute types."""
    actual_keys = {(key["AttributeName"], key["KeyType"]) for key in table["KeySchema"]}
    expected_keys = {(key["AttributeName"], key["KeyType"]) for key in KEY_SCHEMA}
    types = {item["AttributeName"]: item["AttributeType"] for item in table["AttributeDefinitions"]}
    if actual_keys != expected_keys or any(types.get(key) != "S" for key in ("PK", "SK")):
        raise ValueError(f"{TABLE_NAME} key schema mismatch: expected PK (HASH, S) and SK (RANGE, S)")


def main() -> int:
    """Initialize the local table without changing any existing table."""
    client = boto3.client(
        "dynamodb",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
        config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
    )
    try:
        try:
            table = client.describe_table(TableName=TABLE_NAME)["Table"]
        except client.exceptions.ResourceNotFoundException:
            try:
                client.create_table(
                    TableName=TABLE_NAME,
                    KeySchema=KEY_SCHEMA,
                    AttributeDefinitions=ATTRIBUTE_DEFINITIONS,
                    ProvisionedThroughput={"ReadCapacityUnits": 1, "WriteCapacityUnits": 1},
                )
            except client.exceptions.ResourceInUseException:
                # Another local initializer may have created the table concurrently.
                pass
            client.get_waiter("table_exists").wait(TableName=TABLE_NAME)
            table = client.describe_table(TableName=TABLE_NAME)["Table"]
        validate_schema(table)
    except (BotoCoreError, ClientError, ValueError) as error:
        print(f"Local {TABLE_NAME} initialization failed: {error}", file=sys.stderr)
        return 1

    print(f"Local {TABLE_NAME} table verified at {ENDPOINT}: PK (HASH, S), SK (RANGE, S)")
    return 0


if __name__ == "__main__":
    sys.exit(main())