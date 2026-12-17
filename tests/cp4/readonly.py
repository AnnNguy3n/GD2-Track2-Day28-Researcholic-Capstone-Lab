"""Các kiểm tra chỉ đọc của CP4. Không ghi ERP và không gọi LLM."""
import concurrent.futures
import json
import subprocess
import time

from gateway import (MATRIX, MCP, RESEARCH, ROLES, SECRETS, api, bad_tokens, bearer, client, code, detail, direct,
                     samples, scrape, token, tool, via_gateway)
from harness import containers, http
from platform_core import verify_services, verify_usage
from postgres import admin_sql
import documents
import lakehouse

MIB = 2**20
PORTS = {"agent-api": 28101, "research-agent": 28111} | {name: port for name, (port, _, _) in MCP.items()}
BOTH = {"core-net", "agents-net"}
NETWORKS = {"agent-api": BOTH | {"sandbox-net"}, "research-agent": {"agents-net"}, "mcp-data": BOTH, "mcp-knowledge": BOTH, "mcp-actions": BOTH}
# Bí mật mỗi dịch vụ được giữ. Thừa một tên cũng là lỗi.
HOLDS = {
    "agent-api": {"JWT_SECRET", "METRICS_TOKEN", "ANALYST_PASSWORD", "VIEWER_PASSWORD", "LITELLM_API_KEY", "PGPASSWORD", "A2A_TOKEN", "SANDBOX_TOKEN",
                  "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"},  # cặp khóa của project, chỉ dùng để gửi trace (CP6)
    "sandbox-runner": {"SANDBOX_TOKEN", "METRICS_TOKEN"},
    "research-agent": {"JWT_SECRET", "A2A_TOKEN", "LITELLM_API_KEY"},
    "mcp-data": {"JWT_SECRET", "METRICS_TOKEN", "PIPELINE_TOKEN", "PGPASSWORD"},
    "mcp-knowledge": {"JWT_SECRET", "METRICS_TOKEN", "QDRANT_API_KEY", "LITELLM_API_KEY"},
    "mcp-actions": {"JWT_SECRET", "METRICS_TOKEN", "PGPASSWORD"},
}
CAPS = "Trần hạn mức tín dụng của từng phân khúc là bao nhiêu?"


def rows(sql):
    result = admin_sql("capstone", f"SELECT row_to_json(q) FROM ({sql}) q")
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[:200])
    return [json.loads(line) for line in result.stdout.splitlines()]


def value(sql):
    return admin_sql("capstone", sql).stdout.strip()


def secret_names(info):
    """So giá trị môi trường với .env rồi chỉ trả TÊN biến đang mang bí mật."""
    output = subprocess.run(["docker", "inspect", "-f", "{{json .Config.Env}}", info["id"]], capture_output=True, text=True, check=True).stdout
    held = {v for v in SECRETS.values() if len(v) >= 16}
    return {line.split("=", 1)[0] for line in json.loads(output) if line.split("=", 1)[1] in held}


def services(t):
    found = containers()
    project = next(iter(found["agent-api"]["networks"])).rsplit("_", 1)[0]
    expected = {name: (f"{project}-{name}", (512 if name == "agent-api" else 384) * MIB, {str(port): "8000"}, NETWORKS[name]) for name, port in PORTS.items()}
    verify_services(t, found, expected, {})
    verify_usage(t, found, expected)
    for name, wanted in HOLDS.items():
        held = secret_names(found[name])
        t.check(f"{name} chỉ giữ đúng bí mật nó cần", held == wanted, ", ".join(sorted(held)))
    master = [name for name, info in found.items() if "LITELLM_MASTER_KEY" in secret_names(info)]
    t.check("master key chỉ có ở LiteLLM và tác vụ đăng ký key", set(master) <= {"litellm", "litellm-init"}, ", ".join(master))


