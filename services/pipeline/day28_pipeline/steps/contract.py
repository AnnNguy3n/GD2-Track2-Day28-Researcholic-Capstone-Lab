"""Kiểm contracts/business.yaml trên bộ Silver hiện tại. Có vi phạm thì trả 422 và Gold không được dựng."""
from ..contract import enforce
from ..registry import step


@step("contract", group="business")
def contract(run):
    return enforce(run, "business")
