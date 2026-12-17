"""Đọc số tiền VND trong câu tiếng Việt: 300 triệu, 1,5 tỷ, 2 tỷ 500 triệu, 300.000.000 đồng.

Dùng để đối chiếu số mô hình đưa ra với câu người dùng hoặc tài liệu thật sự viết. Không đọc được thì bỏ qua, không đoán."""
import re
import unicodedata
from fractions import Fraction
from typing import NamedTuple

UNITS = {"ty": 10**9, "ti": 10**9, "trieu": 10**6, "tr": 10**6, "nghin": 10**3, "ngan": 10**3, "k": 10**3}
NUMBER = r"\d{1,3}(?:\.\d{3})+(?!\d)|\d{1,3}(?:,\d{3})+(?!\d)|\d{1,3}(?: \d{3}){2,}(?!\d)|\d+(?:[.,]\d+)?"
PART = re.compile(rf"({NUMBER})\s*(ty|ti|trieu|tr|nghin|ngan|k)\b(\s+ruoi\b)?")
BARE = re.compile(rf"({NUMBER})(\s*(?:vnd|dong|d)\b)?")


class Amount(NamedTuple):
    value: int
    start: int
    end: int


def plain(text):
    """Chữ thường không dấu, giữ nguyên độ dài so với bản NFC để vị trí tìm được dùng lại trên câu gốc."""
    return "".join("d" if char in "đĐ" else unicodedata.normalize("NFD", char)[0].lower()[:1] for char in unicodedata.normalize("NFC", text))


def number(text):
    if re.fullmatch(r"\d{1,3}(?:([., ])\d{3})(?:\1\d{3})*", text):
        return Fraction(re.sub(r"\D", "", text))
    return Fraction(text.replace(",", "."))


def amounts(text):
    """Các số tiền theo thứ tự xuất hiện. Số không có đơn vị chỉ được tính khi từ một triệu trở lên hoặc có chữ đồng, VND."""
    original, flat = unicodedata.normalize("NFC", text), plain(text)
    found, position = [], 0
    while match := re.compile(r"\d").search(flat, position):
        start = match.start()
        before = flat[:start]
        if re.search(r"[\w.,]$|\w-$", before):  # đuôi của mã như C-1001 hay phần sau của một số khác
            position = re.compile(r"[\d.,]*").match(flat, start).end()
            continue
        total, end, previous = Fraction(0), start, None
        while part := PART.match(flat, end if previous is None else re.compile(r"\s*").match(flat, end).end()):
            unit = part[2]
            if unit == "ti" and original[part.start(2):part.end(2)].lower() == "ti" or previous and UNITS[unit] >= previous:
                break
            total += (number(part[1]) + (Fraction(1, 2) if part[3] else 0)) * UNITS[unit]
            end, previous = part.end(), UNITS[unit]
        if previous is None:
            part = BARE.match(flat, start)
            total, end = number(part[1]), part.end() if part[2] else part.end(1)
            if not part[2] and total < 10**6:
                position = part.end(1)
                continue
        position = end
        negative = before.endswith("-") or re.search(r"\bam\s$", before)
        if total.denominator == 1:
            found.append(Amount(-int(total) if negative else int(total), start, end))
    return found
