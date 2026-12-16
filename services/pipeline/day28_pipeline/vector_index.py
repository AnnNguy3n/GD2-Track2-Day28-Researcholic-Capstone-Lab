"""Embedding qua LiteLLM và collection docs trong Qdrant. Pipeline không tự nhúng model và không gọi thẳng vLLM."""
import hashlib
import math
import os
import re

import httpx

DIMENSION = 384
BATCH = 16
COLLECTION = "docs"
# Đổi số này khi thay model hoặc cách ghép văn bản, để mọi tài liệu được nhúng lại ở lượt kế tiếp.
INDEX_VERSION = 1
# vLLM nhận tối đa 512 token và báo lỗi nếu dài hơn. 900 ký tự tiếng Việt khoảng 300 token nên còn dư nhiều.
MAX_CHARS = 900
PAYLOAD_INDEXES = ("doc_id", "category", "min_role")

LITELLM_URL = os.environ.get("LITELLM_URL", "http://litellm:4000")
QDRANT_URL = os.environ.get("QDRANT_URL", "http://qdrant:6333")


def litellm():
    return httpx.Client(base_url=LITELLM_URL, headers={"Authorization": f"Bearer {os.environ.get('LITELLM_API_KEY', '')}"}, timeout=60)


def qdrant():
    return httpx.Client(base_url=QDRANT_URL, headers={"api-key": os.environ.get("QDRANT_API_KEY", "")}, timeout=30)


def embed(texts):
    """Trả một vector cho mỗi văn bản, đúng thứ tự. Sai số lượng, thứ tự hay số chiều thì báo lỗi, không ghi gì."""
    vectors = []
    with litellm() as client:
        for start in range(0, len(texts), BATCH):
            batch = texts[start:start + BATCH]
            response = client.post("/v1/embeddings", json={"model": "embed", "input": batch})
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            if [item["index"] for item in data] != list(range(len(batch))):
                raise ValueError(f"cần {len(batch)} vector, LiteLLM trả index {[item['index'] for item in data]}")
            for item in data:
                if len(item["embedding"]) != DIMENSION or not all(map(math.isfinite, item["embedding"])):
                    raise ValueError(f"vector phải có {DIMENSION} số hữu hạn, nhận {len(item['embedding'])}")
                vectors.append(item["embedding"])
    return vectors


def passages(title, content):
    """Tiêu đề là một đoạn riêng, sau đó tới nội dung. Nội dung dài được cắt ở cuối câu thành nhiều đoạn.

    Tách tiêu đề vì model này tìm câu hỏi ngắn kém hơn khi tiêu đề bị gộp vào một đoạn văn dài."""
    pieces, current = [], ""
    for sentence in re.split(r"(?<=[.!?…])\s+|\n+", content.strip()):
        while len(sentence) > MAX_CHARS:  # câu quá dài, hiếm gặp, cắt theo khoảng trắng gần nhất
            cut = sentence.rfind(" ", 1, MAX_CHARS)
            cut = MAX_CHARS if cut <= 0 else cut
            pieces, current, sentence = [*pieces, *filter(None, [current]), sentence[:cut]], "", sentence[cut:].strip()
        if current and len(current) + len(sentence) + 1 > MAX_CHARS:
            pieces, current = [*pieces, current], ""
        current = f"{current} {sentence}".strip()
    return [title, *pieces, *filter(None, [current])]


def document_vectors(documents):
    """Một vector cho mỗi tài liệu. Lấy trung bình các vector đã chuẩn hóa của mọi đoạn, nên không đoạn nào bị bỏ."""
    texts = [passages(d["title"], d["content"]) for d in documents]
    flat = iter(embed([piece for pieces in texts for piece in pieces]))
    result = []
    for pieces in texts:
        units = []
        for _ in pieces:
            vector = next(flat)
            length = math.sqrt(sum(x * x for x in vector)) or 1.0
            units.append([x / length for x in vector])
        result.append([sum(values) / len(units) for values in zip(*units)])
    return result


def point_id(doc_id):
    """Số nguyên dương 63 bit suy ra từ mã tài liệu, nên nhúng lại là ghi đè đúng điểm cũ."""
    return int.from_bytes(hashlib.sha256(doc_id.encode()).digest()[:8], "big") >> 1


def call(client, method, path, body=None):
    response = client.request(method, path, json=body)
    response.raise_for_status()
    return response.json()["result"]


def ensure_collection(client):
    if not call(client, "GET", f"/collections/{COLLECTION}/exists")["exists"]:
        call(client, "PUT", f"/collections/{COLLECTION}", {"vectors": {"size": DIMENSION, "distance": "Cosine"}})
    info = call(client, "GET", f"/collections/{COLLECTION}")
    vectors = info["config"]["params"]["vectors"]
    if (vectors.get("size"), vectors.get("distance")) != (DIMENSION, "Cosine"):
        raise ValueError(f"collection {COLLECTION} đang có cấu hình {vectors}, cần {DIMENSION} chiều Cosine")
    for name in PAYLOAD_INDEXES:
        if name not in info.get("payload_schema", {}):
            call(client, "PUT", f"/collections/{COLLECTION}/index?wait=true", {"field_name": name, "field_schema": "keyword"})


def stored(client):
    """{point id: (revision, index_version)} của mọi điểm đang có."""
    found, offset = {}, None
    while True:
        page = call(client, "POST", f"/collections/{COLLECTION}/points/scroll",
                    {"limit": 1000, "offset": offset, "with_payload": ["revision", "index_version"], "with_vector": False})
        found |= {p["id"]: (p["payload"].get("revision"), p["payload"].get("index_version")) for p in page["points"]}
        offset = page.get("next_page_offset")
        if offset is None:
            return found


def count():
    """Số điểm trong collection, 0 nếu chưa có collection."""
    with qdrant() as client:
        if not call(client, "GET", f"/collections/{COLLECTION}/exists")["exists"]:
            return 0
        return call(client, "POST", f"/collections/{COLLECTION}/points/count", {"exact": True})["count"]


def sync(documents):
    """Đưa collection về đúng danh sách tài liệu: chỉ nhúng tài liệu mới hoặc đã đổi, xóa điểm thừa.
    Dừng giữa chừng thì lần sau so lại với Qdrant và làm nốt. Trả (số điểm ghi, số điểm xóa)."""
    wanted = {point_id(d["doc_id"]): d for d in documents}
    if len(wanted) != len(documents):
        raise ValueError("hai mã tài liệu cho cùng một point id")
    with qdrant() as client:
        ensure_collection(client)
        existing = stored(client)
        stale = [key for key, d in wanted.items() if existing.get(key) != (d["revision"], INDEX_VERSION)]
        for start in range(0, len(stale), BATCH):
            batch = stale[start:start + BATCH]
            vectors = document_vectors([wanted[key] for key in batch])
            call(client, "PUT", f"/collections/{COLLECTION}/points?wait=true", {"points": [
                {"id": key, "vector": vector, "payload": {**wanted[key], "index_version": INDEX_VERSION}} for key, vector in zip(batch, vectors)]})
        extra = [key for key in existing if key not in wanted]
        if extra:
            call(client, "POST", f"/collections/{COLLECTION}/points/delete?wait=true", {"points": extra})
        total = call(client, "POST", f"/collections/{COLLECTION}/points/count", {"exact": True})["count"]
        if total != len(wanted):
            raise RuntimeError(f"Qdrant có {total} điểm, cần {len(wanted)}")
    return len(stale), len(extra)
