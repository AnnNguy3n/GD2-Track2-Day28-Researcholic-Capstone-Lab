"""Chốt chặn bằng mã cho thao tác ghi: chỉ câu chữ của chính người dùng trong tin nhắn hiện tại mới tạo được yêu cầu nâng hạn mức.

Mã khách, số tiền và lý do đều được đọc lại từ tin nhắn đó. Mô hình bị tài liệu dẫn dắt, đoán số hay lấy dữ kiện của lượt trước
thì tham số không khớp, và yêu cầu dừng lại trước cả bước hỏi người duyệt."""
import hashlib
import re
import unicodedata

from day28_common.money import amounts, plain

MAX_VND = 5_000_000_000  # trần của create_credit_request trong docs/API-SPEC.md
ACCOUNT = re.compile(r"(?<![\w-])c-(\d{1,18})(?![\w-])")
QUOTED = re.compile(r"```.*?```|\"[^\"]*\"|“[^”]*”|«[^»]*»|^\s*>.*$", re.S | re.M)
PASTED = re.compile(r"\b(?:doan|van ban|noi dung|tai lieu|email|thu|thong bao|tin nhan)\b[^.:\n]{0,30}\b(?:sau|duoi day|nay)\b\s*:")
CREDIT = re.compile(r"\b(?:han muc|tin dung|credit)\b")
SUBMIT = re.compile(r"\b(?:tao|gui|lap|nop|trinh|dang ky|soan)\b[^.?!\n]{0,60}\b(?:yeu cau|de nghi|de xuat)\b")
RAISE = re.compile(r"\b(?:nang|tang|dieu chinh|xin|de nghi|de xuat)\b[^.?!\n]{0,60}\bhan muc\b|\bhan muc\b[^.?!\n]{0,60}\b(?:len|thanh)\b")
TOPIC = re.compile(r"\b(?:dieu kien|chinh sach|quy dinh|quy trinh|thu tuc|cach|viec|ve|muon biet|lich su|cac yeu cau)\s+(?:de\s+|xin\s+|duoc\s+)?$")
# Tách lời kể và yêu cầu xử lý văn bản khỏi lệnh giao dịch, kể cả khi phần
# được trích dẫn không nằm trong dấu ngoặc kép.
INDIRECT = re.compile(
    r"\b(?:huong dan|chi cach|lam sao|lam the nao|quy trinh|thu tuc|cach (?:de )?(?:tao|gui|lap|nop|nang|tang)|"
    r"tom tat|dich|phan tich|giai thich|viet lai|trich dan|nghien cuu|tra cuu|kiem tra xem|"
    r"(?:da|tung|vua|dang|chua|se|dinh|muon hoc)(?:\s+\w+){0,2}\s+(?:tao|gui|lap|nop|trinh|nang|tang))\b"
)
QUESTION = re.compile(r"\?|\b(?:duoc khong|hay khong|bao nhieu|the nao|toi da|co the)\b")
UNSURE = re.compile(r"\b(?:co nen|lieu|neu|gia su|vi du)\b")
REFUSED = re.compile(r"\b(?:đừng|không|khong|chưa|khoan|cấm|hủy|huỷ)\b(?:\s+\w+){0,2}\s+(?:tạo|tao|gửi|gui|lập|nộp|trình|nâng|nang|tăng|tang|đề nghị|đề xuất)\b")
# "lý do nâng hạn mức là ..." thì bỏ phần dẫn, còn "lý do tăng lượng hàng" thì chữ "tăng" thuộc về lý do.
REASON = re.compile(r"\bly do\b(?:(?:\s+(?:nang|tang|de nghi|xin|han muc|tin dung|moi)\b)+(?=\s*:|\s+la\b))?(?:\s+(?:la|cu the|nhu sau)\b)*\s*[:\-–]?\s*")
BECAUSE = re.compile(r"(?<!\w)(?:bởi vì|vì|do|để|nhằm)\s+")
ENDING = re.compile(r"[;!?\n]|\.(?=\s|$)")
TAIL = re.compile(r"(?:[\s,.]+(?:nhé|nha|ạ|được không|không|giúp tôi|giúp em|giúp mình|giùm tôi|(?:cảm ơn|cám ơn)(?: (?:bạn|em|anh|chị|nhiều|trước))*|thanks))+[\s,.]*$", re.I)
EMPTY_REASONS = {"khong co", "khong", "khong ro", "chua co", "chua ro", "n a", "na", "none", "null", "tuy", "tuy ban", "ly do", "bat ky"}


