-- Quyền ghi nghiệp vụ duy nhất của agent_app: INSERT vào erp.credit_requests.
-- Bảng được tạo ở 35-source-tables.sql. Khi chưa có bảng, câu lệnh không làm gì.
SELECT 'GRANT INSERT ON erp.credit_requests TO agent_app'
WHERE to_regclass('erp.credit_requests') IS NOT NULL
\gexec
