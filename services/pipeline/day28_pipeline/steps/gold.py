"""Silver đã đạt contract -> gold/account_facts và gold/region_summary."""
from datetime import datetime, timezone

from ..contract import require_passed
from ..lake import query
from ..registry import step

# Tổng hợp đơn hàng và yêu cầu riêng theo khách TRƯỚC khi JOIN, nếu không số đơn sẽ nhân với số yêu cầu.
# Theo docs/CP0.md, đơn xác nhận là status = 'confirmed'. Đơn paid là chỉ số khác, dùng cho điều kiện nâng hạn mức.
ACCOUNT_FACTS = """
    WITH confirmed AS (
        SELECT account_id, count(*) AS orders, sum(amount_vnd) AS total FROM orders WHERE status = 'confirmed' GROUP BY account_id
    ), waiting AS (
        SELECT account_id, count(*) AS requests FROM credit_requests WHERE status = 'submitted' GROUP BY account_id
    )
    SELECT a.id AS account_id, a.display_name, a.region, a.segment, a.status, a.credit_vnd,
           CAST(coalesce(c.orders, 0) AS BIGINT) AS confirmed_orders,
           CAST(coalesce(c.total, 0) AS BIGINT) AS confirmed_total_vnd,
           CAST(coalesce(w.requests, 0) AS BIGINT) AS open_credit_requests
    FROM accounts a LEFT JOIN confirmed c ON c.account_id = a.id LEFT JOIN waiting w ON w.account_id = a.id
    ORDER BY a.id"""
REGION_SUMMARY = """
    SELECT region, count(*) AS accounts, CAST(sum(credit_vnd) AS BIGINT) AS credit_vnd, CAST(sum(confirmed_orders) AS BIGINT) AS confirmed_orders,
           CAST(sum(confirmed_total_vnd) AS BIGINT) AS confirmed_total_vnd, CAST(sum(open_credit_requests) AS BIGINT) AS open_credit_requests
    FROM facts GROUP BY region ORDER BY region"""


@step("gold", group="business")
def gold(run):
    silver = require_passed(run, "business")
    source = {name.split("/")[1]: run.read(name, version) for name, version in silver["versions"].items()}
    facts = query(ACCOUNT_FACTS, **source)
    regions = query(REGION_SUMMARY, facts=facts)
    tables, changed = {}, False
    for name, table, key in (("gold/region_summary", regions, "region"), ("gold/account_facts", facts, "account_id")):
        version, wrote = run.lake.overwrite(name, table, key)
        tables[name], changed = {"version": version, "rows": table.num_rows}, changed or wrote
        run.wrote(name, version, table.num_rows)
    run.lake.put("manifests/business_gold.json", {
        "tables": tables, "silver_versions": silver["versions"], "source_offsets": silver["source_offsets"],
        "airflow_run_id": run.airflow_run_id, "built_at": datetime.now(timezone.utc).isoformat()})
    return {"changed": changed, "tables": tables}
