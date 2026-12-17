"""Metrics chung. Nhãn chỉ nhận tên tool, vai trò và kết quả nằm trong danh sách cố định, không có mã khách hay token."""
from prometheus_client import CollectorRegistry, Counter, Histogram, disable_created_metrics, generate_latest  # noqa: F401

from .auth import ROLES, TOOL_ROLES

disable_created_metrics()
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
REGISTRY = CollectorRegistry()
DENIED = Counter("day28_agent_tool_denied", "Số lần một vai trò bị từ chối gọi tool", ["tool", "role"], registry=REGISTRY)
AUTH_FAILURES = Counter("day28_auth_failures", "Số request bị từ chối khi xác thực", ["reason"], registry=REGISTRY)
AUTH_REASONS = ("missing", "invalid", "expired", "role")


def setup(tools):
    """Tạo sẵn giá trị 0 để rate() và alert hoạt động từ lần từ chối đầu tiên."""
    for reason in AUTH_REASONS:
        AUTH_FAILURES.labels(reason)
    for tool in tools:
        for role in ROLES:
            if role not in TOOL_ROLES[tool]:
                DENIED.labels(tool, role)


def render():
    return generate_latest(REGISTRY)
