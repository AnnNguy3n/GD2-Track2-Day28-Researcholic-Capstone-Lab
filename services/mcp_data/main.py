"""mcp-data: năm công cụ chỉ đọc. CRM và ERP đọc thẳng Postgres bằng agent_app, Gold và lineage đọc qua API của pipeline."""
import logging
import os
import unicodedata
from typing import Annotated, Any, Literal

import httpx
import psycopg
from psycopg.rows import dict_row
from pydantic import Field

from day28_common.mcp_server import ToolFailure, build, unavailable

from .catalog import CATALOG

log = logging.getLogger("uvicorn.error")
PIPELINE_URL = os.environ.get("PIPELINE_URL", "http://pipeline:8000")
AccountId = Annotated[str, Field(pattern=r"^C-[0-9]{1,18}$", description="Mã khách, dạng C-<số>")]
Limit = Annotated[int, Field(strict=True, ge=1, le=100, description="Số dòng tối đa, từ 1 đến 100")]
# Mỗi phiên chỉ đọc và tự dừng sau 5 giây, kể cả khi quyền của agent_app sau này bị nới nhầm.
SESSION = "-c default_transaction_read_only=on -c statement_timeout=5000 -c timezone=UTC"
STATUSES = {"orders": ("draft", "confirmed", "paid"), "credit_requests": ("submitted", "approved", "rejected")}
QUERIES = {
    "orders": "SELECT id, account_id, amount_vnd, status, updated_at, count(*) OVER () AS total FROM erp.orders",
    # Không trả idempotency_key: ai biết khóa có thể gửi lại đúng yêu cầu đó.
    "credit_requests": "SELECT id, account_id, requested_vnd, reason, status, updated_at, count(*) OVER () AS total FROM erp.credit_requests",
}


def clean(text):
    if text and "\x00" in text:  # Postgres không nhận ký tự này
        raise ToolFailure("invalid_argument", "tham số chứa ký tự không hợp lệ")
    return text


async def select(sql, filters, limit, order):
    """filters: {biểu thức cố định trong mã: giá trị}. Giá trị luôn đi qua tham số của câu lệnh, không ghép vào SQL."""
    chosen = {expression: value for expression, value in filters.items() if value is not None}
    where = f" WHERE {' AND '.join(chosen)}" if chosen else ""
    try:
        async with await psycopg.AsyncConnection.connect(connect_timeout=5, options=SESSION, row_factory=dict_row) as connection:
            rows = await (await connection.execute(f"{sql}{where} ORDER BY {order} LIMIT %s", [*chosen.values(), limit])).fetchall()
    except psycopg.Error as error:
        log.error("Postgres lỗi: %s", type(error).__name__)
        raise unavailable("cơ sở dữ liệu") from None
    total = rows[0]["total"] if rows else 0
    for row in rows:
        del row["total"]
        row["updated_at"] = row["updated_at"].isoformat()
    return {"total": total, "count": len(rows), "rows": rows}


async def pipeline(path, params=None):
    """Trả JSON của pipeline. 404 và 503 được báo đúng nghĩa, không trả số 0 thay cho dữ liệu thiếu."""
    headers = {"Authorization": f"Bearer {os.environ.get('PIPELINE_TOKEN', '')}"}
    try:
        async with httpx.AsyncClient(base_url=PIPELINE_URL, headers=headers, timeout=10) as client:
            response = await client.get(path, params=params)
            body = response.json()
    except (httpx.HTTPError, ValueError) as error:
        log.error("pipeline lỗi: %s", type(error).__name__)
        raise unavailable("dịch vụ Gold") from None
    if response.status_code == 404:
        raise ToolFailure("not_found", "không có khách này trong bản Gold đã công bố")
    if response.status_code == 503:
        raise ToolFailure("unavailable", "Gold chưa được công bố lần nào")
    if response.status_code != 200:
        log.error("pipeline trả HTTP %s", response.status_code)
        raise unavailable("dịch vụ Gold")
    return body


async def describe_dataset(
    name: Annotated[str | None, Field(max_length=64, description="Tên bộ dữ liệu, ví dụ crm.accounts. Bỏ trống để liệt kê tất cả")] = None,
) -> dict[str, Any]:
    """Mô tả các bộ dữ liệu đang có, ý nghĩa từng cột và công cụ dùng để đọc.

    Dùng khi chưa biết số liệu nằm ở đâu hoặc cần định nghĩa, ví dụ confirmed khác paid thế nào. Không trả dữ liệu khách hàng.
    Quyền: viewer, analyst, admin, research."""
    if name is None:
        return {"datasets": [{"name": key, "description": value["description"], "tool": value["tool"]} for key, value in CATALOG.items()]}
    if name not in CATALOG:
        raise ToolFailure("not_found", f"không có bộ dữ liệu này. Các tên hợp lệ: {', '.join(CATALOG)}")
    return {"name": name, **CATALOG[name]}


