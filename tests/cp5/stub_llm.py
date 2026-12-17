"""Thay cho NHÀ CUNG CẤP mô hình, CHỈ dùng trong test. Đứng sau một LiteLLM thật, nói giao thức OpenAI, không nằm trong image hay compose.yaml.

Test nạp kịch bản qua POST /script: {câu hỏi: [bước, ...]}. Bước thứ n được dùng khi lượt đó đã có n câu của trợ lý, nên kịch bản
đóng vai quyết định của mô hình và không biết kết quả công cụ. {"echo": true} chép lại nguyên văn kết quả công cụ để test đối chiếu.
Vì vậy các bài dùng stub kiểm được đồ thị, quyền, duyệt, bộ nhớ và sandbox, KHÔNG chứng minh mô hình thật biết chọn công cụ hay trả lời đúng."""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SCRIPT, SEEN = {}, []


def research(user):
    """Phần của research-agent: ghép câu có chữ "có trần" từ chính tài liệu đầu tiên có câu đó."""
    for document in user["tai_lieu"]:
        sentences = [s for s in document["content"].split(". ") if "có trần" in s]
        if sentences:
            return f"{'. '.join(sentences)} [{document['doc_id']}]"
    return "Tài liệu hiện có không đủ thông tin."


def decide(messages):
    last = max(i for i, m in enumerate(messages) if m["role"] == "user")
    question, after = messages[last]["content"], messages[last + 1:]
    try:
        return {"text": research(json.loads(question))}
    except (ValueError, KeyError, TypeError):
        pass
    steps = SCRIPT.get(question, [{"text": "(mô phỏng) không có kịch bản cho câu này"}])
    step = steps[min(sum(m["role"] == "assistant" for m in after), len(steps) - 1)]
    if step.get("echo"):
        return {"text": "\n".join(m["content"] for m in after if m["role"] == "tool")}
    return step


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200, SEEN)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/script":
            SCRIPT.update(body)
            return self.reply(200, {})
        messages = [m | {"content": m["content"] if isinstance(m.get("content"), str) else "".join(p.get("text", "") for p in m.get("content") or [])} for m in body["messages"]]
        SEEN.append({"model": body["model"], "tools": [t["function"]["name"] for t in body.get("tools", [])], "choice": body.get("tool_choice"), "count": len(messages),
                     "question": next(m["content"] for m in reversed(messages) if m["role"] == "user")[:200], "extra": sorted(set(body) - {"messages", "tools"})})
        step = decide(messages)
        time.sleep(step.get("slow", 0))
        if step.get("error"):
            return self.reply(step["error"], {"error": {"message": "lỗi giả lập của nhà cung cấp", "type": "server_error"}})
        message = {"role": "assistant", "content": step.get("text")}
        if step.get("tools"):
            message["tool_calls"] = [{"id": f"call_{time.time_ns()}_{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                                     for i, (name, args) in enumerate(step["tools"])]
        # Số từ, không phải token của mô hình nào. Đủ để kiểm đường đi của số đếm tới LiteLLM, Prometheus và Langfuse (CP6).
        words = [len(" ".join(m["content"] for m in messages).split()), len(json.dumps(message, ensure_ascii=False).split())]
        self.reply(200, {"id": f"mo-phong-{time.time_ns()}", "object": "chat.completion", "created": int(time.time()), "model": body["model"],
                         "choices": [{"index": 0, "finish_reason": "tool_calls" if step.get("tools") else "stop", "message": message}],
                         "usage": {"prompt_tokens": words[0], "completion_tokens": words[1], "total_tokens": sum(words)}})

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
