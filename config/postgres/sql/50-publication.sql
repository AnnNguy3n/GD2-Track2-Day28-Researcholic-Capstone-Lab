-- Publication cho Debezium. Do postgres tạo, nên role cdc không cần sở hữu bảng hay có thêm quyền.
SELECT 'CREATE PUBLICATION day28_publication'
WHERE NOT EXISTS (SELECT FROM pg_publication WHERE pubname = 'day28_publication')
\gexec

-- Chỉ sửa khi danh sách bảng khác đúng ba bảng nguồn.
SELECT 'ALTER PUBLICATION day28_publication SET TABLE crm.accounts, erp.orders, erp.credit_requests'
WHERE ARRAY(SELECT schemaname || '.' || tablename FROM pg_publication_tables WHERE pubname = 'day28_publication' ORDER BY 1)
      IS DISTINCT FROM ARRAY['crm.accounts', 'erp.credit_requests', 'erp.orders']
\gexec
