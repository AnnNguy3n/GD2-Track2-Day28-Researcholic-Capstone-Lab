"""Các bất biến của DAG nghiệp vụ: không trùng, không mất, contract chặn công bố, dừng giữa chừng thì chạy tiếp được."""
import json
import unittest
from unittest.mock import patch

from day28_pipeline import config, contract, lineage
from day28_pipeline.lake import query
from day28_pipeline.registry import NotReady, Rejected

from .support import ACCOUNTS, ORDERS, Pipeline, account, order, request


class Business(unittest.TestCase):
    def setUp(self):
        self.p = Pipeline()
        self.p.seed()
        self.first = self.p.dag()

    def tearDown(self):
        self.p.folder.cleanup()

    def test_first_run_publishes_every_row(self):
        self.assertEqual(self.first["bronze"]["rows"], 11)
        self.assertTrue(self.first["publish"]["changed"])
        latest = self.p.latest()
        self.assertEqual((latest["cdc_kind"], latest["cdc_delay_seconds"]), ("snapshot", None))
        self.assertEqual(set(self.p.serving), {"C-1", "C-2", "C-3"})

    def test_failure_after_serving_before_manifest(self):
        previous = self.p.latest()
        self.p.kafka.send(ACCOUNTS, "u", account(1, 300_000_000))
        put = self.p.lake.put

        def fail_latest(path, value):
            if path == "manifests/latest.json":
                raise OSError("Không ghi được manifest")
            return put(path, value)

        with patch.object(self.p.lake, "put", fail_latest), self.assertRaises(OSError):
            self.p.dag()
        self.assertEqual(self.p.latest(), previous)
        self.assertEqual(self.p.serving["C-1"]["credit_vnd"], 300_000_000)
        version = self.p.serving["C-1"]["gold_version"]
        self.assertGreater(version, previous["gold_version"])
        retry = self.p.dag()
        self.assertFalse(retry["bronze"]["changed"])
        self.assertTrue(retry["bronze"]["pending"])
        self.assertEqual(self.p.latest()["gold_version"], version)
        self.assertEqual(self.p.facts()["C-1"]["credit_vnd"], 300_000_000)

    def test_join_does_not_multiply(self):
        facts = self.p.facts()
        # C-1 có 2 đơn confirmed, 1 đơn paid và 3 yêu cầu submitted.
        self.assertEqual((facts["C-1"]["confirmed_orders"], facts["C-1"]["confirmed_total_vnd"], facts["C-1"]["open_credit_requests"]), (2, 12_000_000, 3))
        self.assertEqual(facts["C-2"]["confirmed_total_vnd"], 3_000_000_000)
        self.assertEqual((facts["C-3"]["confirmed_orders"], facts["C-3"]["confirmed_total_vnd"], facts["C-3"]["open_credit_requests"]), (0, 0, 0))
        region = self.p.lake.read("gold/region_summary").to_pylist()
        self.assertEqual([(r["accounts"], r["confirmed_orders"], r["confirmed_total_vnd"]) for r in region], [(3, 3, 3_012_000_000)])

    def test_replay_changes_nothing(self):
        before = self.p.versions(), self.p.latest(), self.p.lake.table("bronze/cdc").count()
        again = self.p.dag()
        self.assertEqual(list(again), ["bronze"])
        self.assertEqual((again["bronze"]["changed"], again["bronze"]["pending"]), (False, False))
        for name in ("bronze", "silver", "contract", "gold", "publish"):  # gọi lại thẳng từng bước của lượt cũ
            self.assertFalse(self.p.step(name, "luot-1")["changed"], name)
        self.assertEqual(before, (self.p.versions(), self.p.latest(), self.p.lake.table("bronze/cdc").count()))

    def test_update_and_delete(self):
        version = self.p.latest()["gold_version"]
        self.p.kafka.send(ACCOUNTS, "u", account(1, 150_000_000))
        self.p.kafka.delete(ACCOUNTS, "C-3")
        self.p.dag()
        self.assertEqual(self.p.latest()["gold_version"], version + 1)
        self.assertEqual(self.p.latest()["cdc_kind"], "change")
        self.assertEqual(self.p.facts()["C-1"]["credit_vnd"], 150_000_000)
        self.assertNotIn("C-3", self.p.facts())
        self.assertNotIn("C-3", self.p.serving)
        self.p.kafka.send(ACCOUNTS, "c", account(3, 70_000_000))  # tạo lại khách đã xóa
        self.p.dag()
        self.assertEqual(self.p.facts()["C-3"]["credit_vnd"], 70_000_000)

    def test_redelivered_events_converge(self):
        """Sau sự cố, Debezium gửi lại cả chuỗi ở offset mới: hai lần sửa và một lần xóa."""
        for _ in range(2):
            self.p.kafka.send(ACCOUNTS, "u", account(1, 110_000_000))
            self.p.kafka.send(ACCOUNTS, "u", account(1, 120_000_000))
            self.p.kafka.delete(ACCOUNTS, "C-3")
            self.p.dag()
            self.assertEqual(self.p.facts()["C-1"]["credit_vnd"], 120_000_000)
            self.assertNotIn("C-3", self.p.facts())
        self.assertEqual(self.p.latest()["gold_version"], 1)  # lần gửi lại không sinh Gold mới
        rows = self.p.lake.read("bronze/cdc", columns=["topic", "offset_id"]).to_pylist()
        self.assertEqual(len(rows), len({(r["topic"], r["offset_id"]) for r in rows}))

    def test_tombstone_only_batch_advances_offset(self):
        self.p.kafka.raw(ACCOUNTS, b'{"id":"C-3"}', None)
        result = self.p.dag()["bronze"]
        self.assertEqual((result["changed"], result["pending"], result["tombstones"]), (False, False, 1))
        self.assertEqual(self.p.lake.offset("bronze/cdc", ACCOUNTS), 3)
        self.assertEqual(self.p.step("bronze")["tombstones"], 0)

    def test_bad_envelopes_are_quarantined(self):
        good = json.loads(self.p.kafka.topics[ACCOUNTS][0][1])
        cases = [(b'{"id":"X-1"}', good), (None, good), (b'{"id":"C-1"}', {**good, "op": "t"}), (b'{"id":"C-9"}', good),
                 (b'{"id":"C-1"}', {**good, "source": {**good["source"], "table": "orders"}}), (b'{"id":"C-1"}', {**good, "source": {}})]
        for key, event in cases:
            self.p.kafka.raw(ACCOUNTS, key, json.dumps(event).encode())
        self.p.kafka.raw(ACCOUNTS, b'{"id":"C-1"}', b"khong phai json")
        rows = self.p.lake.table("bronze/cdc").count()
        result = self.p.dag()["bronze"]
        self.assertEqual((result["changed"], result["rejected"]), (False, 7))
        self.assertEqual(self.p.lake.table("bronze/cdc").count(), rows)
        self.assertEqual(len(self.p.lake.list(f"quarantine/cdc/{ACCOUNTS}")), 7)
        self.assertEqual(self.p.step("bronze")["rejected"], 0)  # offset đã tiến nên không lặp lại

    def test_over_cap_blocks_publish_until_fixed(self):
        before = self.p.versions(), self.p.latest(), self.p.serving
        self.p.kafka.send(ACCOUNTS, "u", account(1, 400_000_001))
        for _ in range(2):  # lượt sau Kafka rỗng nhưng lỗi còn nguyên thì vẫn phải báo
            with self.assertRaises(Rejected) as caught:
                self.p.dag()
        body = caught.exception.body
        self.assertEqual([(f["check"], f["violations"]) for f in body["failed"]], [("accounts_credit_cap_sme", 1)])
        self.assertEqual([r["row"]["id"] for r in self.p.lake.get(body["quarantine"])["rows"]], ["C-1"])
        self.assertFalse(self.p.lake.get(body["report"])["ok"])
        self.assertEqual(len(self.p.lake.list("quarantine/business")), 1)
        for name in ("gold", "publish"):  # gọi thẳng API cũng không vượt qua được
            with self.assertRaises(NotReady):
                self.p.step(name)
        after = self.p.versions()
        self.assertEqual((after["gold/account_facts"], self.p.latest(), self.p.serving), (before[0]["gold/account_facts"], *before[1:]))
        events = lineage.recent(self.p.lake, 500)
        self.assertIn(("business.contract", "FAIL"), {(e["job"]["name"], e["eventType"]) for e in events})

        self.p.kafka.send(ACCOUNTS, "u", account(1, 400_000_000))
        self.p.dag()
        self.assertEqual(self.p.facts()["C-1"]["credit_vnd"], 400_000_000)

    def test_contract_change_requires_new_check(self):
        with patch.object(contract, "load", return_value=(None, "băm khác", {}, [])), self.assertRaises(NotReady):
            self.p.step("gold")

    def test_stop_after_bronze_then_empty_kafka(self):
        self.p.kafka.send(ACCOUNTS, "u", account(1, 130_000_000))
        self.assertTrue(self.p.step("bronze")["changed"])  # dừng tại đây, các bước sau chưa chạy
        result = self.p.dag()
        self.assertEqual((result["bronze"]["changed"], result["bronze"]["pending"]), (False, True))
        self.assertEqual(self.p.facts()["C-1"]["credit_vnd"], 130_000_000)

    def test_failure_at_every_write(self):
        """Cho lần ghi thứ 1, 2, 3... của một lượt bị lỗi. Lượt kế tiếp luôn phải tự về đúng trạng thái."""
        for failing in range(1, 40):
            credit = 100_000_000 + failing * 1_000_000
            self.p.kafka.send(ACCOUNTS, "u", account(1, credit))
            calls = {"n": 0}

            def maybe_fail(function):
                def wrapper(*args, **kwargs):
                    calls["n"] += 1
                    if calls["n"] == failing:
                        raise OSError("mất kết nối")
                    return function(*args, **kwargs)
                return wrapper

            lake = self.p.lake
            with patch.object(lake, "put", maybe_fail(lake.put)), patch.object(lake, "append", maybe_fail(lake.append)), \
                    patch.object(lake, "overwrite", maybe_fail(lake.overwrite)), patch.object(self.p, "write", maybe_fail(self.p.write)):
                try:
                    self.p.dag()
                    finished = True
                except OSError:
                    finished = False
            self.p.dag()
            self.assertEqual(self.p.facts()["C-1"]["credit_vnd"], credit, f"lỗi ở lần ghi {failing}")
            self.assertEqual(self.p.serving["C-1"]["credit_vnd"], credit)
            self.assertEqual(self.p.serving["C-1"]["gold_version"], self.p.latest()["gold_version"])
            rows = lake.read("bronze/cdc", columns=["topic", "offset_id"]).to_pylist()
            self.assertEqual(len(rows), 11 + failing)
            self.assertEqual(len(rows), len({(r["topic"], r["offset_id"]) for r in rows}))
            if finished:
                break
        self.assertGreater(failing, 15)  # đã thật sự đi qua mọi điểm ghi của một lượt

    def test_small_batches(self):
        for number in range(10, 17):
            self.p.kafka.send(ACCOUNTS, "c", account(number))
        with patch.object(config, "BRONZE_BATCH", 3):
            self.assertEqual(self.p.dag()["bronze"]["rows"], 7)
        self.assertEqual(len(self.p.facts()), 10)

    def test_out_of_time_waits_for_next_run(self):
        self.p.kafka.send(ORDERS, "c", order(9, "C-1"))
        with patch.object(config, "BRONZE_SECONDS", -1):
            result = self.p.dag()
        self.assertEqual(list(result), ["bronze"])
        self.assertFalse(result["bronze"]["caught_up"])
        self.p.dag()
        self.assertEqual(self.p.facts()["C-1"]["confirmed_orders"], 3)

    def test_lost_kafka_history_is_an_error(self):
        self.p.kafka.lost[ACCOUNTS] = 99
        with self.assertRaises(RuntimeError):
            self.p.step("bronze")