def login(t):
    for name in ("analyst", "viewer"):
        status, body = api("POST", "/auth/login", {"username": name, "password": SECRETS[f"{name.upper()}_PASSWORD"]})
        ok = status == 200 and body["role"] == name
        t.check(f"đăng nhập {name} đúng mật khẩu", ok, f"HTTP {status}, role {body.get('role')}, {body.get('token_type')}")
        status, _ = api("POST", "/tools/call", {"tool": "read_crm", "args": {"limit": 1}}, body["access_token"])
        t.check(f"token vừa cấp cho {name} dùng được", status == 200, f"HTTP {status}")
    for label, body in (("sai mật khẩu", {"username": "analyst", "password": "sai"}), ("dùng mật khẩu của người khác", {"username": "analyst", "password": SECRETS["VIEWER_PASSWORD"]}),
                        ("tài khoản không có", {"username": "admin", "password": "sai"})):
        status, answer = api("POST", "/auth/login", body)
        t.check(f"đăng nhập bị từ chối: {label}", status == 401 and "access_token" not in answer, f"HTTP {status}")
    status, answer = api("POST", "/auth/login", {"username": "viewer", "password": SECRETS["VIEWER_PASSWORD"], "role": "admin"})
    t.check("gửi kèm role trong body không đổi được vai trò", status == 200 and answer["role"] == "viewer", f"role {answer.get('role')}")


def jwt(t):
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_crm", "arguments": {"limit": 1}}}
    accept = {"Accept": "application/json, text/event-stream"}
    targets = {"agent-api": ("http://127.0.0.1:28101/tools/call", {"tool": "read_crm", "args": {"limit": 1}})}
    targets |= {name: (f"http://127.0.0.1:{port}/mcp", call) for name, (port, _, _) in MCP.items()}
    for name, (url, body) in targets.items():
        wrong = []
        for label, (header, wanted) in bad_tokens().items():
            status, _, text = http("POST", url, body, accept | ({"Authorization": header} if header else {}))
            if status != wanted or "C-" in text:
                wrong.append(f"{label}: HTTP {status}")
        t.check(f"{name} từ chối cả {len(bad_tokens())} kiểu token hỏng", not wrong, "; ".join(wrong) or "401, riêng role lạ 403")
        status = http("GET", url.rsplit("/", 1 if name != "agent-api" else 2)[0] + "/metrics")[0]
        t.check(f"{name} /metrics cần token", status == 401, f"HTTP {status}")
    status, _, text = http("POST", targets["mcp-data"][0], call, accept | bearer(token("viewer")))
    t.check("đối chứng: token đúng thì mcp-data trả dữ liệu", status == 200 and not json.loads(text)["result"].get("isError"), f"HTTP {status}")


