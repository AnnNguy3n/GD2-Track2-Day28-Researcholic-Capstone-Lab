"""Kiểm nhánh lỗi của bài đo CP6, không cần Docker hoặc key thật."""
import contextlib
import io
import json
import unittest
from unittest.mock import Mock, patch

import obs
import paid
import traffic
from harness import Suite


def session(cost):
    root = dict(name="agent-chat", endTime="closed", output={"tool_calls": ["read_crm"]})
    steps = [root, {"name": "CHAT"}, {"name": "TOOL read_crm"}, {"name": "CHAT"}]
    return [dict(name="agent-chat", observations=steps)] + [
        dict(name="litellm-acompletion", totalCost=c, observations=[{"endTime": "closed"}]) for c in cost]


class Spending(unittest.TestCase):
    def test_missing_budget_or_baseline_stops_before_chat(self):
        for left in (None, -1, 0.01, float("nan"), 1):
            with self.subTest(left=left), patch.multiple(paid, simulated=lambda: False, rows=lambda _: [{"id": "C-1", "credit": 1}],
                    value=lambda _: "0", remaining=lambda: left, baseline=lambda *_: None), patch.object(paid, "Person") as person:
                t = Suite()
                with contextlib.redirect_stdout(io.StringIO()):
                    paid.one_turn(t)
                self.assertTrue(t.failed)
                person.return_value.chat.assert_not_called()

    def test_database_fallback(self):
        with patch.dict(paid.SECRETS, LITELLM_KEY_AGENT_API="test"), patch.object(paid, "scalar", return_value=None), patch.object(paid, "role_sql") as sql:
            for raw, want in [("0.12", 0.12), ("0", 0), ("", None), ("nan", None), ("1\n2", None)]:
                sql.return_value = Mock(returncode=0, stdout=raw)
                self.assertEqual(paid.remaining(), want)
            sql.return_value = Mock(returncode=1, stdout="1")
            self.assertIsNone(paid.remaining())

    def test_missing_or_incomplete_cost(self):
        for costs in ([0], [None, 0], [float("nan"), 0], [-1, 1]):
            with patch.object(paid, "traces", return_value=session(costs)):
                self.assertIsNone(paid.complete("session"))

    def test_missing_mismatched_or_reset_counter(self):
        with patch.object(paid, "traces", return_value=session([0.001, 0.002])):
            for after in (None, float("inf"), 0, 1, 1.004):
                with patch.object(paid, "scalar", side_effect=[101, after]):
                    self.assertIsNone(paid.measured("session", 1, 100))

    def test_explicit_zero_requires_fresh_sample(self):
        with patch.object(paid, "traces", return_value=session([0, 0])), patch.object(paid, "scalar", side_effect=[99, 101, 0]):
            self.assertIsNone(paid.measured("session", 0, 100))
            self.assertEqual(paid.measured("session", 0, 100), (0, 0))

    def test_late_cost_and_key_scope(self):
        costs = [0.000338925, 0.000066685]
        with patch.object(paid, "traces", side_effect=[session(costs[:1]), session(costs), session(costs)]), \
                patch.object(paid, "scalar", side_effect=[101, 0, 111, 0.00040561]) as read:
            self.assertIsNone(paid.measured("session", 0, 100))
            self.assertIsNone(paid.measured("session", 0, 100))
            self.assertAlmostEqual(paid.measured("session", 0, 100)[0], sum(costs))
            for call in read.call_args_list:
                self.assertIn('api_key_alias="agent-api"', call.args[0])


class Dashboard(unittest.TestCase):
    def evaluate(self, panel_id, result, idle=True, stub=False, count=12):
        panels = [{"id": i, "title": str(i)} for i in range(100, 100 + count)] + [{"id": panel_id, "title": "tested"}]
        t = Suite()
        with patch.multiple(traffic, simulated=lambda: stub, scalar=lambda _: 0 if idle else 1, panels=lambda: panels,
                            panel_values=lambda p, _: result if p["id"] == panel_id else ({"ok": [0]}, [])), contextlib.redirect_stdout(io.StringIO()):
            traffic.dashboard(t)
        return t

    def test_http_and_promql_errors_never_skipped(self):
        for error in ("HTTP 500", "bad PromQL"):
            for panel in (9, 13):
                t = self.evaluate(panel, ({}, [error]))
                self.assertTrue(t.failed)
                self.assertFalse(t.skipped)

    def test_empty_only_for_idle_chat(self):
        self.assertTrue(self.evaluate(13, ({}, [])).skipped)
        self.assertTrue(self.evaluate(13, ({}, []), idle=False).failed)
        self.assertTrue(self.evaluate(13, ({}, []), stub=True).failed)
        self.assertTrue(self.evaluate(9, ({}, [])).failed)
        self.assertTrue(self.evaluate(13, ({"x": [float("nan")]}, [])).failed)

    def test_minimum_twelve_distinct_filled_panels(self):
        self.assertTrue(self.evaluate(13, ({}, []), count=11).failed)
        self.assertFalse(self.evaluate(13, ({}, []), count=12).failed)
        self.assertTrue(self.evaluate(100, ({"ok": [1]}, []), count=11).failed)

    def test_grafana_partial_or_failed_response(self):
        panel = json.loads((obs.ROOT / "config/grafana/dashboards/day28-overview.json").read_text())
        item = next(p for p in panel["panels"] if p["id"] == 13)
        for response in [(500, {}, "offline"), (200, {}, '{"results":{}}'), (207, {}, '{"results":{"A":{"status":500},"B":{}}}')]:
            with patch.object(obs, "http", return_value=response):
                self.assertTrue(obs.panel_values(item)[1])


if __name__ == "__main__":
    unittest.main()
