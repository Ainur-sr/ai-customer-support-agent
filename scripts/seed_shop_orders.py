"""Seed and verify deterministic synthetic orders in DynamoDB Local only."""

import sys
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Key
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError


ENDPOINT = "http://127.0.0.1:8000"
TABLE_NAME = "Shop"


def order_item(
    session_id: str, customer_id: str, order_id: str, product: str, estimate: datetime
) -> dict:
    """Build one synthetic order with an unambiguous UTC delivery estimate."""
    if estimate.tzinfo is None or estimate.utcoffset() is None:
        raise ValueError("Delivery estimates must be timezone-aware")
    return {
        "PK": f"SESSION#{session_id}#CUSTOMER#{customer_id}",
        "SK": f"ORDER#{order_id}",
        "session_id": session_id,
        "customer_id": customer_id,
        "order_id": order_id,
        "product": product,
        "delivery_estimate": estimate.astimezone(timezone.utc).isoformat(),
    }


ORDERS = (
    order_item(
        "demo-session-1", "demo-customer-1", "demo-order-headphones-1",
        "Synthetic headphones A", datetime(2027, 1, 10, 12, tzinfo=timezone.utc),
    ),
    order_item(
        "demo-session-1", "demo-customer-1", "demo-order-headphones-2",
        "Synthetic headphones B", datetime(2027, 1, 12, 12, tzinfo=timezone.utc),
    ),
    order_item(
        "demo-session-2", "demo-customer-2", "demo-order-control-1",
        "Synthetic control item", datetime(2027, 1, 15, 12, tzinfo=timezone.utc),
    ),
)


def get_order(table, item: dict) -> dict | None:
    """Read an exact key from the local table."""
    return table.get_item(
        Key={"PK": item["PK"], "SK": item["SK"]}, ConsistentRead=True
    ).get("Item")


def verify(table) -> None:
    """Check each scoped order list and each exact key without a table scan."""
    scopes = {item["PK"] for item in ORDERS}
    for scope in scopes:
        actual = []
        start_key = None
        while True:
            arguments = {
                "KeyConditionExpression": Key("PK").eq(scope) & Key("SK").begins_with("ORDER#"),
                "ConsistentRead": True,
            }
            if start_key is not None:
                arguments["ExclusiveStartKey"] = start_key
            page = table.query(**arguments)
            actual.extend(page["Items"])
            start_key = page.get("LastEvaluatedKey")
            if start_key is None:
                break
        expected = [item for item in ORDERS if item["PK"] == scope]
        if sorted(actual, key=lambda item: item["SK"]) != sorted(expected, key=lambda item: item["SK"]):
            raise ValueError(f"Order query does not match expected synthetic dataset in {scope}")
        for item in expected:
            if get_order(table, item) != item:
                raise ValueError(f"Order GetItem mismatch at {item['PK']} / {item['SK']}")
        print(f"Verified {len(expected)} orders in {scope} via Query and GetItem")

    first_scope = ORDERS[0]["PK"]
    control_scope = ORDERS[2]["PK"]
    if table.get_item(Key={"PK": first_scope, "SK": ORDERS[2]["SK"]}, ConsistentRead=True).get("Item"):
        raise ValueError("Control order unexpectedly found in session 1")
    for item in ORDERS[:2]:
        if table.get_item(Key={"PK": control_scope, "SK": item["SK"]}, ConsistentRead=True).get("Item"):
            raise ValueError("Headphones order unexpectedly found in session 2")
    print("Verified cross-scope order lookups return no items")


def main() -> int:
    """Insert only absent orders and fail on any conflicting existing item."""
    dynamodb = boto3.resource(
        "dynamodb", endpoint_url=ENDPOINT, region_name="us-east-1",
        aws_access_key_id="local", aws_secret_access_key="local",
        config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
    )
    table = dynamodb.Table(TABLE_NAME)
    try:
        # Fail before writing if a known key already contains different data.
        table.load()
        for item in ORDERS:
            existing = get_order(table, item)
            if existing is not None and existing != item:
                raise ValueError(f"Conflicting existing order at {item['PK']} / {item['SK']}")
        for item in ORDERS:
            try:
                table.put_item(
                    Item=item,
                    ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
                )
                print(f"Added {item['PK']} / {item['SK']}")
            except table.meta.client.exceptions.ConditionalCheckFailedException:
                if get_order(table, item) != item:
                    raise ValueError(f"Conflicting existing order at {item['PK']} / {item['SK']}") from None
                print(f"Existing order matches: {item['PK']} / {item['SK']}")
        verify(table)
    except (BotoCoreError, ClientError, ValueError) as error:
        print(f"Local Shop seeding failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())