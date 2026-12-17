"""Token, mã trả về, đọc đúng phiên bản đã công bố và metrics."""
import re
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from .support import METRICS, TOKEN, Pipeline, account, ACCOUNTS  # đặt biến môi trường trước khi nạp main

from day28_pipeline import main, registry  # noqa: E402

PATHS = ["/publication", "/facts/C-1", "/gold/region_summary", "/tables", "/lineage/events", "/metrics"]


class Api(unittest.TestCase):
    def setUp(self):
        self.p = Pipeline()
        main.gold_rows.cache_clear()
        patcher = patch.object(main, "lake", self.p.lake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.p.folder.cleanup)
        self.client = TestClient(main.app)
        self.good = {"Authorization": f"Bearer {TOKEN}"}

    def get(self, path):
        return self.client.get(path, headers=self.good)

    def test_token(self):
        for headers in ({}, {"Authorization": "Bearer sai"}, {"Authorization": f"Basic {TOKEN}"}, {"Authorization": "Bearer "}):
            for path in PATHS:
                self.assertEqual(self.client.get(path, headers=headers).status_code, 401, path)
            self.assertEqual(self.client.post("/steps/bronze", headers=headers, json={"airflow_run_id": "x"}).status_code, 401)
        self.assertEqual(self.client.get("/health").status_code, 200)
        for path in ("/docs", "/openapi.json"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_metrics_token_only_reads_metrics(self):
        headers = {"Authorization": f"Bearer {METRICS}"}
        self.assertEqual(self.client.get("/metrics", headers=headers).status_code, 200)
        for path in PATHS[:-1]:
            self.assertEqual(self.client.get(path, headers=headers).status_code, 401, path)
        self.assertEqual(self.client.post("/steps/bronze", headers=headers, json={"airflow_run_id": "x"}).status_code, 401)

    def test_before_first_publication(self):
        for path in PATHS[:3]:
            self.assertEqual(self.get(path).status_code, 503, path)
        self.assertTrue(all(table["version"] is None for table in self.get("/tables").json()["tables"]))
        self.assertEqual(self.get("/lineage/events").json(), {"events": []})

    def test_step_requests(self):
        post = lambda name, body: self.client.post(f"/steps/{name}", headers=self.good, json=body).status_code  # noqa: E731
        self.assertEqual(post("khong_co", {"airflow_run_id": "x"}), 404)
        self.assertEqual(post("silver", {}), 422)
        self.assertEqual(post("silver", {"airflow_run_id": "x"}), 409)  # chưa có Bronze
        with patch.dict(registry.STEPS, {"silver": ("business", lambda run: 1 / 0)}):
            response = self.client.post("/steps/silver", headers=self.good, json={"airflow_run_id": "x"})
        self.assertEqual((response.status_code, response.json()["changed"]), (500, False))
        with registry.LOCKS["business"], patch.object(registry, "LOCK_SECONDS", 0.01):
            self.assertEqual(post("silver", {"airflow_run_id": "x"}), 503)

    def test_reads_only_published_version(self):
        self.p.seed()
        self.p.dag()
        old = self.get("/facts/C-1").json()
        regions = self.get("/gold/region_summary").json()
        self.p.kafka.send(ACCOUNTS, "u", account(1, 222_000_000))
        for name in ("bronze", "silver", "contract", "gold"):  # Gold mới đã ghi nhưng chưa publish
            self.p.step(name)
        self.assertEqual(self.p.lake.version("gold/account_facts"), old["gold_version"] + 1)
        self.assertEqual(self.get("/facts/C-1").json(), old)
        self.assertEqual(self.get("/gold/region_summary").json(), regions)
        self.p.step("publish")
        new = self.get("/facts/C-1").json()
        self.assertEqual((new["credit_vnd"], new["gold_version"]), (222_000_000, old["gold_version"] + 1))
        self.assertEqual(self.get("/facts/C-404").status_code, 404)

    def test_lineage_limit(self):
        self.p.seed()
        self.p.dag()
        events = self.get("/lineage/events?limit=4").json()["events"]
        self.assertEqual([e["eventType"] for e in events], ["COMPLETE", "START"] * 2)
        self.assertEqual(events[0]["run"]["runId"], events[1]["run"]["runId"])
        self.assertEqual(events[0]["run"]["facets"]["airflow"]["airflowRunId"], "luot-1")
        facts = next(o for o in events[0]["outputs"] if o["name"] == "serving.account_features")
        self.assertEqual((facts["facets"]["version"]["datasetVersion"], facts["outputFacets"]["outputStatistics"]["rowCount"]), ("0", 3))
        self.assertEqual(self.get("/lineage/events?limit=0").status_code, 422)

    def test_metrics(self):
        from prometheus_client import CollectorRegistry, generate_latest

        from day28_pipeline.metrics import Publication
        fresh = CollectorRegistry()  # như một tiến trình vừa khởi động, chưa chạy bước nào
        fresh.register(Publication(self.p.lake))
        self.assertEqual(generate_latest(fresh), b"")
        self.p.seed()
        self.p.dag()
        self.p.kafka.send(ACCOUNTS, "u", account(1, 111_000_000))
        self.p.dag()
        text = generate_latest(fresh).decode()
        for name in ("gold_version 1.0", "published_seconds 1", "cdc_delay_seconds "):
            self.assertIn(f"\nday28_pipeline_{name}", text)
        exposed = self.get("/metrics").text
        self.assertTrue(re.search(r'day28_pipeline_steps_total\{outcome="ok",step="publish"\} [1-9]', exposed))
        self.assertNotIn("luot-", exposed)


if __name__ == "__main__":
    unittest.main()
