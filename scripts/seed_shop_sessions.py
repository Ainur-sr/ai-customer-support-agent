"""Seed synthetic sessions in DynamoDB Local only; never use these references publicly."""

import sys
from datetime import datetime, timezone
from hashlib import sha256

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


ENDPOINT = "http://127.0.0.1:8000"
TABLE_NAME = "Shop"

# Fixed, predictable references are strictly for local integration testing.
# Never use them in a public deployment or log them at runtime.
LOCAL_SESSIONS = (
    ("local-only-synthetic-reference-session-1", "demo-session-1", "demo-customer-1"),
    ("local-only-synthetic-reference-session-2", "demo-session-2", "demo-customer-2"),
)
EXPIRES_AT = datetime(2030, 1, 1, tzinfo=timezone.utc)


def session_item(reference: str, session_id: str, customer_id: str) -> dict:
    """Build a session item without storing the presented reference."""
    digest = sha256(reference.encode("utf-8")).hexdigest()
    return {
        "PK": f"SESSION#{digest}",
        "SK": "META",
        "session_id": session_id,
        "customer_id": customer_id,
        "expires_at": EXPIRES_AT.isoformat(),
    }


def main() -> int:
    """Create absent local session items; never replace existing items."""
    dynamodb = boto3.resource(
        "dynamodb",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id="local",
        aws_secret_access_key="local",
        config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
    )
    table = dynamodb.Table(TABLE_NAME)
    items = [session_item(*session) for session in LOCAL_SESSIONS]
    try:
        # Ensure the table exists and detect conflicts before attempting any write.
        table.load()
        for item in items:
            existing = table.get_item(
                Key={"PK": item["PK"], "SK": "META"}, ConsistentRead=True
            ).get("Item")
            if existing is not None and existing != item:
                raise ValueError(f"Conflicting session record for {item['session_id']}")

        for item in items:
            try:
                table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
                print(f"Added synthetic session {item['session_id']}")
            except table.meta.client.exceptions.ConditionalCheckFailedException:
                existing = table.get_item(
                    Key={"PK": item["PK"], "SK": "META"}, ConsistentRead=True
                ).get("Item")
                if existing != item:
                    raise ValueError(f"Conflicting session record for {item['session_id']}") from None
                print(f"Existing synthetic session matches: {item['session_id']}")
    except (BotoCoreError, ClientError, ValueError) as error:
        print(f"Local session seed failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())