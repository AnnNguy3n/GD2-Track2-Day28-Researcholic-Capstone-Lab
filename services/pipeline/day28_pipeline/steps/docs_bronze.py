"""Thư mục tài liệu -> bronze/documents. Mỗi lần thêm, sửa hoặc xóa một tệp là một dòng nối thêm."""
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa

from .. import vector_index
from ..lake import query
from ..registry import step

TABLE = "bronze/documents"
FIELDS = ("id", "title", "category", "min_role", "content")
SCHEMA = pa.schema([("seq", pa.int64()), ("source_file", pa.string()), ("op", pa.string()), ("revision", pa.string()),
                    ("doc_id", pa.string()), ("title", pa.string()), ("category", pa.string()), ("min_role", pa.string()),
                    ("content", pa.string()), ("schema_error", pa.string()), ("ingested_at", pa.timestamp("us", tz="UTC"))])
# Bản mới nhất của từng tệp. Theo tên tệp chứ không theo doc_id, để hai tệp trùng mã vẫn lộ ra ở bước contract.
LATEST = "SELECT * FROM events QUALIFY row_number() OVER (PARTITION BY source_file ORDER BY seq DESC) = 1"


def documents_dir():
    return Path(os.environ.get("DOCUMENTS_DIR", "/documents"))


def parse(raw):
    """Trả các cột của một tệp. Tệp hỏng không bị bỏ qua: lỗi ghi vào schema_error để contract chặn và báo cáo."""
    document, errors = None, []
    try:
        document = json.loads(raw.decode("utf-8"))
    except ValueError as error:
        errors.append(f"không phải JSON UTF-8: {type(error).__name__}")
    if not errors and not isinstance(document, dict):
        errors.append("tệp phải chứa một object JSON")
    fields = document if isinstance(document, dict) else {}
    if not errors:
        errors += [f"thiếu trường {name}" for name in FIELDS if name not in fields]
        errors += [f"trường lạ {name}" for name in fields if name not in FIELDS]
        errors += [f"{name} phải là chuỗi" for name in FIELDS if name in fields and not isinstance(fields[name], str)]
    # Băm nội dung đã chuẩn hóa, nên chỉ đổi thụt dòng hay thứ tự khóa thì không thành bản mới.
    canonical = raw if document is None else json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    text = {name: fields.get(name) if isinstance(fields.get(name), str) else None for name in FIELDS}
    return {"revision": hashlib.sha256(canonical).hexdigest(), "doc_id": text.pop("id"), **text, "schema_error": "; ".join(errors) or None}


def current(lake):
    """({tệp: revision hiện hành}, seq lớn nhất). Tệp đã xóa không có trong dict."""
    if lake.version(TABLE) is None:
        return {}, 0
    events = lake.read(TABLE, columns=["seq", "source_file", "op", "revision"])
    rows = query(LATEST, events=events).to_pylist()
    return {row["source_file"]: row["revision"] for row in rows if row["op"] != "d"}, max(row["seq"] for row in rows)


@step("docs_bronze", group="documents")
def docs_bronze(run):
    folder = documents_dir()
    if not folder.is_dir():  # mất mount thì báo lỗi, không hiểu nhầm là mọi tài liệu đã bị xóa
        raise FileNotFoundError(f"không có thư mục {folder}")
    files = {path.name: parse(path.read_bytes()) for path in sorted(folder.glob("*.json"))}
    run.inputs.append(("data/documents", None))
    known, seq = current(run.lake)
    # So với bản HIỆN HÀNH chứ không tìm trong lịch sử, nên đưa nội dung cũ trở lại vẫn được ghi thành bản mới nhất.
    events = [{"source_file": name, "op": "u", **files[name]} for name in files if known.get(name) != files[name]["revision"]]
    events += [{"source_file": name, "op": "d"} for name in sorted(set(known) - set(files))]
    now = datetime.now(timezone.utc)
    rows = [{"seq": seq + i, "ingested_at": now, **event} for i, event in enumerate(events, 1)]
    if rows:
        run.lake.append(TABLE, pa.Table.from_pylist(rows, SCHEMA))
        seq += len(rows)
    run.wrote(TABLE, run.lake.version(TABLE), len(rows))
    index = run.lake.get("manifests/documents_index.json")
    pending = seq > 0 and (index is None or index["source_offsets"] != {"documents": seq} or index["index_version"] != vector_index.INDEX_VERSION)
    if not pending and index:
        pending = vector_index.count() != index["points"]  # collection bị xóa hoặc thiếu điểm thì dựng lại
    return {"changed": bool(rows), "pending": pending, "rows": len(rows), "deleted": sum(row["op"] == "d" for row in rows), "files": len(files)}
