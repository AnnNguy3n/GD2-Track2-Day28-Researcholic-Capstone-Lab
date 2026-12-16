"""Phần Hưng: publication, slot, connector và sự kiện thật trong Kafka.

Chạy riêng: python tests/cp2/cdc.py verify|live|first
  verify : chỉ đọc. Trạng thái CDC, và các sự kiện snapshot khớp bộ sinh. Chạy được bất cứ lúc nào.
  live   : sửa hạn mức một khách, thêm rồi xóa một khách thử, đo độ trễ, trả lại giá trị cũ.
  first  : chỉ dùng trên hệ vừa dựng, khi chưa ai sửa dữ liệu. Snapshot phải khớp từng dòng với PostgreSQL.
"""
import json
import queue
import random
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cp1"))
from harness import Suite, containers, docker_exec, http, wait_for  # noqa: E402
from postgres import admin_sql  # noqa: E402

from dataset import SEGMENT_CAP, TABLES, database_rows, dataset, loaded_seed, normalize, test_exact_load  # noqa: E402
from infra import CONNECT, kafka_cli, list_topics  # noqa: E402

CONNECTOR = "vin-postgres"
TOPICS = {name: f"vin.{table}" for name, table in TABLES.items()}
LIMIT_SECONDS = 5  # ngưỡng cho "trong vài giây" của guides/PHASES.md
MAX_LAG = 256 * 2**20
HEARTBEAT = "__debezium-heartbeat.vin"
MAX_SILENCE = 45  # connector gửi heartbeat mỗi 10 giây
CONSUME = ("--partition", "0", "--property", "print.timestamp=true", "--property", "print.offset=true",
           "--property", "print.key=true", "--property", "print.value=true")


def parse_record(line):
    """CreateTime:<ms> TAB Offset:<n> TAB <khóa> TAB <giá trị>. Tombstone có giá trị là chữ null."""
    created, offset, key, value = line.rstrip("\n").split("\t", 3)
    return {"created_ms": int(created.split(":")[1]), "offset": int(offset.split(":")[1]),
            "key": json.loads(key)["id"], "value": json.loads(value)}


def end_offset(topic):
    result = kafka_cli("kafka-get-offsets", "--topic", topic)
    name, partition, offset = result.stdout.strip().rsplit(":", 2)  # lỗi nếu topic có nhiều hơn một partition
    if (name, partition) != (topic, "0"):
        raise RuntimeError(f"{topic} không có đúng một partition: {result.stdout!r}")
    return int(offset)


def read_topic(topic):
    """Đọc thật từ offset 0 tới cuối bằng consumer không thuộc group nào, nên không đụng offset của ai."""
    end = end_offset(topic)
    if end == 0:
        return []
    result = kafka_cli("kafka-console-consumer", "--topic", topic, "--offset", "earliest", "--max-messages", str(end),
                       "--timeout-ms", "20000", *CONSUME, timeout=90)
    records = [parse_record(line) for line in result.stdout.splitlines() if line.startswith("CreateTime:")]
    if [r["offset"] for r in records] != list(range(end)):
        raise RuntimeError(f"{topic}: cần offset 0 đến {end - 1}, đọc được {len(records)} bản ghi")
    return records


def heartbeat_age():
    """Số giây từ sự kiện heartbeat cuối cùng, theo đồng hồ của container Kafka."""
    end = end_offset(HEARTBEAT)
    if end == 0:
        return float("inf")
    result = kafka_cli("kafka-console-consumer", "--topic", HEARTBEAT, "--partition", "0", "--offset", str(end - 1), "--max-messages", "1",
                       "--timeout-ms", "10000", "--property", "print.timestamp=true", "--property", "print.value=false")
    now = docker_exec("kafka", "date", "+%s").stdout
    return int(now) - int(result.stdout.split(":")[1]) / 1000


