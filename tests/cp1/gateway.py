"""Phần Lâm: LiteLLM, alias embed và llm, virtual key, ngân sách, spend, metrics."""
import hashlib
import json
import math
import os
import re

from harness import SECRETS, http, unique, wait_for
from postgres import role_sql

LITELLM = "http://127.0.0.1:28108"
SPEND_WAIT = 120  # LiteLLM ghi spend theo lô, thường khoảng một phút
# alias: (biến trong .env, model được gọi, ngân sách USD)
KEYS = {
    "agent-api": ("LITELLM_KEY_AGENT_API", ["llm"], 1.0),
    "research-agent": ("LITELLM_KEY_RESEARCH_AGENT", ["llm"], 0.5),
    "pipeline": ("LITELLM_KEY_PIPELINE", ["embed"], 0.1),
    "mcp-knowledge": ("LITELLM_KEY_MCP_KNOWLEDGE", ["embed"], 0.1),
}


def call(method, path, key=None, body=None, timeout=30):
    status, headers, text = http(method, LITELLM + path, body, {"Authorization": f"Bearer {key}"} if key else {}, timeout)
    try:
        return status, json.loads(text), headers
    except ValueError:
        return status, text, headers


def key_of(alias):
    return SECRETS[KEYS[alias][0]]


def verify(t):
    t.check("/health/liveliness", call("GET", "/health/liveliness")[0] == 200)
    status, body, _ = call("GET", "/health/readiness")
    t.check("LiteLLM nối được database", status == 200 and body.get("db") == "connected", body.get("db") if status == 200 else status)
    for label, key in (("không có key", None), ("key sai", "sk-" + "0" * 48)):
        for method, path, body in (("GET", "/v1/models", None), ("POST", "/v1/embeddings", {"model": "embed", "input": "x"})):
            status = call(method, path, key, body)[0]
            t.check(f"{label} gọi {path} trả 401", status == 401, f"HTTP {status}")

    master = SECRETS["LITELLM_MASTER_KEY"]
    t.check("master key khác mọi virtual key", len({master, *map(key_of, KEYS)}) == len(KEYS) + 1)
    for alias, (_, models, budget) in KEYS.items():
        status, body, _ = call("GET", f"/key/info?key={key_of(alias)}", master)
        info = body["info"] if status == 200 else {}
        t.check(f"virtual key {alias}", info.get("key_alias") == alias and info.get("models") == models
                and info.get("max_budget") == budget,
                f"model {info.get('models')}, ngân sách {info.get('max_budget')} USD, đã dùng {info.get('spend', 0):.6f} USD")
    count = role_sql("litellm", "litellm", "SELECT key_alias, count(*) FROM \"LiteLLM_VerificationToken\" "
                                           "WHERE key_alias IS NOT NULL GROUP BY 1 ORDER BY 1").stdout.split()
    t.check("mỗi alias đúng một key", set(count) == {f"{alias}|1" for alias in KEYS}, " ".join(count))


def spend_row(end_user):
    """Đọc sổ chi tiêu bằng chính role litellm. end_user là mã riêng của từng lần test."""
    sql = ("SELECT json_build_object('alias', model_group, 'model', model, 'spend', spend, 'tokens', total_tokens, 'key', api_key) "
           f"FROM \"LiteLLM_SpendLogs\" WHERE end_user = '{end_user}'")
    rows = role_sql("litellm", "litellm", sql).stdout.splitlines()
    return [json.loads(row) for row in rows]


def cosine(a, b):
    return sum(x * y for x, y in zip(a, b)) / (math.hypot(*a) * math.hypot(*b))


def test_embeddings(t):
    texts = ["Ai được phê duyệt hạn mức tín dụng?",
             "Trưởng phòng tín dụng có thẩm quyền duyệt nâng hạn mức cho khách hàng.",
             "Hôm nay trời mưa to, đường phố ngập nước."]
    user, key = unique("cp1-embed"), key_of("pipeline")
    status, body, _ = call("POST", "/v1/embeddings", key, {"model": "embed", "input": texts, "user": user}, 60)
    if not t.check("POST /v1/embeddings, 3 câu tiếng Việt", status == 200, f"HTTP {status}" if status == 200 else f"HTTP {status} {body}"):
        return
    vectors = [row["embedding"] for row in sorted(body["data"], key=lambda row: row["index"])]
    t.check("đúng số vector", len(vectors) == len(texts), len(vectors))
    t.check("mỗi vector 384 chiều", {len(v) for v in vectors} == {384}, [len(v) for v in vectors])
    t.check("mọi giá trị hữu hạn và khác 0", all(math.isfinite(x) for v in vectors for x in v) and all(any(v) for v in vectors))
    related, unrelated = cosine(vectors[0], vectors[1]), cosine(vectors[0], vectors[2])
    # Trọng số giả cho độ tương đồng ngẫu nhiên, nên khoảng cách này chứng minh model thật hiểu tiếng Việt.
    t.check("câu cùng nghĩa gần hơn câu khác nghĩa", related > unrelated + 0.2, f"{related:.3f} so với {unrelated:.3f}")
    again = call("POST", "/v1/embeddings", key_of("mcp-knowledge"), {"model": "embed", "input": texts[0]}, 60)
    t.check("key mcp-knowledge cho cùng vector với pipeline",
            again[0] == 200 and cosine(again[1]["data"][0]["embedding"], vectors[0]) > 0.999, f"HTTP {again[0]}")

    rows, waited = wait_for(lambda: spend_row(user), SPEND_WAIT)
    t.check("embed có bản ghi spend, chi phí 0", len(rows) == 1 and rows[0]["alias"] == "embed" and rows[0]["spend"] == 0
            and rows[0]["tokens"] > 0, f"{rows[0]['tokens'] if rows else 0} token, chờ {waited:.0f} giây")
    t.check("spend gắn đúng virtual key", rows and rows[0]["key"] == hashlib.sha256(key.encode()).hexdigest())


