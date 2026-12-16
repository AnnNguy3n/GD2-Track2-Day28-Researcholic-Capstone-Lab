"""Ghi và đọc OpenLineage RunEvent trong lineage/YYYYMMDD/ (ngày theo UTC)."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

NAMESPACE = "vin-day28"
PRODUCER = "https://github.com/AnnNguy3n/GD2-Track2-Day28-Researcholic-Capstone-Lab"
SPEC = "https://openlineage.io/spec"


def facet(schema, **fields):
    return {"_producer": PRODUCER, "_schemaURL": f"{SPEC}/facets/{schema}", **fields}


def dataset(name, version=None, rows=None, output=False):
    entry = {"namespace": "s3://lake", "name": name, "facets": {}}
    if version is not None:
        entry["facets"]["version"] = facet("1-0-1/DatasetVersionDatasetFacet.json#/$defs/DatasetVersionDatasetFacet", datasetVersion=str(version))
    if output:
        entry["outputFacets"] = {} if rows is None else {"outputStatistics": facet(
            "1-0-2/OutputStatisticsOutputDatasetFacet.json#/$defs/OutputStatisticsOutputDatasetFacet", rowCount=rows)}
    return entry


def emit(run, event_type, error=None):
    """Mỗi lần gọi một bước có runId riêng. START và COMPLETE hoặc FAIL của lần đó dùng chung runId.
    Mã lượt chạy Airflow nằm trong facet parent và airflow để gom các bước của cùng một lượt DAG."""
    now = datetime.now(timezone.utc)
    facets = {
        "parent": facet("1-1-0/ParentRunFacet.json#/$defs/ParentRunFacet",
                        run={"runId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{NAMESPACE}/{run.group}/{run.airflow_run_id}"))},
                        job={"namespace": NAMESPACE, "name": run.group}),
        "airflow": {"_producer": PRODUCER, "_schemaURL": f"{SPEC}/2-0-2/OpenLineage.json#/$defs/RunFacet", "airflowRunId": run.airflow_run_id},
    }
    if error:
        facets["errorMessage"] = facet("1-0-1/ErrorMessageRunFacet.json#/$defs/ErrorMessageRunFacet", message=error, programmingLanguage="python")
    event = {
        "eventType": event_type, "eventTime": now.isoformat(), "producer": PRODUCER,
        "schemaURL": f"{SPEC}/2-0-2/OpenLineage.json#/$defs/RunEvent",
        "run": {"runId": run.run_id, "facets": facets},
        "job": {"namespace": NAMESPACE, "name": f"{run.group}.{run.step}", "facets": {}},
        "inputs": [dataset(*item) for item in run.inputs], "outputs": [dataset(*item, output=True) for item in run.outputs],
    }
    return run.lake.put(f"lineage/{now:%Y%m%d}/{now:%H%M%S%f}-{run.step}-{run.run_id[:8]}-{event_type}.json", event)


def recent(lake, limit):
    """Các sự kiện mới nhất trước. Tên tệp bắt đầu bằng thời điểm nên chỉ cần liệt kê, không phải đọc hết."""
    paths = []
    for day in reversed(lake.list("lineage")):
        paths += reversed(lake.list(day))
        if len(paths) >= limit:
            break
    with ThreadPoolExecutor(8) as pool:
        return [{"path": path, **event} for path, event in zip(paths[:limit], pool.map(lake.get, paths[:limit]))]
