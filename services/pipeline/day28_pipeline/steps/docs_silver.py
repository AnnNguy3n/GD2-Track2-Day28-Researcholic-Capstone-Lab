"""bronze/documents -> silver/documents: bản hiện hành của mỗi tài liệu."""
from datetime import datetime, timezone

from ..lake import query
from ..registry import step
from .docs_bronze import LATEST, TABLE


@step("docs_silver", group="documents")
def docs_silver(run):
    events = run.read(TABLE)
    table = query(f"SELECT doc_id, title, category, min_role, content, revision, source_file, schema_error "
                  f"FROM ({LATEST}) WHERE op <> 'd' ORDER BY source_file", events=events)
    version, changed = run.lake.overwrite("silver/documents", table, key="source_file")
    run.wrote("silver/documents", version, table.num_rows)
    run.lake.put("manifests/documents_silver.json", {
        "versions": {"silver/documents": version}, "rows": {"silver/documents": table.num_rows},
        "source_offsets": {"documents": query("SELECT max(seq) AS last FROM events", events=events).column("last")[0].as_py()},
        "bronze_version": run.inputs[0][1], "airflow_run_id": run.airflow_run_id, "built_at": datetime.now(timezone.utc).isoformat()})
    return {"changed": changed, "version": version, "rows": table.num_rows}
