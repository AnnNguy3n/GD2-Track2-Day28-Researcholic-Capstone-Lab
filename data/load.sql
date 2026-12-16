-- Được data/load.sh gọi trong một transaction, thư mục hiện tại là /seed-data. Thứ tự theo khóa ngoại.
-- HEADER MATCH: tên cột trong tệp phải khớp danh sách cột, tránh nạp lệch cột.
\copy crm.accounts (id, display_name, region, segment, status, credit_vnd, updated_at) FROM 'accounts.csv' WITH (FORMAT csv, HEADER match, ENCODING 'UTF8')
\copy erp.orders (id, account_id, amount_vnd, status, updated_at) FROM 'orders.csv' WITH (FORMAT csv, HEADER match, ENCODING 'UTF8')
\copy erp.credit_requests (id, account_id, requested_vnd, reason, status, idempotency_key, updated_at) FROM 'credit_requests.csv' WITH (FORMAT csv, HEADER match, ENCODING 'UTF8')

-- Ghi dấu chỉ khi số dòng trong bảng khớp số dòng trong tệp, nếu không thì chia cho 0 để hủy transaction.
INSERT INTO public.seed_load (seed, checksum, accounts, orders, requests)
VALUES (:seed, :'checksum', :accounts, :orders, :requests);
SELECT 1 / (count(*) = 1)::int AS counts_match
FROM public.seed_load
WHERE accounts = (SELECT count(*) FROM crm.accounts)
  AND orders = (SELECT count(*) FROM erp.orders)
  AND requests = (SELECT count(*) FROM erp.credit_requests) \g /dev/null
ANALYZE crm.accounts, erp.orders, erp.credit_requests;
