-- Quyền ghi nghiệp vụ duy nhất của agent_app: INSERT vào erp.credit_requests.
-- CP1 chưa có bảng này nên câu lệnh không làm gì. CP2 tạo bảng xong phải chạy make db-init (hoặc make up).
SELECT 'GRANT INSERT ON erp.credit_requests TO agent_app'
WHERE to_regclass('erp.credit_requests') IS NOT NULL
\gexec
