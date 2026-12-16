"""Quy ước dùng chung giữa pipeline và bước kiểm tra khi make up."""
import hashlib
import json

# Tăng khi đổi model hoặc cách ghép văn bản.
INDEX_VERSION = 1


def revision(document):
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()
