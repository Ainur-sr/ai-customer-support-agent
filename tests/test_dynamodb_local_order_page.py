"""Opt-in scoped order-page checks against a disposable DynamoDB Local table."""

import os
import unittest
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from backend.dynamodb_order_repository import DynamoDBOrderRepository


@unittest.skipUnless(os.environ.get("RUN_DYNAMODB_LOCAL") == "1", "Requires RUN_DYNAMODB_LOCAL=1")
class TestDynamoDBLocalOrderPage(unittest.TestCase):
    """Use only a uniquely named temporary table, never Shop."""

    def setUp(self) -> None:
        self.table_name = f"TestOrderPage{uuid4().hex}"
        connection = dict(
            endpoint_url="http://127.0.0.1:8000", region_name="us-east-1",
            aws_access_key_id="local", aws_secret_access_key="local",
            config=Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 0}),
        )
        self.client = boto3.client("dynamodb", **connection)
        try:
            self.client.create_table(
                TableName=self.table_name,
                KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"},
                           {"AttributeName": "SK", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"},
                                      {"AttributeName": "SK", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
        except (BotoCoreError, ClientError, OSError):
            raise AssertionError("DynamoDB Local unavailable at http://127.0.0.1:8000") from None
        self.addCleanup(self._delete_test_table)
        self.client.get_waiter("table_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )
        self.table = boto3.resource("dynamodb", **connection).Table(self.table_name)
        self.repository = DynamoDBOrderRepository(self.table)

    def _delete_test_table(self) -> None:
        self.client.delete_table(TableName=self.table_name)
        self.client.get_waiter("table_not_exists").wait(
            TableName=self.table_name, WaiterConfig={"Delay": 1, "MaxAttempts": 10},
        )

    def test_bounded_pages_and_scoped_deleted_cursor(self) -> None:
        for session, customer, count in (("session-a", "customer-a", 53),
                                         ("session-b", "customer-a", 1),
                                         ("session-a", "customer-b", 1)):
            for index in range(count):
                order_id = f"order-{index:02d}"
                self.table.put_item(Item={
                    "PK": f"SESSION#{session}#CUSTOMER#{customer}",
                    "SK": f"ORDER#{order_id}", "session_id": session,
                    "customer_id": customer, "order_id": order_id,
                    "product": "Synthetic headphones",
                })

        first = self.repository.read_order_page("session-a", "customer-a", 50)
        self.assertEqual(len(first.orders), 50)
        self.assertEqual(first.after_order_id, "order-49")
        last = self.repository.read_order_page("session-a", "customer-a", 50, first.after_order_id)
        self.assertEqual([order.order_id for order in first.orders + last.orders],
                         [f"order-{n:02d}" for n in range(53)])
        self.assertIsNone(last.after_order_id)

        ids = []
        cursor = None
        while True:
            page = self.repository.read_order_page("session-a", "customer-a", 1, cursor)
            ids.extend(order.order_id for order in page.orders)
            if page.after_order_id is None:
                break
            cursor = page.after_order_id
        self.assertEqual(ids, [f"order-{n:02d}" for n in range(53)])
        self.assertEqual(self.repository.read_order_page("session-a", "customer-a", 1,
                         "order-00x").orders[0].order_id, "order-01")
        self.assertEqual(self.repository.read_order_page("missing", "customer-a", 1).orders, [])
        self.assertEqual(len(self.repository.read_order_page("session-b", "customer-a", 1).orders), 1)
        self.assertEqual(len(self.repository.read_order_page("session-a", "customer-b", 1).orders), 1)

        before_delete = self.repository.read_order_page("session-a", "customer-a", 2)
        self.assertEqual([order.order_id for order in before_delete.orders], ["order-00", "order-01"])
        self.assertEqual(before_delete.after_order_id, "order-01")
        self.table.delete_item(Key={
            "PK": "SESSION#session-a#CUSTOMER#customer-a",
            "SK": f"ORDER#{before_delete.after_order_id}",
        })
        after_delete = self.repository.read_order_page(
            "session-a", "customer-a", 2, before_delete.after_order_id,
        )
        self.assertEqual([order.order_id for order in after_delete.orders], ["order-02", "order-03"])
        self.assertEqual(after_delete.after_order_id, "order-03")
