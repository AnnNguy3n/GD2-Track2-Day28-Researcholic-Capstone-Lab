"""silver/documents đã đạt contract -> vector qua LiteLLM -> collection docs trong Qdrant."""
from datetime import datetime, timezone

from .. import vector_index
from ..contract import require_passed
from ..registry import step

PAYLOAD = ["doc_id", "title", "category", "min_role", "content", "revision"]


@step("docs_embed", group="documents")
def docs_embed(run):
    silver = require_passed(run, "documents")
    documents = run.read("silver/documents", silver["versions"]["silver/documents"], PAYLOAD).to_pylist()
    upserted, deleted = vector_index.sync(documents)
    run.wrote(f"qdrant/{vector_index.COLLECTION}", silver["versions"]["silver/documents"], len(documents))
    # Ghi sau cùng. Nếu dừng trước dòng này thì lượt sau vẫn còn pending và so lại với Qdrant.
    run.lake.put("manifests/documents_index.json", {
        "points": len(documents), "silver_versions": silver["versions"], "source_offsets": silver["source_offsets"],
        "dimension": vector_index.DIMENSION, "index_version": vector_index.INDEX_VERSION,
        "indexed_at": datetime.now(timezone.utc).isoformat(), "airflow_run_id": run.airflow_run_id})
    return {"changed": bool(upserted or deleted), "points": len(documents), "upserted": upserted, "deleted": deleted}
