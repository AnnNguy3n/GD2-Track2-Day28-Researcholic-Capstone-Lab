"""Kafka vẫn nhận dữ liệu giữa lúc chốt watermark và lúc đọc batch."""
import time
import unittest
from unittest.mock import Mock, patch

from confluent_kafka import KafkaError

from day28_pipeline.kafka_source import KafkaSource


def message(offset, eof=False):
    msg = Mock()
    msg.offset.return_value = offset
    msg.error.return_value = KafkaError(KafkaError._PARTITION_EOF) if eof else None
    msg.key.return_value, msg.value.return_value = b"key", b"value"
    return msg


class Cutoff(unittest.TestCase):
    @patch("day28_pipeline.kafka_source.Consumer")
    def test_records_arriving_after_cutoff_are_read_next_time(self, consumer):
        consumer.return_value.consume.side_effect = [
            [message(200), message(201), message(202, eof=True)], [message(201)]]
        with KafkaSource() as source:
            rows, last = source.read("topic", 200, 201, 50, time.monotonic() + 5)
            self.assertEqual(([r[0] for r in rows], last), ([200], 200))
            rows, last = source.read("topic", last + 1, 202, 50, time.monotonic() + 5)
            self.assertEqual(([r[0] for r in rows], last), ([201], 201))

    @patch("day28_pipeline.kafka_source.Consumer")
    def test_eof_after_cutoff(self, consumer):
        consumer.return_value.consume.return_value = [message(200), message(209, eof=True)]
        with KafkaSource() as source:
            _, last = source.read("topic", 200, 201, 50, time.monotonic() + 5)
            self.assertEqual(last, 200)
