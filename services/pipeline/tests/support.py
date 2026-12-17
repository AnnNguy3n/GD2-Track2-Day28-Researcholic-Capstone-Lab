"""Kho lake tạm trên đĩa và Kafka giả lập trong bộ nhớ, để thử từng bước mà không cần dịch vụ nào đang chạy."""
import json
import os
import tempfile
from pathlib import Path

TOKEN = "token-chi-dung-trong-unit-test-0123456789"
METRICS = "metrics-chi-dung-trong-unit-test"
os.environ.update(PIPELINE_TOKEN=TOKEN, METRICS_TOKEN=METRICS, LAKE_URI=tempfile.mkdtemp(prefix="lake-api-"))
# Trong image, contract được mount ở /contracts. Chạy từ thư mục repo thì lấy thẳng thư mục contracts/.
if not Path("/contracts").exists():
    os.environ["CONTRACTS_DIR"] = str(Path(__file__).resolve().parents[3] / "contracts")

from day28_pipeline import registry  # noqa: E402
from day28_pipeline.kafka_source import TOPICS  # noqa: E402
from day28_pipeline.lake import Lake  # noqa: E402

registry.load_steps()
ACCOUNTS, ORDERS, REQUESTS = TOPICS
TIME = "2026-12-15T03:00:00.000000Z"


def account(number, credit=100_000_000, segment="sme", **more):
    return {"id": f"C-{number}", "display_name": f"Công ty {number}", "region": "Tây Nguyên", "segment": segment, "status": "active",
            "credit_vnd": credit, "updated_at": TIME, **more}


def order(number, account_id, amount=5_000_000, status="confirmed", **more):
    return {"id": f"O-{number}", "account_id": account_id, "amount_vnd": amount, "status": status, "updated_at": TIME, **more}


def request(number, account_id, status="submitted", **more):
    return {"id": f"R-{number}", "account_id": account_id, "requested_vnd": 200_000_000, "reason": "Mở rộng", "status": status,
            "idempotency_key": f"khoa-{number}", "updated_at": TIME, **more}


class FakeKafka:
    """Ba topic một partition. Gọi như một hàm để thay cho KafkaSource."""

    def __init__(self):
        self.topics, self.lost, self.clock = {topic: [] for topic in TOPICS}, {}, 1_797_000_000_000

    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def raw(self, topic, key, value):
        self.topics[topic].append((key, value))

    def send(self, topic, op, row=None, key=None):
        self.clock += 1000
        schema, table = TOPICS[topic][0].split(".")
        event = {"op": op, "before": None if op != "d" else {"id": key}, "after": row, "source": {"schema": schema, "table": table, "ts_ms": self.clock}}
        self.raw(topic, json.dumps({"id": key or row["id"]}).encode(), json.dumps(event, ensure_ascii=False).encode())

    def delete(self, topic, key):
        self.send(topic, "d", key=key)
        self.raw(topic, json.dumps({"id": key}).encode(), None)

    def stable_ranges(self):
        return {topic: (self.lost.get(topic, 0), len(records)) for topic, records in self.topics.items()}

    def read(self, topic, start, end, limit, deadline):
        chosen = [(offset, *self.topics[topic][offset]) for offset in range(start, min(end, start + limit))]
        return chosen, chosen[-1][0] if chosen else start - 1


class Pipeline:
    """Chạy các bước như DAG, với bước publish ghi vào một dict thay cho PostgreSQL."""

    def __init__(self):
        self.folder = tempfile.TemporaryDirectory()
        self.lake, self.kafka, self.serving = Lake(self.folder.name), FakeKafka(), {}
        self.runs = 0

    def seed(self):
        for row in (account(1), account(2, 900_000_000, "mid"), account(3, status="pending")):
            self.kafka.send(ACCOUNTS, "r", row)
        for row in (order(1, "C-1"), order(2, "C-1", 7_000_000), order(3, "C-1", 9_000_000, "paid"), order(4, "C-2", 3_000_000_000)):
            self.kafka.send(ORDERS, "r", row)
        for row in (request(1, "C-1"), request(2, "C-1"), request(3, "C-1"), request(4, "C-2", "approved")):
            self.kafka.send(REQUESTS, "r", row)

    def write(self, facts, version, at):
        self.serving = {row["account_id"]: {**row, "gold_version": version} for row in facts.to_pylist()}

    def step(self, name, run_id="thu", **replace):
        group, function = registry.STEPS[name]
        extra = {"bronze": {"source": self.kafka}, "publish": {"write": self.write}}.get(name, {}) | replace
        registry.STEPS[name] = (group, lambda run: function(run, **extra))
        try:
            return registry.execute(self.lake, name, run_id)
        finally:
            registry.STEPS[name] = (group, function)

    def dag(self):
        """Trả kết quả từng bước, dừng sau Bronze nếu không còn việc, giống ShortCircuit trong DAG."""
        self.runs += 1
        results = {"bronze": self.step("bronze", f"luot-{self.runs}")}
        if (results["bronze"]["changed"] or results["bronze"]["pending"]) and results["bronze"]["caught_up"]:
            for name in ("silver", "contract", "gold", "publish"):
                results[name] = self.step(name, f"luot-{self.runs}")
        return results

    def latest(self):
        return self.lake.get("manifests/latest.json")

    def facts(self):
        return {row["account_id"]: row for row in self.lake.read("gold/account_facts", self.latest()["gold_version"]).to_pylist()}

    def versions(self):
        names = ("bronze/cdc", "silver/accounts", "silver/orders", "silver/credit_requests", "gold/account_facts", "gold/region_summary")
        return {name: self.lake.version(name) for name in names}