def test_budget(t):
    status = call("POST", "/v1/chat/completions", key_of("pipeline"),
                  {"model": "llm", "messages": [{"role": "user", "content": "x"}], "max_tokens": 1})[0]
    t.check("key chỉ dùng embed không gọi được llm", status in (401, 403), f"HTTP {status}")
    status = call("POST", "/key/generate", key_of("agent-api"), {"key_alias": unique("cp1-denied")})[0]
    t.check("virtual key không tạo được key khác", status in (401, 403), f"HTTP {status}")

    # Key tạm khai báo sẵn mức đã tiêu cao hơn ngân sách. LiteLLM chặn trước khi gọi nhà cung cấp nên không tốn tiền.
    # Phải thử bằng llm vì LiteLLM không xét ngân sách với model chi phí 0 như embed.
    master = SECRETS["LITELLM_MASTER_KEY"]
    status, body, _ = call("POST", "/key/generate", master, {
        "key_alias": unique("cp1-budget"), "models": ["llm"], "max_budget": 0.01, "spend": 0.02, "duration": "10m"})
    if not t.check("tạo key tạm để thử ngân sách", status == 200, f"HTTP {status}"):
        return
    try:
        status, denied, _ = call("POST", "/v1/chat/completions", body["key"],
                                 {"model": "llm", "messages": [{"role": "user", "content": "x"}], "max_tokens": 16})
        t.check("vượt ngân sách thì bị chặn", 400 <= status < 500 and isinstance(denied, dict)
                and denied["error"]["type"] == "budget_exceeded", f"HTTP {status}, {denied['error']['type']}")
    finally:
        t.check("xóa key tạm", call("POST", "/key/delete", master, {"keys": [body["key"]]})[0] == 200)


def test_chat(t):
    if os.environ.get("SKIP_CHAT") == "1":
        t.skip("chat thật qua alias llm", "SKIP_CHAT=1")
        return
    user, key = unique("cp1-chat"), key_of("agent-api")
    status, body, _ = call("POST", "/v1/chat/completions", key, {
        "model": "llm", "user": user, "max_tokens": 1000,
        "messages": [{"role": "user", "content": "Trả lời một câu ngắn bằng tiếng Việt: hạn mức tín dụng là gì?"}]}, 90)
    if not t.check("chat qua alias llm bằng virtual key agent-api", status == 200, f"HTTP {status}" if status == 200 else f"HTTP {status} {body}"):
        return
    answer = (body["choices"][0]["message"]["content"] or "").strip()
    t.check("câu trả lời có nội dung", len(answer) > 20, answer[:200])
    rows, waited = wait_for(lambda: spend_row(user), SPEND_WAIT)
    t.check("chat có bản ghi spend lớn hơn 0", len(rows) == 1 and rows[0]["spend"] > 0,
            f"model {rows[0]['model']}, {rows[0]['spend']:.7f} USD, {rows[0]['tokens']} token, chờ {waited:.0f} giây" if rows else "không có bản ghi")
    used = lambda: call("GET", f"/key/info?key={key}", SECRETS["LITELLM_MASTER_KEY"])[1]["info"]["spend"]  # noqa: E731
    total, waited = wait_for(used, SPEND_WAIT)
    t.check("chi tiêu cộng vào ngân sách của agent-api", 0 < total < KEYS["agent-api"][2], f"{total:.7f} / {KEYS['agent-api'][2]} USD")


def test_metrics(t):
    status, text, _ = call("GET", "/metrics/")
    names = set(re.findall(r"^(litellm_\w+)[{ ]", text, re.M)) if status == 200 else set()
    t.check("/metrics/ có chuỗi litellm_*", len(names) > 0, f"{len(names)} tên, ví dụ {', '.join(sorted(names)[:3])}")
    t.check("/metrics/ có số liệu của alias embed", re.search(r'^litellm_\w+\{[^}]*"embed"', text, re.M) is not None)
    leaked = [name for name, value in SECRETS.items() if len(value) >= 24 and value in text]
    t.check("/metrics/ không lộ bí mật", not leaked, leaked)
