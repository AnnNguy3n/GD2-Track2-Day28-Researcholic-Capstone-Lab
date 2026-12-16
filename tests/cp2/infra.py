"""Phần An: Kafka và Kafka Connect. Chạy riêng được: python tests/cp2/infra.py (cần make up PROFILES="core data")."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cp1"))
from harness import SECRETS, Suite, containers, docker_exec, http  # noqa: E402
from platform_core import GIB, verify_services, verify_usage  # noqa: E402

CONNECT = "http://127.0.0.1:28115"
EXPECTED = {
    "kafka": ("apache/kafka:3.9.1", int(1.2 * GIB), {}, {"core-net"}),
    "connect": ("quay.io/debezium/connect:3.2.0.Final", int(1.3 * GIB), {"28115": "8083"}, {"core-net"}),
}
INTERNAL_TOPICS = ("day28_connect_configs", "day28_connect_offsets", "day28_connect_statuses")


def kafka_cli(tool, *args, timeout=60):
    """Chạy công cụ trong container kafka. Đặt heap nhỏ để không cộng thêm 512 MiB vào giới hạn RAM của broker."""
    return docker_exec("kafka", f"/opt/kafka/bin/{tool}.sh", "--bootstrap-server", "127.0.0.1:9092", *args,
                       env={"KAFKA_HEAP_OPTS": "-Xmx128m"}, timeout=timeout)


def list_topics():
    result = kafka_cli("kafka-topics", "--list")
    if result.returncode:
        raise RuntimeError(f"không liệt kê được topic: {result.stderr.strip()[:200]}")
    return set(result.stdout.split())


def verify(t):
    found = containers()
    verify_services(t, found, EXPECTED, {"kafka": "/var/lib/kafka/data"})
    verify_usage(t, found, EXPECTED)

    quorum = kafka_cli("kafka-metadata-quorum", "describe", "--status").stdout
    leader = [line.split()[-1] for line in quorum.splitlines() if line.startswith("LeaderId")]
    t.check("Kafka chạy KRaft, nút 1 là controller", leader == ["1"], f"LeaderId {leader}")
    described = kafka_cli("kafka-topics", "--describe").stdout
    topics = [line for line in described.splitlines() if line.startswith("Topic:")]
    t.check("mọi topic có replication factor 1", topics and all("ReplicationFactor: 1" in line for line in topics), f"{len(topics)} topic")
    for name in INTERNAL_TOPICS:
        line = next((line for line in topics if line.split()[1] == name), "")
        t.check(f"{name} một partition, dọn theo khóa", "PartitionCount: 1" in line and "cleanup.policy=compact" in line)

    status, _, body = http("GET", f"{CONNECT}/connectors")
    t.check("GET /connectors từ máy host", status == 200 and isinstance(json.loads(body), list), f"HTTP {status}")
    status, _, body = http("GET", f"{CONNECT}/connector-plugins")
    plugins = {p["class"]: p["version"] for p in json.loads(body)} if status == 200 else {}
    version = plugins.get("io.debezium.connector.postgresql.PostgresConnector")
    t.check("Connect có plugin Debezium PostgreSQL", version == "3.2.0.Final", version)

    # Chỉ so giá trị trong bộ nhớ, không in ra.
    configs = kafka_cli("kafka-console-consumer", "--topic", "day28_connect_configs", "--partition", "0",
                        "--offset", "earliest", "--timeout-ms", "5000")
    total = [line for line in configs.stderr.splitlines() if line.startswith("Processed a total of")]
    t.check("topic cấu hình của Connect không chứa mật khẩu cdc", total and SECRETS["CDC_PASSWORD"] not in configs.stdout, " ".join(total))


if __name__ == "__main__":
    suite = Suite()
    suite.run("Kafka và Connect", verify)
    suite.finish()