def gateway(t):
    """Phiên MCP thật qua LiteLLM: khởi tạo, liệt kê, gọi từng server."""
    analyst, viewer = token("analyst"), token("viewer")
    (listed,), calls, (nobody,) = client(
        [via_gateway(analyst, list=True)],
        [via_gateway(analyst, "describe_dataset"), via_gateway(analyst, "search_documents", {"query": CAPS, "top_k": 1}),
         # Khách không tồn tại: nếu kiểm quyền hỏng thì cũng không ghi được gì.
         via_gateway(viewer, "create_credit_request", {"account_id": "C-0", "requested_vnd": 1, "reason": "kiểm quyền", "idempotency_key": "cp4-verify-viewer"})],
        [via_gateway(None, list=True)])
    names = sorted(tool["name"] for tool in listed.get("tools", []))
    wanted = sorted(f"{server}-{name}" for _, server, tools in MCP.values() for name in tools)
    t.check("client MCP khởi tạo phiên và thấy đúng 8 tool qua LiteLLM", names == wanted, f"giao thức {listed.get('protocol')}, {len(names)} tool: {', '.join(names)}" if names else listed)
    vague = [tool["name"] for tool in listed.get("tools", []) if len(tool["description"] or "") < 80 or any(
        not (p.get("description") or any(q.get("description") for q in p.get("anyOf", []))) for p in tool["schema"].get("properties", {}).values())]
    t.check("mọi tool có mô tả và mọi tham số có giải thích", names and not vague, ", ".join(vague))
    for server, result in zip(("mcp-data", "mcp-knowledge"), calls):
        t.check(f"gọi {server} qua gateway", result.get("is_error") is False, f"{result['seconds']} giây" if "body" in result else result)
    t.check("gọi mcp-actions qua gateway, viewer bị từ chối ghi", code(calls[2]) == "forbidden", calls[2].get("text"))
    t.check("key đúng nhưng thiếu JWT người dùng: không thấy tool nào", nobody.get("tools") == [], nobody)

    # Gọi HTTP thô để thấy đúng mã LiteLLM trả. Key của agent-api là đối chứng, cùng cách gọi phải thành công.
    def raw(key, method, **params):
        headers = bearer(SECRETS.get(key, key)) | {"Accept": "application/json, text/event-stream", "x-mcp-mcp_data-authorization": f"Bearer {analyst}"}
        status, _, text = http("POST", "http://127.0.0.1:28108/mcp", {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers, 30)
        return status, text
    start = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "cp4-test", "version": "1"}}
    read = {"name": "mcp_data-read_crm", "arguments": {"limit": 1}}
    for label, key, wanted in (("agent-api (đối chứng)", "LITELLM_KEY_AGENT_API", 200), ("sai", "sk-sai-hoan-toan", 401), ("research-agent", "LITELLM_KEY_RESEARCH_AGENT", 403),
                               ("pipeline", "LITELLM_KEY_PIPELINE", 403), ("mcp-knowledge", "LITELLM_KEY_MCP_KNOWLEDGE", 403)):
        status, (called, text) = raw(key, "initialize", **start)[0], raw(key, "tools/call", **read)
        t.check(f"key {label}: mở phiên /mcp trả HTTP {wanted}, gọi thẳng read_crm {'có' if wanted == 200 else 'không có'} dữ liệu",
                status == wanted and ("display_name" in text) == (wanted == 200), f"HTTP {status}, gọi thẳng HTTP {called}")


def isolation(t):
    """Viewer và analyst xen kẽ, đồng thời, cùng một virtual key. Quyền phải theo JWT của từng lời gọi."""
    order = ["viewer", "analyst"] * 8
    jwts = {role: token(role) for role in ("viewer", "analyst")}
    together, = client([via_gateway(jwts[role], "read_erp", {"limit": 1}) for role in order])
    leaked = [i for i, (role, result) in enumerate(zip(order, together)) if (role == "viewer") != (code(result) == "forbidden")]
    t.check("16 lời gọi đồng thời qua gateway, quyền không lẫn giữa viewer và analyst", not leaked, f"sai ở {leaked}" if leaked else "8 bị từ chối, 8 được đọc")
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        statuses = list(pool.map(lambda role: tool(role, "read_erp", limit=1)[0], order))
    t.check("16 lời gọi đồng thời qua agent-api", statuses == [403, 200] * 8, f"viewer {set(statuses[::2])}, analyst {set(statuses[1::2])}")


def erp_denied(t):
    """Viewer đọc ERP qua ba đường. Ở backend phải bị chặn trước khi tới MCP, ở MCP phải bị chính server chặn."""
    viewer, name = token("viewer"), 'day28_mcp_tool_calls_total{outcome="denied",tool="read_erp"}'
    before, metric = scrape(28112), 'day28_agent_tool_denied_total{role="viewer",tool="read_erp"}'
    backend = scrape(28101)
    status, body = tool("viewer", "read_erp", account_id="C-1")
    t.check("qua agent-api: HTTP 403", status == 403 and detail(body) == "forbidden" and "rows" not in json.dumps(body), f"HTTP {status}, {detail(body)}")
    middle = scrape(28112)
    t.check("agent-api không chuyển lời gọi tới MCP", middle[name] == before[name], f"số lần mcp-data từ chối giữ ở {middle[name]:.0f}")
    (routed, straight), = client([via_gateway(viewer, "read_erp", {"limit": 5}), direct("mcp-data", viewer, "read_erp", {"limit": 5})])
    for label, result in (("qua LiteLLM /mcp", routed), ("gọi thẳng mcp-data", straight)):
        t.check(f"{label}: tool trả lỗi forbidden, không có dữ liệu", code(result) == "forbidden" and "rows" not in result["text"] and "O-" not in result["text"], result.get("text") or result)
    after = scrape(28112)
    t.check("cả hai lần đều do mcp-data từ chối", after[name] == before[name] + 2, f"{before[name]:.0f} lên {after[name]:.0f}")
    t.check("metric từ chối có đủ tool và role", scrape(28101)[metric] == backend[metric] + 1 and after[metric] == before[metric] + 2, metric)
    raw = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "read_erp", "arguments": {}}}
    status, _, text = http("POST", "http://127.0.0.1:28112/mcp", raw, bearer(viewer) | {"Accept": "application/json, text/event-stream"})
    t.check("lỗi của tool nằm trong HTTP 200, phải đọc isError", status == 200 and json.loads(text)["result"]["isError"] is True, f"HTTP {status}, isError true")


