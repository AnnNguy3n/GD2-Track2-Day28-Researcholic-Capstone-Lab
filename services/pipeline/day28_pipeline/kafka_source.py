"""Đọc topic CDC bằng offset do pipeline tự giữ. Không commit offset nên không tạo consumer group."""
import json
import re
import time

from confluent_kafka import OFFSET_INVALID, Consumer, KafkaError, KafkaException, TopicPartition

from . import config

# topic -> (schema.bảng nguồn, tiền tố của id)
TOPICS = {
    "vin.crm.accounts": ("crm.accounts", "C"),
    "vin.erp.orders": ("erp.orders", "O"),
    "vin.erp.credit_requests": ("erp.credit_requests", "R"),
}
TIMEOUT = 10


class BadEvent(Exception):
    """Sự kiện sai envelope, phải đưa vào quarantine."""


def parse(topic, key, value):
    """Trả các cột của một dòng Bronze, hoặc None nếu là tombstone."""
    if value is None:
        return None
    table, prefix = TOPICS[topic]
    try:
        key, event = json.loads(key or b"null"), json.loads(value)
    except ValueError as error:
        raise BadEvent(f"không phải JSON: {error}") from None
    identity = key.get("id") if isinstance(key, dict) else None
    if not isinstance(identity, str) or not re.fullmatch(rf"{prefix}-[0-9]+", identity):
        raise BadEvent(f"khóa phải có id dạng {prefix}-<số>")
    if not isinstance(event, dict) or event.get("op") not in ("r", "c", "u", "d"):
        raise BadEvent("op phải là r, c, u hoặc d")
    source = event.get("source")
    if not isinstance(source, dict) or f"{source.get('schema')}.{source.get('table')}" != table:
        raise BadEvent(f"source phải là bảng {table}")
    if type(source.get("ts_ms")) is not int or source["ts_ms"] <= 0:
        raise BadEvent("thiếu source.ts_ms")
    after = event.get("after")
    if event["op"] == "d":
        if after is not None:
            raise BadEvent("op=d phải có after rỗng")
    elif not isinstance(after, dict) or after.get("id") != identity:
        raise BadEvent("after.id phải trùng với khóa")
    return {"key_id": identity, "op": event["op"], "source_ms": source["ts_ms"],
            "after_json": None if after is None else json.dumps(after, ensure_ascii=False, sort_keys=True)}


class KafkaSource:
    def __init__(self):
        self.consumer = Consumer({
            "bootstrap.servers": config.KAFKA_BOOTSTRAP, "group.id": "day28-pipeline", "enable.auto.commit": False,
            "enable.partition.eof": True, "auto.offset.reset": "error", "socket.timeout.ms": TIMEOUT * 1000})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.consumer.close()

    def ranges(self):
        """{topic: (offset đầu còn giữ, offset kế tiếp sẽ ghi)}"""
        return {topic: self.consumer.get_watermark_offsets(TopicPartition(topic, 0), timeout=TIMEOUT) for topic in TOPICS}

    def stable_ranges(self, quiet=0.5, limit=5):
        """Một transaction sửa nhiều bảng tới các topic lệch nhau vài mili giây. Chờ tới khi cả ba topic đứng yên
        rồi mới chốt điểm cắt, tránh thấy đơn hàng trước khi thấy khách của nó. Nguồn ghi liên tục thì chốt sau limit giây."""
        deadline, seen = time.monotonic() + limit, self.ranges()
        while time.monotonic() < deadline:
            time.sleep(quiet)
            now = self.ranges()
            if now == seen:
                break
            seen = now
        return seen

    def read(self, topic, start, end, limit, deadline):
        """Đọc tối đa limit bản ghi trong [start, end). Trả (danh sách (offset, khóa, giá trị), offset cuối đã đi qua)."""
        self.consumer.assign([TopicPartition(topic, 0, start)])
        records, last = [], start - 1
        while last < end - 1 and len(records) < limit and time.monotonic() < deadline:
            for message in self.consumer.consume(min(500, limit - len(records)), timeout=1.0):
                error = message.error()
                if error is None:
                    # Kafka có thể nhận thêm bản ghi sau khi stable_ranges chốt end.
                    # Không đánh dấu các offset ngoài [start, end) là đã xử lý.
                    if message.offset() >= end:
                        last = end - 1
                        break
                    records.append((message.offset(), message.key(), message.value()))
                    last = message.offset()
                elif error.code() == KafkaError._PARTITION_EOF:
                    if message.offset() != OFFSET_INVALID:
                        last = max(last, min(end, message.offset()) - 1)
                else:
                    raise KafkaException(error)
        self.consumer.unassign()
        return records, last