class Tail:
    """Consumer chạy nền, dùng để đo độ trễ. Bắt đầu từ bản ghi cuối cùng đã có để biết chắc consumer đã sẵn sàng."""

    def __init__(self, topic):
        self.topic, self.start = topic, end_offset(topic)
        command = ["docker", "exec", "-e", "KAFKA_HEAP_OPTS=-Xmx128m", containers()["kafka"]["id"],
                   "timeout", "120", "/opt/kafka/bin/kafka-console-consumer.sh", "--bootstrap-server", "127.0.0.1:9092",
                   "--topic", topic, "--offset", str(self.start - 1), *CONSUME]
        self.process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.lines = queue.Queue()
        threading.Thread(target=self.pump, daemon=True).start()

    def pump(self):
        for line in self.process.stdout:
            self.lines.put((time.monotonic(), line))

    def __enter__(self):
        ready = self.next(lambda r: r["offset"] == self.start - 1, 30)
        if ready is None:
            raise RuntimeError(f"consumer của {self.topic} không sẵn sàng")
        return self

    def __exit__(self, *_):
        self.process.terminate()

    def next(self, wanted, seconds):
        """Bản ghi kế tiếp thỏa điều kiện, kèm thời điểm đọc được. Hết giờ thì trả None."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            try:
                seen, line = self.lines.get(timeout=left)
            except queue.Empty:
                break
            record = parse_record(line)
            if wanted(record):
                return {**record, "seen": seen}
        return None


def transaction(sql):
    """Chạy một transaction, trả (mã transaction, thời điểm ngay trước khi gửi lệnh)."""
    sent = time.monotonic()
    result = admin_sql("capstone", f"BEGIN; {sql} RETURNING 1; SELECT 'xid=' || pg_current_xact_id()::xid; COMMIT;")
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:300])
    if result.stdout.splitlines()[:1] != ["1"]:
        raise RuntimeError("Dòng đã thay đổi hoặc không tồn tại, dừng phép thử CDC")
    return int(next(line for line in result.stdout.splitlines() if line.startswith("xid="))[4:]), sent


def verify(t):
    rows = admin_sql("capstone", "SELECT pubinsert AND pubupdate AND pubdelete, puballtables, pg_get_userbyid(pubowner) FROM pg_publication "
                                 "WHERE pubname = 'day28_publication'").stdout.strip()
    t.check("day28_publication do postgres sở hữu, phát insert, update, delete", rows == "t|f|postgres", rows)
    tables = admin_sql("capstone", "SELECT schemaname || '.' || tablename FROM pg_publication_tables WHERE pubname = 'day28_publication' ORDER BY 1").stdout.split()
    t.check("publication gồm đúng ba bảng nguồn", tables == sorted(TABLES.values()), ", ".join(tables))
    names = admin_sql("capstone", "SELECT pubname FROM pg_publication").stdout.split()
    t.check("không có publication tự sinh", names == ["day28_publication"], ", ".join(names))
    owned = admin_sql("capstone", "SELECT count(*) FROM pg_class WHERE relowner = 'cdc'::regrole").stdout.strip()
    role = admin_sql("capstone", "SELECT rolreplication, rolsuper FROM pg_roles WHERE rolname = 'cdc'").stdout.strip()
    t.check("cdc có REPLICATION, không là superuser, không sở hữu bảng nào", (role, owned) == ("t|f", "0"), f"{role}, {owned} bảng")

    slot = lambda: admin_sql("capstone", "SELECT slot_name, plugin, temporary, active, pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn)::bigint "  # noqa: E731
                                         "FROM pg_replication_slots WHERE database = 'capstone'").stdout.strip()
    wait_for(lambda: "|t|" in slot(), 30, 2)
    name, plugin, temporary, active, lag = (slot().split("\n")[0] + "||||").split("|")[:5]
    t.check("đúng một slot bền vững, pgoutput, đang hoạt động",
            len(slot().splitlines()) == 1 and (name, plugin, temporary, active) == ("day28_slot", "pgoutput", "f", "t"), slot().replace("\n", " "))
    t.check("WAL bị slot giữ lại dưới 256 MiB", lag.isdigit() and int(lag) < MAX_LAG, f"{int(lag or 0) / 2**20:.2f} MiB")

    status, _, body = http("GET", f"{CONNECT}/connectors")
    t.check("đúng một connector", status == 200 and json.loads(body) == [CONNECTOR], body.strip()[:100])
    status, _, body = http("GET", f"{CONNECT}/connectors/{CONNECTOR}/status")
    state = json.loads(body) if status == 200 else {"connector": {"state": f"HTTP {status}"}, "tasks": []}
    states = [task["state"] for task in state["tasks"]]
    t.check("connector RUNNING và task RUNNING", state["connector"]["state"] == "RUNNING" and states == ["RUNNING"],
            f"connector {state['connector']['state']}, task {states}")
    status, _, body = http("GET", f"{CONNECT}/connectors/{CONNECTOR}/config")
    config = json.loads(body) if status == 200 else {}
    t.check("REST API chỉ trả tham chiếu tới mật khẩu", config.get("database.password") == "${env:CDC_PASSWORD}")

    # Heartbeat đi hết đường Postgres -> WAL -> Debezium -> Kafka, nên đo được CDC còn chảy mà không phải sửa dữ liệu.
    last = wait_for(lambda: heartbeat_age() < MAX_SILENCE, 30, 5)[0]
    t.check(f"sự kiện heartbeat mới nhất trong Kafka chưa quá {MAX_SILENCE} giây", last, f"{heartbeat_age():.1f} giây trước")

    topics = list_topics()
    found = sorted(name for name in topics if name.startswith("vin."))
    t.check("đúng ba topic vin.*", found == sorted(TOPICS.values()), ", ".join(found))
    verify_snapshot(t)


def verify_snapshot(t):
    """Đáp án lấy từ bộ sinh theo seed đã nạp, nên vẫn đúng sau khi dữ liệu nghiệp vụ thay đổi."""
    expected = dataset(loaded_seed())
    for name, topic in TOPICS.items():
        records = [r for r in read_topic(topic) if r["value"] and r["value"]["op"] == "r"]
        keys = {r["key"] for r in records}
        t.check(f"{topic}: snapshot đủ khóa, không trùng", len(records) == len(keys) and keys == set(expected[name]),
                f"{len(records)} sự kiện op=r, {len(keys)} khóa, cần {len(expected[name])}")


def test_first_snapshot(t):
    """So toàn bộ topic với PostgreSQL. Có bất kỳ sự kiện nào khác op=r là không còn ở trạng thái vừa dựng."""
    groups = consumer_groups()
    for name, topic in TOPICS.items():
        table = TABLES[name]
        rows = database_rows(name)
        wait_for(lambda: end_offset(topic) >= len(rows), 60, 2)  # noqa: B023
        records = read_topic(topic)
        ops = dict(Counter(r["value"]["op"] if r["value"] else "tombstone" for r in records))
        if not t.check(f"{topic}: chỉ có op=r, số sự kiện bằng số dòng SQL", ops == {"r": len(rows)}, f"SQL {len(rows)} dòng, Kafka {ops}"):
            continue
        keys = [r["key"] for r in records]
        t.check(f"{topic}: không thiếu, không thừa, không trùng khóa", len(keys) == len(set(keys)) and set(keys) == set(rows),
                f"thiếu {len(set(rows) - set(keys))}, thừa {len(set(keys) - set(rows))}, trùng {len(keys) - len(set(keys))}")
        source = {(r["value"]["source"]["db"], f"{r['value']['source']['schema']}.{r['value']['source']['table']}") for r in records}
        t.check(f"{topic}: đúng bảng nguồn", source == {("capstone", table)}, source)
        wrong = [r["key"] for r in records if r["key"] != r["value"]["after"]["id"] or normalize(r["value"]["after"]) != rows.get(r["key"])]
        t.check(f"{topic}: mọi cột trong after bằng PostgreSQL", not wrong, f"{len(wrong)} dòng lệch")
    t.check("việc đọc không tạo consumer group nào", consumer_groups() == groups, f"{len(groups)} group")


def consumer_groups():
    return set(kafka_cli("kafka-consumer-groups", "--list").stdout.split())


def test_update(t):
    """Sửa credit_vnd của một khách thật rồi trả lại giá trị cũ."""
    topic = TOPICS["accounts"]
    customers = [r for r in database_rows("accounts").values() if r["status"] == "active" and 10**7 <= r["credit_vnd"] <= SEGMENT_CAP[r["segment"]]]
    chosen = random.choice(customers)
    key, old = chosen["id"], chosen["credit_vnd"]
    new = old + 10**7 if old + 10**7 <= SEGMENT_CAP[chosen["segment"]] else old - 10**7
    if not key.startswith("C-") or not key[2:].isascii() or not key[2:].isdigit():
        raise ValueError("Mã khách không đúng dạng C-<số>")
    original, version = admin_sql("capstone", f"SELECT updated_at, xmin FROM crm.accounts WHERE id = '{key}'").stdout.strip().split("|")
    groups = consumer_groups()

    def matches(xid, credit):
        return lambda r: (r["offset"] >= tail.start and r["key"] == key and r["value"] and r["value"]["op"] == "u"
                          and r["value"]["source"]["txId"] == xid and r["value"]["after"]["credit_vnd"] == credit)

    with Tail(topic) as tail:
        xid, sent = transaction(f"UPDATE crm.accounts SET credit_vnd = {new}, updated_at = now() "
                                f"WHERE id = '{key}' AND credit_vnd = {old} AND xmin = '{version}'")
        try:
            event = tail.next(matches(xid, new), 60)
            if t.check(f"{key} ({chosen['segment']}): thấy op=u với hạn mức mới", event is not None,
                       f"{old:,} thành {new:,} VND, offset cuối trước khi sửa {tail.start - 1}, transaction {xid}"
                       + (f", sự kiện ở offset {event['offset']}" if event else ", không thấy sau 60 giây")):
                seconds = event["seen"] - sent
                t.check(f"đọc được trong {LIMIT_SECONDS} giây kể từ lúc gửi UPDATE", seconds <= LIMIT_SECONDS, f"{seconds:.3f} giây")
                source = event["value"]["source"]["ts_ms"]
                t.check("độ trễ từ lúc commit tới lúc vào Kafka", 0 <= event["created_ms"] - source <= LIMIT_SECONDS * 1000,
                        f"{event['created_ms'] - source} ms (thời điểm ghi Kafka trừ source.ts_ms)")
        finally:
            xid, _ = transaction(f"UPDATE crm.accounts SET credit_vnd = {old}, updated_at = '{original}' WHERE id = '{key}' AND xmin = '{xid}'")
        event = tail.next(matches(xid, old), 60)
        t.check("trả lại hạn mức cũ cũng sinh sự kiện", event is not None, event and f"offset {event['offset']}")
    t.check("dòng trong PostgreSQL trở về đúng như trước khi thử", database_rows("accounts")[key] == chosen)
    t.check("việc đọc không tạo consumer group nào", consumer_groups() == groups, f"{len(groups)} group")


def test_insert_delete(t):
    """Khách thử có id ngoài dải của bộ sinh. Xóa sinh hai bản ghi: op=d rồi tombstone."""
    topic, key = TOPICS["accounts"], f"C-{random.randrange(900_000_000, 1_000_000_000)}"
    with Tail(topic) as tail:
        mine = lambda op: lambda r: r["key"] == key and (r["value"] or {}).get("op") == op  # noqa: E731
        # Chỉ dọn phiên bản dòng vừa tạo thành công, kể cả khi đọc Kafka bị lỗi.
        xid, _ = transaction("INSERT INTO crm.accounts (id, display_name, region, segment, status, credit_vnd) "
                             f"VALUES ('{key}', 'Công ty thử CDC', 'Tây Nguyên', 'sme', 'pending', 50000000)")
        try:
            event = tail.next(mine("c"), 30)
            t.check("thêm khách: op=c, before rỗng, after đủ dữ liệu", event and event["value"]["before"] is None
                    and event["value"]["after"]["display_name"] == "Công ty thử CDC", event and f"{key}, offset {event['offset']}")
        finally:
            transaction(f"DELETE FROM crm.accounts WHERE id = '{key}' AND xmin = '{xid}'")
        deleted = tail.next(mine("d"), 30)
        t.check("xóa khách: op=d, after rỗng, before.id là khóa", deleted and deleted["value"]["after"] is None
                and deleted["value"]["before"]["id"] == key, deleted and f"offset {deleted['offset']}")
        tombstone = tail.next(lambda r: r["key"] == key, 30)
        t.check("ngay sau đó là tombstone cùng khóa, giá trị null", tombstone and tombstone["value"] is None
                and tombstone["offset"] == deleted["offset"] + 1, tombstone and f"offset {tombstone['offset']}")


def test_duplicate(t):
    """Mô phỏng ID đã có để không mạo hiểm xóa khách thật nếu có lỗi."""
    from unittest.mock import patch

    with patch.object(sys.modules[__name__], "Tail"), patch.object(
        sys.modules[__name__], "transaction", side_effect=RuntimeError("trùng khóa")
    ) as query:
        try:
            test_insert_delete(t)
        except RuntimeError as error:
            if str(error) != "trùng khóa":
                raise
        t.check("INSERT lỗi không được xóa dòng có sẵn", query.call_count == 1
                and query.call_args.args[0].startswith("INSERT"))


def test_live(t):
    test_update(t)
    test_insert_delete(t)


GROUPS = {
    "verify": [("Trạng thái CDC", verify)],
    "live": [("Sự kiện trực tiếp", test_live)],
    "first": [("Dữ liệu vừa nạp", test_exact_load), ("Snapshot lần đầu", test_first_snapshot)],
}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in GROUPS:
        sys.exit(__doc__)
    suite = Suite()
    for title, function in GROUPS[sys.argv[1]]:
        suite.run(title, function)
    suite.finish()
