-- Bảy role đăng nhập của hệ thống. Mật khẩu lấy từ biến môi trường của postgres-init.
-- Chạy lại sẽ đặt mật khẩu theo .env hiện tại, nên đổi mật khẩu trong .env rồi make db-init là đủ.

-- Nếu ALTER ROLE lỗi, Postgres mặc định ghi cả câu lệnh (có mật khẩu) ra log. Tắt trong phiên này.
SET log_min_error_statement = 'panic';

\getenv cdc_pw CDC_PASSWORD
\getenv ingest_pw INGEST_DB_PASSWORD
\getenv app_pw APP_DB_PASSWORD
\getenv airflow_pw AIRFLOW_DB_PASSWORD
\getenv litellm_pw LITELLM_DB_PASSWORD
\getenv langfuse_pw LANGFUSE_DB_PASSWORD
\getenv agent_pw AGENT_DB_PASSWORD

SELECT format('CREATE ROLE %I', name)
FROM unnest(ARRAY['cdc', 'ingest', 'agent_app', 'airflow', 'litellm', 'langfuse', 'agent_state']) AS name
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = name)
\gexec

-- Chỉ cdc có REPLICATION để Debezium đọc WAL.
ALTER ROLE cdc         LOGIN REPLICATION   NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'cdc_pw';
ALTER ROLE ingest      LOGIN NOREPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'ingest_pw';
ALTER ROLE agent_app   LOGIN NOREPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'app_pw';
ALTER ROLE airflow     LOGIN NOREPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'airflow_pw';
ALTER ROLE litellm     LOGIN NOREPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'litellm_pw';
ALTER ROLE langfuse    LOGIN NOREPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'langfuse_pw';
ALTER ROLE agent_state LOGIN NOREPLICATION NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD :'agent_pw';