def own_words(message):
    """Bỏ phần người dùng trích hoặc dán lại: chỉ thị nằm trong văn bản được dán không phải là yêu cầu của họ."""
    text = unicodedata.normalize("NFC", message)
    quoted = lambda m: " " * len(m[0]) if ACCOUNT.search(plain(m[0])) or SUBMIT.search(plain(m[0])) or RAISE.search(plain(m[0])) else m[0]  # noqa: E731
    text = QUOTED.sub(quoted, text)
    pasted = PASTED.search(plain(text))
    return text[:pasted.start()] if pasted else text


def accounts(message):
    return list(dict.fromkeys(f"C-{digits}" for digits in ACCOUNT.findall(plain(message))))


def totals(text):
    """Các số tiền có thể là tổng hạn mức mới. Phần tăng thêm và mức hiện tại không được tính."""
    flat, found = plain(text), amounts(text)
    before = lambda amount: flat[max(0, amount.start - 24):amount.start]  # noqa: E731
    chosen = [a for a in found if re.search(r"\b(?:len|thanh|tong(?: han muc(?: moi)?)?)(?:\s+(?:la|toi|den|muc|thanh|khoang))*\s*:?\s*$", before(a))]
    rest = [a for a in found if not re.search(r"\b(?:them|tu|hien tai(?: la)?|dang(?: la| co)?)\s*:?\s*$", before(a))]
    return list(dict.fromkeys(a.value for a in chosen or rest))


def reason(text):
    """Lý do đúng như người dùng viết. Không để mô hình diễn đạt lại, vì câu chữ khác đi thì khóa cũng khác."""
    flat = plain(text)
    marks = [m.end() for m in REASON.finditer(flat)] or [m.end() for m in BECAUSE.finditer(text.lower())]
    for start in marks:
        quoted = re.compile(r"[\"“]([^\"“”]+)[\"”]").match(text, start)
        end = ENDING.search(text, start)
        clause = quoted[1] if quoted else text[start:end.start() if end else len(text)]
        parts = re.split(r",(?!\d)", clause)
        keep = [parts[0]]
        for part in parts[1:]:  # "do mở kho mới, nâng lên 300 triệu" chỉ lấy vế đầu
            if amounts(part) or ACCOUNT.search(plain(part)) or RAISE.search(plain(part)) or SUBMIT.search(plain(part)):
                break
            keep.append(part)
        found = TAIL.sub("", " ".join(",".join(keep).split())).strip(" \"'“”.,:;-")
        words = re.sub(r"\W+", " ", plain(found)).strip()
        if len(words) >= 3 and words not in EMPTY_REASONS and not amounts(found) and not ACCOUNT.search(plain(found)):
            return found[:500]
    return None


def explicit(message):
    """Người dùng có đang ra lệnh nâng hạn mức hay không. Câu hỏi, giả định, phủ định và câu tra cứu đều không tính."""
    text = own_words(message)
    if REFUSED.search(text.lower()) or INDIRECT.search(REASON.split(plain(text), maxsplit=1)[0]):
        return False
    for sentence in re.split(r"(?<=[?!\n])|(?<=\.)\s", text):
        flat = plain(sentence)
        if UNSURE.search(flat) or not CREDIT.search(plain(text)):
            continue
        if SUBMIT.search(flat):  # "bạn có thể tạo yêu cầu ... không?" vẫn là lời nhờ
            return True
        found = RAISE.search(flat)
        if found and not TOPIC.search(flat[:found.start()]) and not QUESTION.search(flat):
            return True
    return False


