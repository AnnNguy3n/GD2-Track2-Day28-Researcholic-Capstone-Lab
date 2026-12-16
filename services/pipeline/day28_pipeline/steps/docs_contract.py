"""Kiểm contracts/documents.yaml. Có vi phạm thì trả 422 và chỉ mục đang dùng trong Qdrant giữ nguyên."""
from ..contract import enforce
from ..registry import step


@step("docs_contract", group="documents")
def docs_contract(run):
    return enforce(run, "documents")