class ContractChecks(unittest.TestCase):
    """Mỗi kiểm tra trong business.yaml phải bắt được đúng lỗi của nó, và không báo nhầm trên dữ liệu sạch."""

    CLEAN = {"accounts": [account(1), account(2, 900_000_000, "mid"), account(3, 5_000_000_000, "enterprise")],
             "orders": [order(1, "C-1")], "credit_requests": [request(1, "C-1")]}
    BROKEN = {
        "accounts_not_empty": {"accounts": []},
        "accounts_id_unique": {"accounts": [account(1), account(1)]},
        "accounts_id_format": {"accounts": [account(1), account("x")]},
        "accounts_required_fields": {"accounts": [account(1), account(2, display_name="  ")]},
        "accounts_segment_domain": {"accounts": [account(1), account(2, segment=None)]},
        "accounts_status_domain": {"accounts": [account(1), account(2, status="vip")]},
        "accounts_credit_not_negative": {"accounts": [account(1), account(2, credit=None)]},
        "accounts_credit_cap_sme": {"accounts": [account(1), account(2, 400_000_001)]},
        "accounts_credit_cap_mid": {"accounts": [account(1), account(2, 2_000_000_001, "mid")]},
        "accounts_credit_cap_enterprise": {"accounts": [account(1), account(2, 10_000_000_001, "enterprise")]},
        "orders_not_empty": {"orders": []},
        "orders_id_unique": {"orders": [order(1, "C-1"), order(1, "C-1")]},
        "orders_status_domain": {"orders": [order(1, "C-1", status="done")]},
        "orders_amount_not_negative": {"orders": [order(1, "C-1", amount=-1)]},
        "orders_account_exists": {"orders": [order(1, "C-404")]},
        "credit_requests_not_empty": {"credit_requests": []},
        "credit_requests_id_unique": {"credit_requests": [request(1, "C-1"), request(1, "C-1", idempotency_key="khoa-khac")]},
        "credit_requests_status_domain": {"credit_requests": [request(1, "C-1", "done")]},
        "credit_requests_amount_positive": {"credit_requests": [request(1, "C-1", requested_vnd=0)]},
        "credit_requests_required_fields": {"credit_requests": [request(1, "C-1", reason=None)]},
        "credit_requests_key_unique": {"credit_requests": [request(1, "C-1"), request(2, "C-1", idempotency_key="khoa-1")]},
        "credit_requests_account_exists": {"credit_requests": [request(1, None)]},
    }

    def failures(self, change):
        import pyarrow as pa

        from day28_pipeline.steps.silver import MODELS
        kinds = {"VARCHAR": pa.string(), "BIGINT": pa.int64(), "TIMESTAMPTZ": pa.string()}
        tables = {}
        for path, (_, columns) in MODELS.items():
            name = path.split("/")[1]
            schema = pa.schema([("id", pa.string()), *((column, kinds[kind]) for column, kind in columns.items())])
            tables[name] = pa.Table.from_pylist({**self.CLEAN, **change}[name], schema)
        results, rows = contract.evaluate(contract.load("business")[3], tables)
        failed = {r["check"] for r in results if r["violations"]}
        self.assertEqual(failed, {r["check"] for r in rows})  # kiểm tra nào rớt cũng lấy được dòng sai cho quarantine
        return failed

    def test_clean_data_passes(self):
        self.assertEqual(self.failures({}), set())

    def test_each_check_catches_its_violation(self):
        self.assertEqual(set(self.BROKEN), {check["name"] for check in contract.load("business")[3]})
        for name, change in self.BROKEN.items():
            with self.subTest(name):
                self.assertIn(name, self.failures(change))


class Sql(unittest.TestCase):
    def test_wrong_types_become_null(self):
        import pyarrow as pa

        from day28_pipeline.steps.silver import MODELS, latest_rows
        events = pa.Table.from_pylist([{"topic": ACCOUNTS, "offset_id": 1, "key_id": "C-1", "op": "c", "source_ms": 1,
                                        "after_json": json.dumps(account(1, credit="nhiều", updated_at="hôm nay"))}])
        row = query(latest_rows(*MODELS["silver/accounts"]), events=events).to_pylist()[0]
        self.assertEqual((row["credit_vnd"], row["updated_at"]), (None, None))


if __name__ == "__main__":
    unittest.main()
