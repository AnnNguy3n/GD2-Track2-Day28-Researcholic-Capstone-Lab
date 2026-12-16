"""Thay thế cho LLM, CHỈ dùng trong test và chỉ ở biên sinh văn bản. Không nằm trong image hay compose.yaml.

Câu trả lời được ghép từ chính các tài liệu mà research-agent gửi sang, không có đáp án viết sẵn. Vì vậy tìm sai tài liệu
thì câu trả lời cũng sai. Từ khóa trong câu hỏi chọn kiểu lỗi cần giả lập. GET /seen cho biết đã nhận được những gì.
"""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SEEN = []


def answer(question, documents):
    if "THỬ BỊA NGUỒN" in question:
        return "Hạn mức tùy ý [DOC-KHONG-CO-99]."
    if "THỬ KHÔNG NGUỒN" in question:
        return "Hạn mức tùy ý."
    first = documents[0]
    # Giữ các câu về trần hạn mức, không chép cả tài liệu dài hơn năm câu.
    sentences = [s for s in first["content"].split(". ") if "có trần" in s]
    return f"{'. '.join(sentences)} [{first['doc_id']}]"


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
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user = json.loads(request["messages"][1]["content"])
        SEEN.append({"path": self.path, "model": request["model"], "question": user["cau_hoi"], "documents": [d["doc_id"] for d in user["tai_lieu"]],
                     "traceparent": self.headers.get("traceparent"), "key": self.headers.get("Authorization")})
        if "THỬ CHẬM" in user["cau_hoi"]:
            time.sleep(20)
        if "THỬ LỖI" in user["cau_hoi"]:
            return self.reply(500, {"error": "lỗi giả lập"})
        self.reply(200, {"choices": [{"message": {"role": "assistant", "content": answer(user["cau_hoi"], user["tai_lieu"])}}]})

    def log_message(self, *args):
        pass


ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
