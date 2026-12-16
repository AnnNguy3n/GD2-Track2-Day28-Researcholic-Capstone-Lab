"""bronze/cdc -> silver/accounts, silver/orders, silver/credit_requests."""
from datetime import datetime, timezone

from ..lake import query
from ..registry import step
from .bronze import TABLE

# bảng -> (topic, {cột: kiểu}). TRY_CAST cho ra NULL khi giá trị sai kiểu, rồi contract sẽ bắt ở kiểm tra trường bắt buộc.
MODELS = {
    "silver/accounts": ("vin.crm.accounts", {"display_name": "VARCHAR", "region": "VARCHAR", "segment": "VARCHAR", "status": "VARCHAR",
                                             "credit_vnd": "BIGINT", "updated_at": "TIMESTAMPTZ"}),
    "silver/orders": ("vin.erp.orders", {"account_id": "VARCHAR", "amount_vnd": "BIGINT", "status": "VARCHAR", "updated_at": "TIMESTAMPTZ"}),
    "silver/credit_requests": ("vin.erp.credit_requests", {"account_id": "VARCHAR", "requested_vnd": "BIGINT", "reason": "VARCHAR",
                                                           "status": "VARCHAR", "idempotency_key": "VARCHAR", "updated_at": "TIMESTAMPTZ"}),
}


def latest_rows(topic, columns):
    """Chọn offset mới nhất của từng khóa TRƯỚC, rồi mới bỏ khóa có sự kiện cuối là delete.
    Debezium gửi lại sự kiện cũ ở offset khác cũng không sao, vì cả chuỗi được gửi lại theo đúng thứ tự."""
    typed = ", ".join(f"TRY_CAST(after_json ->> '$.{name}' AS {kind}) AS {name}" for name, kind in columns.items())
    return f"""
        WITH ranked AS (
            SELECT key_id, op, after_json, row_number() OVER (PARTITION BY key_id ORDER BY offset_id DESC) AS newest
            FROM events WHERE topic = '{topic}'
        )
        SELECT key_id AS id, {typed} FROM ranked WHERE newest = 1 AND op <> 'd' ORDER BY id"""


@step("silver", group="business")
def silver(run):
    events = run.read(TABLE)
    offsets = {row["topic"]: row["last"] for row in query("SELECT topic, max(offset_id) AS last FROM events GROUP BY topic ORDER BY topic", events=events).to_pylist()}
    versions, rows, changed = {}, {}, False
    for name, (topic, columns) in MODELS.items():
        table = query(latest_rows(topic, columns), events=events)
        versions[name], wrote = run.lake.overwrite(name, table, key="id")
        rows[name], changed = table.num_rows, changed or wrote
        run.wrote(name, versions[name], table.num_rows)
    # Ba bảng là ba commit riêng. Manifest này chốt bộ ba phiên bản đi cùng nhau, ghi sau cùng.
    run.lake.put("manifests/business_silver.json", {
        "versions": versions, "rows": rows, "source_offsets": offsets, "bronze_version": run.inputs[0][1],
        "airflow_run_id": run.airflow_run_id, "built_at": datetime.now(timezone.utc).isoformat()})
    return {"changed": changed, "versions": versions, "rows": rows}
