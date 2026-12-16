"""Đối chiếu từng hạn mức trong câu trả lời A2A với chính sách hiện hành."""
import re

SEGMENT = re.compile(r"\b(sme|mid|enterprise)\b")
AMOUNT = re.compile(r"(?<![\d.,+-])\d+(?:[.,]\d+)?\s*(?:triệu|tỷ)\b")


def check_caps(policy, answer):
    """Mỗi phân khúc phải có đúng một số tiền trước khi chuyển sang phân khúc khác."""
    pairs = re.findall(r"phân khúc (\w+) có trần ([^.]+) đồng\.", policy.lower())
    expected = dict(pairs)
    if len(pairs) != 3 or set(expected) != {"sme", "mid", "enterprise"}:
        raise ValueError("Không đọc đủ ba phân khúc khác nhau từ DOC-CREDIT-03")
    parts = SEGMENT.split(" ".join(answer.lower().replace("tỉ", "tỷ").split()))
    amounts = {key: [] for key in expected}
    for name, clause in zip(parts[1::2], parts[2::2]):
        amounts[name].extend(AMOUNT.findall(clause))
    return {key: amounts[key] == [cap] for key, cap in expected.items()}
