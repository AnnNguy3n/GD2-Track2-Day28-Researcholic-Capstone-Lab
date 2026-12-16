"""Kafka -> bronze/cdc. Chỉ nối thêm. Offset đã xử lý nằm trong chính commit Delta của dữ liệu."""
import time

import pyarrow as pa

from .. import config
from ..kafka_source import BadEvent, KafkaSource, parse
from ..lake import query
from ..metrics import CONTRACT_FAILURES
from ..registry import step

TABLE = "bronze/cdc"
SCHEMA = pa.schema([("topic", pa.string()), ("offset_id", pa.int64()), ("key_id", pa.string()), ("op", pa.string()),
                    ("after_json", pa.string()), ("source_ms", pa.int64())])


def positions(lake):
    """{topic: offset lớn nhất có dữ liệu trong Bronze}. Dùng làm dấu vết nguồn của Silver, Gold và lần công bố."""
    if lake.version(TABLE) is None:
        return {}
    events = lake.read(TABLE, columns=["topic", "offset_id"])
    return {row["topic"]: row["last"] for row in query("SELECT topic, max(offset_id) AS last FROM events GROUP BY topic ORDER BY topic", events=events).to_pylist()}


def split(topic, records):
    """Tách bản ghi Kafka thành (dòng Bronze, sự kiện sai, số tombstone)."""
    rows, bad, tombstones = [], [], 0
    for offset, key, value in records:
        try:
            event = parse(topic, key, value)
        except BadEvent as error:
            text = lambda raw: None if raw is None else raw.decode("utf-8", "replace")  # noqa: E731
            bad.append({"topic": topic, "offset_id": offset, "reason": str(error), "key": text(key), "value": text(value)})
            continue
        if event is None:
            tombstones += 1
        else:
            rows.append({"topic": topic, "offset_id": offset, **event})
    return rows, bad, tombstones


@step("bronze", group="business")
def bronze(run, source=KafkaSource):
    deadline = time.monotonic() + config.BRONZE_SECONDS
    count = {"rows": 0, "rejected": 0, "tombstones": 0}
    caught_up = True
    with source() as kafka:
        for topic, (low, end) in kafka.stable_ranges().items():
            last = run.lake.offset(TABLE, topic)
            if not low <= last + 1 <= end:
                # Topic bị tạo lại hoặc mất sự kiện cũ. Đọc tiếp sẽ bỏ sót trong im lặng nên phải dừng và báo.
                raise RuntimeError(f"{topic}: đã xử lý tới offset {last} nhưng Kafka chỉ có từ {low} đến {end - 1}")
            run.inputs.append((f"kafka/{topic}", end - 1))
            while last < end - 1 and time.monotonic() < deadline:
                records, reached = kafka.read(topic, last + 1, end, config.BRONZE_BATCH, deadline)
                if reached == last:
                    break
                rows, bad, tombstones = split(topic, records)
                for event in bad:  # ghi trước khi offset tiến, tên tệp cố định nên thử lại không sinh thêm tệp
                    path = run.lake.put(f"quarantine/cdc/{topic}/{event['offset_id']:012d}.json", event)
                    run.wrote(path, rows=1)
                run.lake.append(TABLE, pa.Table.from_pylist(rows, SCHEMA), {topic: reached}, partition_by=["topic"])
                if bad:
                    CONTRACT_FAILURES.labels("cdc", "envelope").inc(len(bad))
                last = reached
                count = {"rows": count["rows"] + len(rows), "rejected": count["rejected"] + len(bad), "tombstones": count["tombstones"] + tombstones}
            caught_up = caught_up and last >= end - 1

    run.wrote(TABLE, run.lake.version(TABLE), count["rows"])
    latest = run.lake.get("manifests/latest.json") or {"source_offsets": {}}
    return {
        "changed": count["rows"] > 0,
        # Còn dữ liệu trong Bronze chưa đi tới lần công bố nào, ví dụ lượt trước dừng giữa chừng hoặc contract không đạt.
        "pending": positions(run.lake) != latest["source_offsets"],
        # False khi hết thời gian mà chưa đọc tới điểm cắt. Lượt sau đọc tiếp, chưa dựng Silver từ dữ liệu thiếu.
        "caught_up": caught_up, **count}
