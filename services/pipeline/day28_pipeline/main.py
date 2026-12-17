"""HTTP API của pipeline theo docs/API-SPEC.md. Mọi đường dẫn trừ /health cần bearer PIPELINE_TOKEN."""
import logging
import secrets
from functools import lru_cache

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from . import config, lineage, metrics, registry
from .kafka_source import TOPICS
from .lake import Lake

log = logging.getLogger("uvicorn.error")
if len(config.TOKEN) < 24:
    raise SystemExit("thiếu PIPELINE_TOKEN hoặc token ngắn hơn 24 ký tự")

TABLES = ("bronze/cdc", "bronze/documents", "silver/accounts", "silver/orders", "silver/credit_requests", "silver/documents",
          "gold/account_facts", "gold/region_summary")
lake = Lake(config.LAKE_URI, config.LAKE_ENDPOINT, config.LAKE_ACCESS_KEY, config.LAKE_SECRET_KEY)
registry.load_steps()
metrics.setup(lake, registry.STEPS)


def bearer(*accepted):
    """Kiểm bearer với đúng các token được nêu. Token rỗng không bao giờ được chấp nhận."""
    def authorize(credentials: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
        given = credentials.credentials.encode() if credentials else b""
        if not any([token and secrets.compare_digest(given, token.encode()) for token in accepted]):
            raise HTTPException(401, "thiếu hoặc sai token", {"WWW-Authenticate": "Bearer"})
    return authorize


app = FastAPI(title="day28-pipeline", docs_url=None, redoc_url=None, openapi_url=None)
protected = [Depends(bearer(config.TOKEN))]


class StepRequest(BaseModel):
    airflow_run_id: str = Field(min_length=1, max_length=250)


@app.get("/health")
def health():
    return {"status": "ok", "steps": sorted(registry.STEPS)}


@app.post("/steps/{name}", dependencies=protected)
def run_step(name: str, request: StepRequest):
    if name not in registry.STEPS:
        raise HTTPException(404, f"không có bước {name}")
    try:
        return registry.execute(lake, name, request.airflow_run_id)
    except registry.Rejected as error:
        return JSONResponse(error.body, 422)
    except registry.NotReady as error:
        return JSONResponse({"message": str(error), "changed": False}, 409)
    except registry.Busy as error:
        return JSONResponse({"message": str(error), "changed": False}, 503)
    except Exception as error:
        # Chi tiết nằm trong log và lineage. Không trả nội dung lỗi ra ngoài vì có thể chứa thông tin kết nối.
        log.exception("bước %s lỗi", name)
        return JSONResponse({"message": f"bước {name} lỗi: {type(error).__name__}", "changed": False}, 500)


def published():
    latest = lake.get("manifests/latest.json")
    if latest is None:
        raise HTTPException(503, "Gold chưa được công bố lần nào", {"Retry-After": "30"})
    return latest


@lru_cache(maxsize=8)
def gold_rows(name, version):
    """Một phiên bản Delta không bao giờ đổi nội dung nên giữ lại trong bộ nhớ được."""
    return tuple(lake.read(name, version).to_pylist())


@app.get("/publication", dependencies=protected)
def publication():
    return published()


@app.get("/facts/{account_id}", dependencies=protected)
def facts(account_id: str):
    latest = published()
    for row in gold_rows("gold/account_facts", latest["gold_version"]):
        if row["account_id"] == account_id:
            return {**row, "gold_version": latest["gold_version"], "published_at": latest["published_at"]}
    raise HTTPException(404, f"không có khách {account_id} trong Gold phiên bản {latest['gold_version']}")


@app.get("/gold/region_summary", dependencies=protected)
def region_summary():
    latest = published()
    version = latest["tables"]["gold/region_summary"]["version"]
    return {"gold_version": latest["gold_version"], "region_summary_version": version, "published_at": latest["published_at"],
            "regions": gold_rows("gold/region_summary", version)}


@app.get("/tables", dependencies=protected)
def tables():
    """Phiên bản mới nhất và số dòng của từng bảng. Phiên bản đã công bố của Gold xem ở /publication."""
    result = []
    for name in TABLES:
        table = lake.table(name)
        entry = {"name": name, "version": None if table is None else table.version(), "rows": 0 if table is None else table.count()}
        if name == "bronze/cdc":
            entry["processed_offsets"] = {topic: lake.offset(name, topic) for topic in TOPICS}
        result.append(entry)
    return {"tables": result}


@app.get("/lineage/events", dependencies=protected)
def lineage_events(limit: int = Query(50, ge=1, le=500)):
    return {"events": lineage.recent(lake, limit)}


@app.get("/metrics", dependencies=[Depends(bearer(config.TOKEN, config.METRICS_TOKEN))])  # METRICS_TOKEN dành cho Prometheus
def prometheus():
    return Response(metrics.render(), media_type="text/plain; version=0.0.4; charset=utf-8")