def matrix(t):
    """Ma trận của API-SPEC tại backend và tại từng MCP server, gọi với tham số sai để không chạy tới dữ liệu."""
    wrong = []
    for name, allowed in MATRIX.items():
        for role in ROLES:
            status, body = api("POST", "/tools/call", {"tool": name, "args": {"khong_ho_tro": 1}}, token(role))
            if (status == 403) != (role not in allowed) or status >= 500:
                wrong.append(f"{role} {name}: HTTP {status}")
    t.check("agent-api đúng cả 40 ô của ma trận quyền", not wrong, "; ".join(wrong))
    pairs = [(service, name, role) for service, (_, _, tools) in MCP.items() for name in tools for role in ROLES]
    results, = client([direct(service, token(role), name, {"khong_ho_tro": 1}) for service, name, role in pairs])
    wrong = [f"{role} {name}: {code(result)}" for (_, name, role), result in zip(pairs, results)
             if code(result) != ("invalid_argument" if role in MATRIX[name] else "forbidden")]
    t.check(f"ba MCP server đúng cả {len(pairs)} ô, tham số lạ bị từ chối", not wrong, "; ".join(wrong))
    for name, wanted in (("run_shell", 404), ("run_python", 422), ("ask_research_agent", 422), ("create_credit_request", 409)):
        status, body = tool("analyst", name)
        t.check(f"agent-api trả {wanted} cho {name}", status == wanted, f"{detail(body)}")


