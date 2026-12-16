-- Schema và quyền trong capstone. Dùng current_database() để test áp được lên một database tạm.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS crm;
CREATE SCHEMA IF NOT EXISTS erp;
CREATE SCHEMA IF NOT EXISTS serving;

SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database()) \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO cdc, ingest, agent_app', current_database()) \gexec

GRANT USAGE ON SCHEMA crm, erp TO cdc, agent_app;
GRANT USAGE ON SCHEMA serving TO ingest, agent_app;

-- Bảng đã có.
GRANT SELECT ON ALL TABLES IN SCHEMA crm, erp TO cdc, agent_app;
GRANT SELECT ON ALL TABLES IN SCHEMA serving TO agent_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA serving TO ingest;

-- Bảng sẽ tạo ở CP2 trở đi. Quyền mặc định gắn với role tạo bảng, nên migration PHẢI chạy bằng postgres.
-- Bảng do role khác tạo sẽ không nhận các quyền này cho tới lần make db-init kế tiếp.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA crm, erp GRANT SELECT ON TABLES TO cdc, agent_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA serving GRANT SELECT ON TABLES TO agent_app;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA serving GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO ingest;
