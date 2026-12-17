"""Đối chiếu trace Langfuse của từng lượt trong bộ nghiệm thu: đúng session, đúng mã trace, đúng công cụ đã chạy, đủ lời gọi mô hình.

CP6 chỉ kiểm một câu hỏi đơn. Ở đây một session có thể có nhiều lượt, có lượt dừng chờ duyệt rồi được duyệt ở một trace khác, và có lượt sau khi agent-api khởi động lại."""
import json
from collections import Counter

import checks
from obs import traces as fetch
from obs import wait_for

WRITE = "create_credit_request"


def exchanges(turns):
    """Gộp lượt hỏi với các lượt duyệt ngay sau nó, vì tool_calls của lượt duyệt tính từ câu hỏi ban đầu."""
    groups = []
    for turn in turns:
        if turn["kind"] == "resume" and groups:
            groups[-1].append(turn)
        else:
            groups.append([turn])
    return groups


def expected_tools(group):
    """Các công cụ phải có span TOOL: mọi lời gọi trừ công cụ bị từ chối quyền và thao tác ghi không được duyệt."""
    last, approved = group[-1], any(turn["approve"] for turn in group)
    return Counter(name for name in last["tools"] if name not in last["denied"] and (name != WRITE or approved))


def problems(turns, found):
    """Những điều còn thiếu hoặc sai của một session. Danh sách rỗng là đạt."""
    agent = {trace["id"]: trace for trace in found if trace["name"] == "agent-chat"}
    models = [trace for trace in found if trace["name"] == "litellm-acompletion"]
    wrong, chats = [], 0
    if set(agent) != {turn["trace"] for turn in turns}:
        wrong.append(f"{len(agent)}/{len(turns)} trace agent-chat đúng mã")
    for group in exchanges(turns):
        ran = Counter()
        for turn in group:
            trace = agent.get(turn["trace"])
            if not trace:
                continue
            root = next((o for o in trace["observations"] if o["name"] == "agent-chat"), None)
            if not root or not root.get("endTime") or (root.get("output") or {}).get("status") != turn["status"]:
                wrong.append(f"span gốc chưa đóng hoặc sai trạng thái, cần {turn['status']}")
            if trace.get("userId") != turn["user"]:
                wrong.append("sai người dùng")
            steps = [o for o in trace["observations"] if o["name"] != "agent-chat"]
            if any(not o.get("endTime") for o in steps):
                wrong.append("có bước chưa đóng")
            chats += sum(o["name"] == "CHAT" for o in steps)
            ran.update(o["name"][5:] for o in steps if o["name"].startswith("TOOL "))
        if group[-1]["status"] == "done" and ran != expected_tools(group):
            wrong.append(f"span công cụ {dict(ran)}, cần {dict(expected_tools(group))}")
    if not chats or len(models) != chats:
        wrong.append(f"{len(models)} trace litellm-acompletion cho {chats} bước CHAT")
    if any(not any(o.get("endTime") for o in trace.get("observations", [])) for trace in models):
        wrong.append("có trace LiteLLM chưa đóng")
    return wrong


def collect(cases, private, seconds=120):
    """Chờ mọi session đủ trace với một thời hạn chung. Trả {session: (trace, lỗi còn lại)}."""
    sessions = {}
    for case in cases:
        for turn in case.turns:
            if turn["status"]:
                sessions.setdefault(turn["session"], []).append(turn)
    result = {}

    def arrived():
        for session, turns in sessions.items():
            if session not in result or result[session][1]:
                try:
                    found = fetch(session)
                    result[session] = found, problems(turns, found)
                except RuntimeError as error:
                    result[session] = [], [str(error)]
        return not any(wrong for _, wrong in result.values())
    _, waited = wait_for(arrived, seconds, 5) if sessions else (None, 0)
    return result, waited


def attach(cases, result, private, waited):
    """Ghi kết quả trace vào nguồn (c) của từng ca, và quét nội dung trace tìm bí mật hay câu hỏi của người dùng."""
    for case in cases:
        sessions = list(dict.fromkeys(turn["session"] for turn in case.turns if turn["status"]))
        for session in sessions:
            found, wrong = result[session]
            tools = sum(o["name"].startswith("TOOL ") for t in found for o in t["observations"])
            case.check("c", f"ca {case.number}: trace của sessionId={session} đủ và khớp tool_calls", not wrong, "; ".join(wrong) or f"{len(found)} trace, {tools} span TOOL, chờ {waited:.0f} giây")
            text = json.dumps(found, ensure_ascii=False)
            dirty = checks.leaks(text, private) + [f"câu hỏi của ca {case.number}" for turn in case.turns if turn["said"] and turn["said"] in text]
            case.check("c", f"ca {case.number}: trace không có bí mật hay nội dung câu hỏi", found and not dirty, ", ".join(dirty) or f"quét {len(text)} ký tự")


def cost(result):
    """Tổng chi phí của các trace LiteLLM. None nếu có trace thiếu số này."""
    values = [trace.get("totalCost") for found, _ in result.values() for trace in found if trace["name"] == "litellm-acompletion"]
    return sum(values) if values and all(isinstance(v, (int, float)) for v in values) else None