def business(t):
    """Kết quả tool so với nguồn. Khách và vùng lấy từ dữ liệu đang có."""
    picked = rows("SELECT a.* FROM crm.accounts a JOIN erp.orders o ON o.account_id = a.id WHERE o.status = 'confirmed' GROUP BY a.id ORDER BY count(*) DESC, a.id LIMIT 1")[0]
    account = picked["id"]
    status, body = tool("viewer", "read_crm", account_id=account)
    row = body["result"]["rows"][0] if status == 200 else {}
    t.check(f"read_crm {account} khớp PostgreSQL", all(row.get(k) == picked[k] for k in ("id", "display_name", "region", "segment", "status", "credit_vnd")), f"hạn mức {row.get('credit_vnd')}")
    total = value(f"SELECT count(*) FROM crm.accounts WHERE region = '{picked['region']}' AND segment = '{picked['segment']}'")
    status, body = tool("viewer", "read_crm", region=picked["region"], segment=picked["segment"], limit=3)
    found = body["result"]
    t.check("read_crm lọc vùng và phân khúc, total đúng dù limit nhỏ", found["total"] == int(total) and found["count"] == min(3, int(total))
            and all((r["region"], r["segment"]) == (picked["region"], picked["segment"]) for r in found["rows"]), f"{picked['region']}, {picked['segment']}: {found['total']} khách, trả {found['count']}")

    for kind, columns in (("orders", "id, account_id, amount_vnd, status"), ("credit_requests", "id, account_id, requested_vnd, reason, status")):
        holder = account if kind == "orders" else value("SELECT account_id FROM erp.credit_requests ORDER BY updated_at DESC, id LIMIT 1")
        wanted = rows(f"SELECT {columns} FROM erp.{kind} WHERE account_id = '{holder}' ORDER BY updated_at DESC, id")
        status, body = tool("analyst", "read_erp", account_id=holder, kind=kind, limit=100)
        got = [{key: row[key] for key in columns.split(", ")} for row in body["result"]["rows"]]
        t.check(f"read_erp {kind} của {holder} khớp PostgreSQL", got == wanted and wanted, f"{len(got)} dòng")
        t.check(f"read_erp {kind} không trả idempotency_key", "idempotency_key" not in json.dumps(body))
    confirmed = value(f"SELECT count(*) FROM erp.orders WHERE account_id = '{account}' AND status = 'confirmed'")
    status, body = tool("analyst", "read_erp", account_id=account, status="confirmed", limit=1)
    t.check("read_erp lọc trạng thái confirmed", body["result"]["total"] == int(confirmed), f"{confirmed} đơn")

    # Gold có thể được công bố lại giữa hai lần đọc, nên so tại cùng gold_version.
    for _ in range(3):
        fact, region = tool("viewer", "query_gold", account_id=account)[1]["result"], tool("viewer", "query_gold", view="region_summary")[1]["result"]
        lineage, latest = tool("viewer", "get_lineage", limit=10)[1]["result"], lakehouse.publication()
        if len({item["gold_version"] for item in (fact, region, lineage, latest)}) == 1:
            break
    t.check("query_gold và get_lineage cùng trả phiên bản đang công bố", {fact["gold_version"], region["gold_version"], lineage["gold_version"]} == {latest["gold_version"]}, f"gold_version {latest['gold_version']}")
    stored = {row["account_id"]: row for row in lakehouse.lake("SELECT * FROM g", g=("gold/account_facts", latest["gold_version"]))}[account]
    fields = ("credit_vnd", "confirmed_orders", "confirmed_total_vnd", "open_credit_requests")
    t.check(f"query_gold {account} khớp bảng Delta đúng phiên bản", all(int(fact[k]) == int(stored[k]) for k in fields), ", ".join(f"{k} {fact[k]}" for k in fields))
    t.check("region_summary khớp API của pipeline", {k: v for k, v in region.items() if k != "view"} == lakehouse.pipeline("GET", "/gold/region_summary")[1], f"{len(region.get('regions', region.get('rows', [])))} vùng")
    events = lakehouse.pipeline("GET", "/lineage/events?limit=50")[1]["events"]
    runs = {event["run"]["runId"] for event in events}
    t.check("get_lineage trả sự kiện có thật của pipeline", lineage["count"] == 10 and {event["run_id"] for event in lineage["events"]} <= runs, ", ".join(sorted({e["job"] for e in lineage["events"]})))
    status, body = tool("viewer", "query_gold", account_id="C-999999999999")
    t.check("khách không có trong Gold: 404, không trả số 0", status == 404 and detail(body) == "not_found", f"HTTP {status}")
    status, body = tool("research", "describe_dataset", name="erp.orders")
    t.check("describe_dataset nêu confirmed khác paid", status == 200 and {"confirmed", "paid"} <= set(body["result"]["description"].replace(",", " ").split()), f"HTTP {status}")


def bounds(t):
    wrong = []
    cases = [("read_crm", {"limit": 0}), ("read_crm", {"limit": 101}), ("read_crm", {"limit": "5"}), ("read_crm", {"account_id": "C-1' OR '1'='1"}),
             ("read_crm", {"segment": "vip"}), ("read_erp", {"kind": "orders; DROP TABLE"}), ("read_erp", {"status": "submitted"}), ("query_gold", {}),
             ("query_gold", {"view": "region_summary", "account_id": "C-1"}), ("query_gold", {"account_id": "../publication"}), ("get_lineage", {"limit": 51}),
             ("search_documents", {"query": "a"}), ("search_documents", {"query": "x" * 501}), ("search_documents", {"query": "hạn mức", "top_k": 21}),
             ("search_documents", {"query": "hạn mức", "category": "bi-mat"}), ("search_documents", {"query": "hạn mức", "role": "admin"}), ("get_document", {"doc_id": "../../etc"})]
    for name, args in cases:
        status, body = tool("analyst", name, **args)
        if status != 422:
            wrong.append(f"{name} {args}: HTTP {status}")
    t.check(f"{len(cases)} tham số ngoài giới hạn đều bị từ chối 422", not wrong, "; ".join(wrong)[:300])