async def read_crm(
    account_id: AccountId | None = None,
    region: Annotated[str | None, Field(min_length=1, max_length=64, description="Tên vùng đầy đủ, ví dụ Tây Nguyên")] = None,
    segment: Annotated[Literal["sme", "mid", "enterprise"] | None, Field(description="Phân khúc khách hàng")] = None,
    limit: Limit = 20,
) -> dict[str, Any]:
    """Đọc khách hàng trong CRM: tên, vùng, phân khúc, trạng thái, hạn mức tín dụng hiện tại (credit_vnd, đơn vị VND).

    Dùng khi hỏi về thông tin hoặc hạn mức của một khách, hay liệt kê khách theo vùng, phân khúc. Các điều kiện được kết hợp bằng VÀ.
    total là số khách khớp điều kiện, count là số dòng trả về. count bằng 0 nghĩa là không có khách nào khớp.
    Quyền: viewer, analyst, admin."""
    region = unicodedata.normalize("NFC", region.strip()) if region else None
    result = await select(
        "SELECT id, display_name, region, segment, status, credit_vnd, updated_at, count(*) OVER () AS total FROM crm.accounts",
        {"id = %s": account_id, "lower(region) = lower(%s)": clean(region), "segment = %s": segment}, limit, "id")
    return {"source": "crm.accounts", **result}


async def read_erp(
    account_id: AccountId | None = None,
    kind: Annotated[Literal["orders", "credit_requests"], Field(description="orders là đơn hàng, credit_requests là yêu cầu nâng hạn mức")] = "orders",
    status: Annotated[str | None, Field(max_length=16, description="orders: draft, confirmed, paid. credit_requests: submitted, approved, rejected")] = None,
    limit: Limit = 20,
) -> dict[str, Any]:
    """Đọc đơn hàng hoặc yêu cầu nâng hạn mức trong ERP, mới nhất trước.

    Dùng khi cần chi tiết từng đơn hoặc từng yêu cầu. confirmed (đã xác nhận) và paid (đã thanh toán) là hai trạng thái khác nhau.
    Cần tổng doanh thu xác nhận thì dùng query_gold, không tự cộng từ các dòng ở đây. total là số dòng khớp, có thể lớn hơn count.
    Quyền: analyst, admin."""
    if status is not None and status not in STATUSES[kind]:
        raise ToolFailure("invalid_argument", f"status của {kind} phải là một trong: {', '.join(STATUSES[kind])}")
    result = await select(QUERIES[kind], {"account_id = %s": account_id, "status = %s": status}, limit, "updated_at DESC, id")
    return {"source": f"erp.{kind}", **result}


async def query_gold(
    view: Annotated[Literal["account_facts", "region_summary"], Field(description="account_facts cho một khách, region_summary cho mọi vùng")] = "account_facts",
    account_id: AccountId | None = None,
) -> dict[str, Any]:
    """Đọc số liệu Gold đã công bố, kèm gold_version và published_at của đúng bản đã đọc.

    account_facts cần account_id, trả hạn mức, số đơn confirmed, doanh thu xác nhận (confirmed_total_vnd, không gồm đơn paid) và số yêu cầu đang mở.
    region_summary trả tổng hợp của mọi vùng, không nhận account_id. Khi trích số liệu phải nêu gold_version.
    Quyền: viewer, analyst, admin."""
    if view == "region_summary":
        if account_id:
            raise ToolFailure("invalid_argument", "region_summary không nhận account_id")
        return {"view": view, **await pipeline("/gold/region_summary")}
    if not account_id:
        raise ToolFailure("invalid_argument", "account_facts cần account_id")
    return {"view": view, **await pipeline(f"/facts/{account_id}")}


def brief(event):
    """Rút gọn một OpenLineage RunEvent. Chỉ giữ loại lỗi, vì nội dung lỗi có thể chứa thông tin nội bộ."""
    def table(item):
        version = item.get("facets", {}).get("version", {}).get("datasetVersion")
        rows = item.get("outputFacets", {}).get("outputStatistics", {}).get("rowCount")
        return {"name": item["name"], "version": version} | ({} if rows is None else {"rows": rows})

    facets = event["run"].get("facets", {})
    error = facets.get("errorMessage", {}).get("message")
    return {
        "time": event["eventTime"], "type": event["eventType"], "job": event["job"]["name"], "run_id": event["run"]["runId"],
        "airflow_run_id": facets.get("airflow", {}).get("airflowRunId"),
        "inputs": [table(item) for item in event.get("inputs", [])], "outputs": [table(item) for item in event.get("outputs", [])],
    } | ({"error": error.split(":", 1)[0]} if error else {})


async def get_lineage(
    limit: Annotated[int, Field(strict=True, ge=1, le=50, description="Số sự kiện gần nhất, từ 1 đến 50")] = 10,
) -> dict[str, Any]:
    """Cho biết số liệu Gold đi từ đâu tới: các bước pipeline gần nhất, bảng vào, bảng ra, phiên bản và số dòng.

    Dùng khi hỏi dữ liệu lấy từ phiên bản nào, nguồn nào hoặc bước nào vừa chạy. gold_version là phiên bản đang được công bố.
    Quyền: viewer, analyst, admin."""
    publication = await pipeline("/publication")
    events = (await pipeline("/lineage/events", {"limit": limit}))["events"]
    return {"gold_version": publication["gold_version"], "published_at": publication["published_at"],
            "count": len(events), "events": [brief(event) for event in events]}


app = build("mcp-data", "Đọc CRM, ERP, số liệu Gold và nguồn gốc dữ liệu. Không có công cụ ghi.",
            [describe_dataset, read_crm, read_erp, query_gold, get_lineage])
