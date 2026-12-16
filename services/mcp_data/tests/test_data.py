"""Xác thực, quyền và kiểm tham số của mcp-data qua client MCP thật. Postgres và pipeline được thay bằng bản giả."""
import asyncio
import unittest
from unittest.mock import patch

from day28_common.tests.support import METRICS, SECRET, bad_tokens, claims, mcp_call

import httpx
import httpx2
import jwt

from day28_common import auth
from mcp_data import main

TOOLS = {"describe_dataset", "read_crm", "read_erp", "query_gold", "get_lineage"}


def call(name, arguments=None, role="analyst", **headers):
    result = mcp_call(main.build("mcp-data", "", [getattr(main, tool) for tool in sorted(TOOLS)]),
                      lambda client: client.call_tool(name, arguments or {}), auth.issue("an", role, 60), **headers)
    return result.is_error, result.structured_content


def plain(path, headers=None, method="GET", **more):
    async def run():
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=main.app), base_url="http://localhost:8000") as client:
            return await client.request(method, path, headers=headers, **more)
    return asyncio.run(run())


class Http(unittest.TestCase):
    def test_every_bad_token_stops_at_http(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        for label, token in bad_tokens().items():
            self.assertEqual(plain("/mcp", {"Authorization": f"Bearer {token}"}, "POST", json=body).status_code, 401, label)
        self.assertEqual(plain("/mcp", None, "POST", json=body).status_code, 401)
        token = jwt.encode(claims(role="root"), SECRET, "HS256")
        self.assertEqual(plain("/mcp", {"Authorization": f"Bearer {token}"}, "POST", json=body).status_code, 403)

    def test_health_and_metrics(self):
        self.assertEqual(plain("/health").json(), {"status": "ok"})
        self.assertEqual(plain("/metrics").status_code, 401)
        self.assertEqual(plain("/mcp", {"Authorization": f"Bearer {METRICS}"}, "POST", json={}).status_code, 401)
        for token in (METRICS, auth.issue("an", "viewer", 60)):
            text = plain("/metrics", {"Authorization": f"Bearer {token}"}).text
            self.assertIn('day28_agent_tool_denied_total{role="viewer",tool="read_erp"}', text)


class Tools(unittest.TestCase):
    def test_listed_with_schema_and_permissions(self):
        listed = mcp_call(main.build("mcp-data", "", [getattr(main, tool) for tool in TOOLS]), lambda client: client.list_tools(), auth.issue("an", "viewer", 60)).tools
        self.assertEqual({tool.name for tool in listed}, TOOLS)
        for tool in listed:
            self.assertIn("Quyền:", tool.description)
        schema = next(tool for tool in listed if tool.name == "read_erp").input_schema["properties"]
        self.assertEqual((schema["kind"]["default"], schema["limit"]["default"], schema["limit"]["maximum"]), ("orders", 20, 100))

    def test_role_is_checked_before_arguments(self):
        for role in ("viewer", "research"):
            for arguments in ({}, {"limit": "sai", "role": "admin"}):
                with patch.object(main, "select", side_effect=AssertionError("không được đọc dữ liệu")):
                    self.assertEqual((call("read_erp", arguments, role)[0], call("read_erp", arguments, role)[1]["error"]["code"]), (True, "forbidden"))

    def test_role_claimed_elsewhere_is_ignored(self):
        self.assertEqual(call("read_erp", {}, "viewer", **{"x-role": "admin"})[1]["error"]["code"], "forbidden")

    def test_bad_arguments(self):
        cases = [("read_crm", {"limit": 0}), ("read_crm", {"limit": 101}), ("read_crm", {"limit": "5"}), ("read_crm", {"limit": True}),
                 ("read_crm", {"account_id": "C-1' OR '1'='1"}), ("read_crm", {"segment": "lon"}), ("read_crm", {"region": "x" * 65}),
                 ("read_crm", {"region": "a\x00b"}), ("read_crm", {"acount_id": "C-1"}), ("read_erp", {"kind": "accounts"}), ("read_erp", {"status": "approved"}),
                 ("read_erp", {"kind": "credit_requests", "status": "paid"}), ("query_gold", {}), ("query_gold", {"view": "region_summary", "account_id": "C-1"}),
                 ("query_gold", {"view": "khac"}), ("query_gold", {"account_id": "../publication"}), ("get_lineage", {"limit": 51}), ("describe_dataset", {"name": 5})]
        for name, arguments in cases:
            error, body = call(name, arguments)
            self.assertTrue(error, (name, arguments))
            self.assertEqual(body["error"]["code"], "invalid_argument", (name, arguments, body))
        self.assertNotIn("OR '1'", call(*cases[4])[1]["error"]["message"])
        self.assertEqual(call("xoa_het")[1]["error"]["code"], "unknown_tool")

    def test_unexpected_error_hides_details(self):
        with patch.object(main, "select", side_effect=RuntimeError("host=postgres password=bi-mat")):
            error, body = call("read_crm")
        self.assertEqual((error, body["error"]["code"]), (True, "internal"))
        self.assertNotIn("bi-mat", str(body))


class Gold(unittest.TestCase):
    def pipeline(self, status, body):
        client = httpx.AsyncClient
        return patch.object(main.httpx, "AsyncClient", lambda **options: client(transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body)), **options))

    def test_statuses(self):
        with self.pipeline(200, {"account_id": "C-1", "confirmed_total_vnd": 5, "gold_version": 7}):
            self.assertEqual(call("query_gold", {"account_id": "C-1"}, "viewer"), (False, {"view": "account_facts", "account_id": "C-1", "confirmed_total_vnd": 5, "gold_version": 7}))
        for status, code in ((404, "not_found"), (503, "unavailable"), (500, "unavailable"), (401, "unavailable")):
            with self.pipeline(status, {"detail": "nội bộ"}):
                body = call("query_gold", {"account_id": "C-1"})[1]
            self.assertEqual(body["error"]["code"], code)
            self.assertNotIn("nội bộ", str(body))

    def test_lineage_keeps_only_error_type(self):
        event = {"eventTime": "t", "eventType": "FAIL", "job": {"name": "business.gold"}, "inputs": [], "outputs": [],
                 "run": {"runId": "r", "facets": {"errorMessage": {"message": "OperationalError: host=postgres user=ingest"}}}}
        self.assertEqual(main.brief(event)["error"], "OperationalError")


if __name__ == "__main__":
    unittest.main()