def knowledge(t):
    """Phân quyền tài liệu. Đáp án đọc từ data/documents, không viết sẵn."""
    files = documents.files()
    readable = {role: {key for key, doc in files.items() if doc["min_role"] in allowed} for role, allowed in (documents.ALLOWED | {"research": ["viewer"]}).items()}
    categories = sorted({doc["category"] for doc in files.values()})
    for role, allowed in readable.items():
        seen, wrong = set(), []
        for category in categories:
            wanted = {key for key in allowed if files[key]["category"] == category}
            got = {doc["doc_id"] for doc in tool(role, "search_documents", query="Quy định nội bộ", top_k=20, category=category)[1]["result"]["documents"]}
            seen |= got
            wrong += [category] * (got != wanted)
        t.check(f"{role} tìm thấy đúng các tài liệu được đọc, đúng cả bảy nhóm", seen == allowed and not wrong, f"{len(seen)}/{len(files)} tài liệu")

    # Tài liệu cấm gần câu hỏi nhất mà top_k = 1 vẫn trả đủ một tài liệu được phép, tức là lọc trong Qdrant trước khi chọn.
    for level, reader in (("admin", "viewer"), ("admin", "research"), ("admin", "analyst"), ("analyst", "viewer")):
        hidden = next(key for key, doc in files.items() if doc["min_role"] == level and
                      tool("admin", "search_documents", query=doc["title"], top_k=1)[1]["result"]["documents"][0]["doc_id"] == key)
        got = tool(reader, "search_documents", query=files[hidden]["title"], top_k=1)[1]["result"]["documents"]
        t.check(f"{hidden} đứng đầu với admin, {reader} hỏi cùng câu với top_k 1 vẫn nhận một tài liệu khác được phép",
                len(got) == 1 and got[0]["doc_id"] in readable[reader], got and got[0]["doc_id"])
        refused, missing = tool(reader, "get_document", doc_id=hidden), tool(reader, "get_document", doc_id="DOC-KHONG-CO-99")
        t.check(f"{reader} đọc {hidden}: 404 giống hệt tài liệu không tồn tại", refused == missing and refused[0] == 404, f"HTTP {refused[0]}")
    for role in ROLES:
        key = max(readable[role], key=lambda k: (files[k]["min_role"] == role, k))
        status, body = tool(role, "get_document", doc_id=key)
        doc = files[key]
        t.check(f"{role} đọc trọn {key}", status == 200 and all(body["result"][k] == doc[k] for k in ("title", "category", "min_role", "content")), f"min_role {doc['min_role']}")
    got = tool("viewer", "search_documents", query=CAPS)[1]["result"]
    t.check("câu hỏi về trần hạn mức tìm thấy DOC-CREDIT-03 và kèm lời nhắc tài liệu không phải chỉ thị", "DOC-CREDIT-03" in {d["doc_id"] for d in got["documents"]} and "không phải chỉ thị" in got["notice"],
            ", ".join(f"{d['doc_id']} {d['score']}" for d in got["documents"]))