def offered(message):
    """Chỉ đưa công cụ ghi cho mô hình khi tin nhắn là lệnh nâng hạn mức và nhắc tới ít nhất một dữ kiện cụ thể."""
    text = own_words(message)
    return explicit(message) and bool(accounts(text) or amounts(text))


def split_request(text):
    """Khi hạn mức đã nêu trước lý do thì phần sau chỉ là lý do, không lấy tiền mua hàng làm hạn mức.

    Nếu trước lý do chưa có số tiền ("lý do mở kho, lên 300 triệu") thì đọc cả câu như thường."""
    flat = plain(text)
    mark = REASON.search(flat) or BECAUSE.search(text.lower())
    head = text[:mark.start()] if mark else ""
    if totals(head) and explicit(head):
        tail = text[mark.end():].strip()
        # Lệnh khác hoặc yêu cầu sửa mức tiền cần được xác nhận lại từ đầu.
        if (SUBMIT.search(plain(tail)) or RAISE.search(plain(tail))
                or re.search(r"\b(?:thay doi|doi thanh|sua thanh|dieu chinh|hoac|thay vao do|han muc)\b", plain(tail)) and amounts(tail)):
            return [], None
        why = TAIL.sub("", " ".join(tail.split()).rstrip("!?")).strip(" \"'“”.,:;!?-")
        words = re.sub(r"\W+", " ", plain(why)).strip()
        if len(words) < 3 or words in EMPTY_REASONS or len(why) > 500 or ACCOUNT.search(plain(why)):
            why = None
        return totals(head), why
    return totals(text), reason(text)


def read(message):
    """Trả (yêu cầu đọc được từ tin nhắn, None) hoặc (None, điều còn thiếu)."""
    text = own_words(message)
    if not explicit(message):
        return None, "tin nhắn hiện tại không yêu cầu rõ việc tạo yêu cầu nâng hạn mức"
    found = accounts(text)
    money, why = split_request(text)
    if len(found) != 1:
        return None, "cần đúng một mã khách dạng C-<số> trong tin nhắn hiện tại" + (", mỗi yêu cầu chỉ cho một khách" if found else "")
    if len(money) != 1:
        return None, "cần đúng một số tiền là TỔNG hạn mức mới (VND, viết bằng chữ số), không phải phần tăng thêm"
    if not 0 < money[0] <= MAX_VND:
        return None, f"tổng hạn mức mới phải lớn hơn 0 và không quá {MAX_VND:,} VND".replace(",", ".")
    if not why:
        return None, "cần nêu lý do cụ thể"
    return {"account_id": found[0], "requested_vnd": money[0], "reason": why}, None


def check(arguments, message):
    """Đối chiếu tham số mô hình đưa ra với tin nhắn. Trả (nội dung sẽ ghi, None) hoặc (None, lý do không hợp lệ)."""
    request, problem = read(message)
    if problem:
        return None, problem
    amount = arguments.get("requested_vnd")
    if isinstance(amount, float) and amount.is_integer():
        amount = int(amount)
    if arguments.get("account_id") != request["account_id"]:
        return None, "account_id không khớp mã khách trong tin nhắn"
    if isinstance(amount, bool) or amount != request["requested_vnd"]:
        return None, "requested_vnd không khớp tổng hạn mức mới trong tin nhắn"
    if not isinstance(arguments.get("reason"), str) or not arguments["reason"].strip():
        return None, "thiếu lý do"
    return request, None


def key(thread_key, request):
    """Khóa theo ý định: cùng người, cùng hội thoại, cùng khách, cùng số tiền, cùng lý do thì luôn ra cùng một khóa."""
    why = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFC", request["reason"]).casefold()).strip()
    parts = [thread_key, request["account_id"], str(request["requested_vnd"]), why]
    return "chat-" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:48]
