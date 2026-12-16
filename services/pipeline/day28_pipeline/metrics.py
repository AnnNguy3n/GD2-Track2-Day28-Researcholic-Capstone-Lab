"""Metrics của pipeline. Nhãn chỉ gồm tên bước, kết quả và tên kiểm tra, không có mã khách hay mã lượt chạy."""
from datetime import datetime

from prometheus_client import CollectorRegistry, Counter, disable_created_metrics, generate_latest
from prometheus_client.core import GaugeMetricFamily

disable_created_metrics()
REGISTRY = CollectorRegistry()
# ok: chạy xong, kể cả khi không có gì mới. failed: contract hoặc điều kiện chặn. error: lỗi hạ tầng hoặc lỗi mã.
OUTCOMES = ("ok", "failed", "error")
STEPS = Counter("day28_pipeline_steps", "Số lần chạy mỗi bước", ["step", "outcome"], registry=REGISTRY)
CONTRACT_FAILURES = Counter("day28_pipeline_contract_failures", "Số lần một kiểm tra phát hiện vi phạm", ["dataset", "check"], registry=REGISTRY)


class Publication:
    """Ba gauge đọc thẳng từ manifests/latest.json mỗi lần scrape, nên giá trị còn nguyên sau khi khởi động lại.
    Chưa công bố lần nào thì không phát gauge, thay vì phát số 0 dễ hiểu nhầm."""

    def __init__(self, lake):
        self.lake = lake

    def collect(self):
        try:
            latest = self.lake.get("manifests/latest.json")
        except OSError:
            return
        if not latest:
            return
        values = {
            "day28_pipeline_gold_version": ("Phiên bản gold/account_facts đã công bố", latest["gold_version"]),
            "day28_pipeline_published_seconds": ("Thời điểm công bố gần nhất, giây Unix", datetime.fromisoformat(latest["published_at"]).timestamp()),
            "day28_pipeline_cdc_delay_seconds": ("Từ lúc nguồn commit tới lúc công bố, của lần công bố gần nhất có thay đổi", latest["cdc_delay_seconds"]),
        }
        for name, (description, value) in values.items():
            if value is not None:
                yield GaugeMetricFamily(name, description, value=value)


def setup(lake, steps):
    REGISTRY.register(Publication(lake))
    for step in steps:  # có sẵn giá trị 0 để rate() và alert hoạt động từ lần chạy đầu
        for outcome in OUTCOMES:
            STEPS.labels(step, outcome)


def render():
    return generate_latest(REGISTRY)