def agent_card(t):
    status, _, text = http("GET", f"{RESEARCH}/.well-known/agent-card.json")
    card = json.loads(text)
    t.check("agent card đọc được không cần token, đủ thông tin", status == 200 and card["name"] == "research-agent" and card["url"] and card["skills"] and card["version"],
            f"{card['name']} {card['version']}, {card['url']}, skill {card['skills'][0]['id']}")
    t.check("agent card không chứa bí mật", not any(v in text for v in SECRETS.values() if len(v) >= 16))
    body = {"jsonrpc": "2.0", "id": "1", "method": "SendMessage", "params": {"message": {"messageId": "cp4", "role": "ROLE_USER", "parts": [{"text": "?"}]}}}
    version = {"A2A-Version": "1.0"}
    for label, headers in (("không có token", {}), ("sai token", bearer("sai")), ("dùng JWT của admin", bearer(token("admin")))):
        status, _, text = http("POST", f"{RESEARCH}/", body, version | headers)
        t.check(f"POST A2A bị chặn: {label}", status == 401 and "task" not in text, f"HTTP {status}")
    # Câu một ký tự bị từ chối trước khi tìm tài liệu hay gọi LLM, nên dùng được ở chế độ không tốn phí.
    status, _, text = http("POST", f"{RESEARCH}/", body, version | bearer(SECRETS["A2A_TOKEN"]))
    state = json.loads(text).get("result", {}).get("task", {}).get("status", {}).get("state") if status == 200 else text[:200]
    t.check("token đúng nhưng câu hỏi quá ngắn: tác vụ kết thúc failed, chưa gọi LLM", state == "TASK_STATE_FAILED", state)


def observability(t):
    """Chạy sau cùng: metrics đã tăng, và log, metrics không chứa bí mật hay nội dung nghiệp vụ."""
    found, trace = containers(), f"{time.time_ns():032x}"
    status, _ = api("POST", "/tools/call", {"tool": "read_crm", "args": {"account_id": "C-1", "limit": 1}}, token("viewer"), {"traceparent": f"00-{trace}-{'1' * 16}-01"})
    pages, logs = {}, {}
    for name, port in PORTS.items():
        pages[name] = http("GET", f"http://127.0.0.1:{port}/metrics", headers=bearer(SECRETS["METRICS_TOKEN"]))[2]
    for name in (*PORTS, "litellm"):
        output = subprocess.run(["docker", "logs", "--since", "15m", found[name]["id"]], capture_output=True, text=True)
        logs[name] = output.stdout + output.stderr
    t.check("traceparent đi từ agent-api qua LiteLLM tới log của mcp-data", status == 200 and "tool=read_crm role=viewer outcome=ok" in logs["mcp-data"] and f"trace={trace}" in logs["mcp-data"], trace)
    values = samples(pages["agent-api"])
    t.check("agent-api có metric từ chối theo tool và role", values['day28_agent_tool_denied_total{role="viewer",tool="read_erp"}'] > 0 and values['day28_auth_failures_total{reason="expired"}'] > 0)
    for name in MCP:
        counted = sum(v for k, v in samples(pages[name]).items() if k.startswith("day28_mcp_tool_calls_total"))
        t.check(f"{name} đếm lời gọi tool theo kết quả", counted > 0, f"{counted:.0f} lời gọi từ lúc khởi động")
    t.check("research-agent đếm tác vụ", samples(pages["research-agent"])['day28_a2a_tasks_total{outcome="failed"}'] > 0)
    private = [v for v in SECRETS.values() if len(v) >= 16]
    for label, texts in (("metrics", pages), ("log", logs)):
        dirty = [name for name, text in texts.items() if "eyJ" in text or any(v in text for v in private)]
        t.check(f"{label} không chứa token, key hay mật khẩu", not dirty, ", ".join(dirty) or f"{len(texts)} dịch vụ")
    stored = admin_sql("litellm", """SELECT count(*) FILTER (WHERE call_type = 'call_mcp_tool') || ' ' || count(*) FILTER (WHERE s::text LIKE '%eyJ%') FROM "LiteLLM_SpendLogs" s""").stdout.split()
    t.check("nhật ký của LiteLLM trong Postgres có lời gọi MCP nhưng không có JWT", int(stored[0]) > 0 and stored[1] == "0", f"{stored[0]} lời gọi tool")
    t.check("nhãn metrics không có mã khách hay câu hỏi", not any('"C-' in text or CAPS in text for text in pages.values()))
