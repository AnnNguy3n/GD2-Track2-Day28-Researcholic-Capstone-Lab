# Nộp bài

Nộp **một link repo GitHub công khai** của nhóm lên LMS trước hạn.

## Repo nộp phải có

- Toàn bộ mã và cấu hình do nhóm viết (compose, Dockerfile, SQL, Python, YAML, DAG, Makefile).
- `README.md` của nhóm: cách chạy từ máy trống trong <= 10 lệnh, bảng cổng, vai trò thành viên.
- `.env.example` (không có giá trị thật). **Tuyệt đối không** có `.env`, `.openrouter.env`, khóa, token.
- `evidence/`: log/đầu ra thật của CP1–CP7 và 3 lần chạy `make test` (kèm thời điểm).
- `submission/REPORT.md` (theo [REPORT_TEMPLATE.md](REPORT_TEMPLATE.md)), ảnh Grafana và trace Langfuse (che thông tin nhạy cảm).
- Lịch sử git nguyên vẹn (không squash xóa dấu vết đóng góp, không force-push sau hạn).

## Tự kiểm trước khi nộp

```bash
git clone <link-repo-cong-khai> /tmp/check && cd /tmp/check
# cấp khóa mô hình riêng rồi chạy:
make up && make test
git log --format='%an' | sort | uniq -c        # mọi thành viên đều có commit
grep -rIE "sk-or-|BEGIN (RSA|PRIVATE)|password\s*=\s*['\"][^$]" . | head   # không có gì
```

Giảng viên clone repo, cấp khóa mô hình riêng, chạy `make up && make test` và bộ biến thể ẩn. Repo không dựng được từ máy trống = mất điểm A và D.
