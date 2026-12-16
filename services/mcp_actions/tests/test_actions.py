"""Kiểm tham số, quyền và mã sinh từ khóa. Phần ghi Postgres thật nằm ở tests/cp4."""
import unittest
from unittest.mock import AsyncMock, patch

from day28_common.tests.support import mcp_call

from day28_common import auth
from mcp_actions import main

GOOD = {"account_id": "C-1", "requested_vnd": 300_000_000, "reason": "Mở chi nhánh", "idempotency_key": "khoa-thu-001"}


class Actions(unittest.TestCase):
    def call(self, changes, role="analyst"):
        connection = AsyncMock()
        connection.__aenter__.return_value = connection
        with patch.object(main.psycopg.AsyncConnection, "connect", AsyncMock(return_value=connection)) as self.connect, \
                patch.object(main, "save", AsyncMock(return_value=({"id": "R-1", "status": "submitted"}, True))) as self.save:
            result = mcp_call(main.build("mcp-actions", "", [main.create_credit_request]),
                              lambda client: client.call_tool("create_credit_request", GOOD | changes), auth.issue("an", role, 60))
        return result.is_error, result.structured_content

    def test_result(self):
        self.assertEqual(self.call({}), (False, {"request_id": "R-1", "status": "submitted", "created": True, "idempotent_replay": False}))
        for amount in (1, main.MAX_VND):
            self.assertFalse(self.call({"requested_vnd": amount})[0])
        for key in ("k" * 8, "k" * 80):
            self.assertFalse(self.call({"idempotency_key": key})[0])

    def test_roles(self):
        for role in ("viewer", "research"):
            self.assertEqual(self.call({}, role)[1]["error"]["code"], "forbidden")
            self.connect.assert_not_called()

    def test_bad_arguments_never_reach_postgres(self):
        for changes in ({"account_id": "N/A"}, {"account_id": "C-1;"}, {"requested_vnd": 0}, {"requested_vnd": -1}, {"requested_vnd": main.MAX_VND + 1}, {"requested_vnd": "300"},
                        {"requested_vnd": 1.5}, {"requested_vnd": True}, {"reason": ""}, {"reason": "  "}, {"reason": "x" * 501}, {"reason": "a\x00b"},
                        {"idempotency_key": "k" * 7}, {"idempotency_key": "k" * 81}, {"idempotency_key": " " * 9}, {"role": "admin"}):
            error, body = self.call(changes)
            self.assertEqual((error, body["error"]["code"]), (True, "invalid_argument"), changes)
            self.connect.assert_not_called()

    def test_request_id(self):
        ids = {main.request_id(f"khoa-{number}") for number in range(5000)}
        self.assertEqual(len(ids), 5000)
        self.assertTrue(all(len(value) == 14 and value[2:].isdigit() for value in ids))  # ngoài dải R-1001 đến R-1300
        self.assertEqual(main.request_id("khoa-1"), main.request_id("khoa-1"))


if __name__ == "__main__":
    unittest.main()
