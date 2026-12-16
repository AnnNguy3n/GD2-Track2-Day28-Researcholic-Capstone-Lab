-- capstone do quản trị viên sở hữu. Bốn database còn lại thuộc về đúng role dịch vụ,
-- nhờ vậy LiteLLM, Airflow, Langfuse và agent tự tạo được bảng trong database của mình.
SELECT format('CREATE DATABASE %I OWNER %I', db, owner)
FROM (VALUES ('capstone', 'postgres'), ('airflow', 'airflow'), ('litellm', 'litellm'),
             ('langfuse', 'langfuse'), ('agent', 'agent_state')) AS wanted(db, owner)
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = db)
\gexec

-- Mặc định Postgres cho mọi role CONNECT vào mọi database. Thu lại để mỗi dịch vụ chỉ vào được database của mình.
REVOKE ALL ON DATABASE postgres, template1, capstone, airflow, litellm, langfuse, agent FROM PUBLIC;
