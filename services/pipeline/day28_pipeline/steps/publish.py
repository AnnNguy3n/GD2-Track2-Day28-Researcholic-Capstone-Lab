"""Công bố Gold: serving.account_features trong một transaction PostgreSQL, rồi manifests/latest.json."""
import json
from datetime import datetime, timezone

import psycopg

from ..contract import require_passed
from ..lake import query
from ..registry import NotReady, step
from .bronze import TABLE

COLUMNS = {"account_id": "text", "display_name": "text", "region": "text", "segment": "text", "status": "text", "credit_vnd": "bigint",
           "confirmed_orders": "bigint", "confirmed_total_vnd": "bigint", "open_credit_requests": "bigint"}
UPSERT = f"""
    INSERT INTO serving.account_features ({', '.join(COLUMNS)}, gold_version, published_at)
    SELECT r.*, %(version)s, %(at)s FROM jsonb_to_recordset(%(rows)s::jsonb) AS r({', '.join(f'{n} {t}' for n, t in COLUMNS.items())})
    ON CONFLICT (account_id) DO UPDATE SET {', '.join(f'{n} = excluded.{n}' for n in (*COLUMNS, 'gold_version', 'published_at') if n != 'account_id')}"""


def write_serving(facts, version, published_at):
    """Người đọc thấy trọn bản cũ hoặc trọn bản mới. Đăng nhập bằng role ingest, chỉ ghi được schema serving."""
    rows = facts.to_pylist()
    with psycopg.connect(connect_timeout=5, options="-c statement_timeout=30000 -c lock_timeout=10000") as connection:
        connection.execute(UPSERT, {"version": version, "at": published_at, "rows": json.dumps(rows, ensure_ascii=False)})
        connection.execute("DELETE FROM serving.account_features WHERE account_id <> ALL(%s)", ([row["account_id"] for row in rows],))


def newest_change(events, published):
    """source_ms của thay đổi mới nhất chưa được công bố. Sự kiện snapshot (op=r) không tính vì mốc của nó là lúc chụp."""
    rows = [{"topic": topic, "last": last} for topic, last in published.items()]
    seen = " OR ".join(f"(topic = '{row['topic']}' AND offset_id <= {row['last']})" for row in rows) or "false"
    return query(f"SELECT max(source_ms) AS ms FROM events WHERE op <> 'r' AND NOT ({seen})", events=events).column("ms")[0].as_py()


@step("publish", group="business")
def publish(run, write=write_serving):
    silver, built = require_passed(run, "business"), run.manifest("business_gold")
    if (built["silver_versions"], built["source_offsets"]) != (silver["versions"], silver["source_offsets"]):
        raise NotReady("Gold chưa được dựng từ bộ Silver hiện tại, chạy lại bước gold")
    tables, offsets = built["tables"], built["source_offsets"]
    version, latest = tables["gold/account_facts"]["version"], run.lake.get("manifests/latest.json")
    facts = run.read("gold/account_facts", version)

    if latest and latest["tables"] == tables:
        # Nguồn có sự kiện nhưng Gold không đổi, hoặc gọi lại cùng lượt. Chỉ ghi nhận đã xử lý tới đâu.
        if latest["source_offsets"] != offsets:
            run.lake.put("manifests/latest.json", {**latest, "source_offsets": offsets})
        run.wrote("serving.account_features", version, facts.num_rows)
        return {"changed": False, "gold_version": version}

    events = run.read(TABLE, columns=["topic", "offset_id", "op", "source_ms"])
    changed_ms = newest_change(events, latest["source_offsets"] if latest else {})
    now = datetime.now(timezone.utc)
    write(facts, version, now)
    run.wrote("serving.account_features", version, facts.num_rows)
    # Ghi manifest sau cùng. Nếu dừng trước dòng này, lần chạy sau ghi lại cùng phiên bản vào Postgres rồi mới công bố.
    delay = None if changed_ms is None else max(0.0, round(now.timestamp() - changed_ms / 1000, 3))
    run.lake.put("manifests/latest.json", {
        "gold_version": version, "published_at": now.isoformat(), "cdc_delay_seconds": delay,
        "cdc_kind": "snapshot" if changed_ms is None else "change", "cdc_source_ms": changed_ms,
        "tables": tables, "silver_versions": silver["versions"], "source_offsets": offsets, "airflow_run_id": run.airflow_run_id})
    run.wrote("manifests/latest.json")
    return {"changed": True, "gold_version": version, "cdc_delay_seconds": delay}
