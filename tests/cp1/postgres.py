"""Phần Hưng: cấu hình Postgres và quyền của từng role, thử bằng kết nối thật có mật khẩu."""
from harness import SECRETS, docker_exec, unique
from common import ROOT

SQL_DIR = ROOT / "config" / "postgres" / "sql"

PASSWORDS = {
    "cdc": "CDC_PASSWORD", "ingest": "INGEST_DB_PASSWORD", "agent_app": "APP_DB_PASSWORD",
    "airflow": "AIRFLOW_DB_PASSWORD", "litellm": "LITELLM_DB_PASSWORD",
    "langfuse": "LANGFUSE_DB_PASSWORD", "agent_state": "AGENT_DB_PASSWORD",
}
# role -> database duy nhất được vào
HOME = {"cdc": "capstone", "ingest": "capstone", "agent_app": "capstone", "airflow": "airflow",
        "litellm": "litellm", "langfuse": "langfuse", "agent_state": "agent"}
DATABASES = {"capstone", "airflow", "litellm", "langfuse", "agent"}


def admin_sql(database, sql):
    """Chạy bằng postgres qua unix socket trong container."""
    return docker_exec("postgres", "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", database, stdin=sql)


def role_sql(role, database, sql, password=None, extra=""):
    """Kết nối qua mạng Docker. Không dùng 127.0.0.1 vì image mặc định tin mọi kết nối từ đó, không hỏi mật khẩu."""
    target = f"host=postgres user={role} dbname={database} connect_timeout=5 {extra}"
    return docker_exec("postgres", "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-d", target, stdin=sql,
                       env={"PGPASSWORD": password or SECRETS[PASSWORDS[role]]})


def verify(t):
    ready = docker_exec("postgres", "pg_isready", "-h", "postgres")
    t.check("pg_isready", ready.returncode == 0, ready.stdout.strip())
    level = admin_sql("postgres", "SHOW wal_level").stdout.strip()
    t.check("SHOW wal_level = logical", level == "logical", level)
    found = set(admin_sql("postgres", "SELECT datname FROM pg_database").stdout.split())
    t.check("đủ 5 database", DATABASES <= found, ", ".join(sorted(DATABASES & found)))
    found = set(admin_sql("capstone", "SELECT nspname FROM pg_namespace").stdout.split())
    t.check("schema crm, erp, serving", {"crm", "erp", "serving"} <= found)
    version = admin_sql("capstone", "SELECT extversion FROM pg_extension WHERE extname = 'vector'").stdout.strip()
    t.check("extension vector trong capstone", version, version)

    rows = admin_sql("postgres", "SELECT rolname, rolcanlogin, rolreplication, rolsuper OR rolcreatedb OR rolcreaterole OR "
                                 "rolbypassrls FROM pg_roles WHERE oid > 16383 ORDER BY 1").stdout.split()
    expected = sorted(f"{role}|t|{'t' if role == 'cdc' else 'f'}|f" for role in HOME)
    t.check("7 role, chỉ cdc có REPLICATION, không role nào có quyền quản trị", sorted(rows) == expected, " ".join(rows))

    for role, home in HOME.items():
        who = role_sql(role, home, "SELECT current_user || '@' || current_database()")
        t.check(f"{role} đăng nhập {home}", who.stdout.strip() == f"{role}@{home}", who.stderr.strip()[:120])
    allowed = admin_sql("postgres", "SELECT rolname || ':' || datname FROM pg_roles, pg_database "
                                    "WHERE pg_roles.oid > 16383 AND datallowconn AND has_database_privilege(rolname, datname, 'CONNECT')")
    t.check("mỗi role chỉ CONNECT được database của mình",
            set(allowed.stdout.split()) == {f"{role}:{db}" for role, db in HOME.items()}, " ".join(sorted(allowed.stdout.split())))


def test_privileges(t):
    """Áp đúng các tệp SQL thật lên database tạm có bảng mẫu, nên không đụng tới capstone."""
    for role in HOME:
        other = "litellm" if role != "litellm" else "capstone"
        denied = role_sql(role, other, "SELECT 1")
        t.check(f"{role} bị từ chối vào {other}", "permission denied for database" in denied.stderr, denied.stderr.strip()[-90:])
    denied = role_sql("agent_app", "capstone", "SELECT 1", password="mat-khau-sai")
    t.check("mật khẩu sai bị từ chối", "password authentication failed" in denied.stderr)

    slot = "CREATE_REPLICATION_SLOT cp1_probe TEMPORARY LOGICAL pgoutput"
    made = role_sql("cdc", "capstone", slot, extra="replication=database")
    t.check("cdc tạo được logical replication slot", made.returncode == 0, (made.stdout or made.stderr).strip()[:90])
    denied = role_sql("agent_app", "capstone", slot, extra="replication=database")
    t.check("agent_app không dùng được replication", denied.returncode != 0, denied.stderr.strip()[-90:])
    tables = admin_sql("litellm", "SELECT count(*) FROM pg_tables WHERE tableowner = 'litellm' AND schemaname = 'public'").stdout.strip()
    t.check("LiteLLM tự tạo được bảng trong database của mình", int(tables or 0) > 0, f"{tables} bảng")

    probe = unique("cp1_probe").replace("-", "_")
    apply = lambda name: docker_exec("postgres", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", probe,  # noqa: E731
                                     stdin=(SQL_DIR / name).read_text(encoding="utf-8"))
    try:
        admin_sql("postgres", f"CREATE DATABASE {probe}")
        steps = [apply("30-capstone.sql"), apply("40-credit-requests.sql")]
        t.check("SQL chạy được khi chưa có bảng nghiệp vụ", all(s.returncode == 0 for s in steps), steps[0].stderr.strip()[:120])
        # Bảng tạo SAU khi cấp quyền, để thử đúng quyền mặc định mà CP2 sẽ dựa vào.
        admin_sql(probe, """
            CREATE TABLE crm.accounts (id text PRIMARY KEY, credit_vnd bigint);
            CREATE TABLE erp.orders (id text PRIMARY KEY, amount_vnd bigint);
            CREATE TABLE erp.credit_requests (id text PRIMARY KEY, idempotency_key text UNIQUE);
            CREATE TABLE serving.account_features (account_id text PRIMARY KEY, embedding vector(3));
            INSERT INTO crm.accounts VALUES ('C-1', 1); INSERT INTO erp.orders VALUES ('O-1', 1);""")
        insert = "INSERT INTO erp.credit_requests VALUES ('R-{0}', 'k{0}') ON CONFLICT (idempotency_key) DO NOTHING"
        t.check("trước bước cấp riêng: agent_app chưa INSERT được credit_requests",
                "permission denied" in role_sql("agent_app", probe, insert.format(1)).stderr)
        again = [apply("30-capstone.sql"), apply("40-credit-requests.sql")]
        t.check("chạy lại SQL khi đã có bảng", all(s.returncode == 0 for s in again))

        check_source_grants(t, probe)

        cases = [
            ("cdc", True, "SELECT * FROM crm.accounts"),
            ("cdc", True, "SELECT * FROM erp.orders"),
            ("cdc", False, "INSERT INTO crm.accounts VALUES ('C-2', 1)"),
            ("cdc", False, "SELECT * FROM serving.account_features"),
            ("ingest", True, "INSERT INTO serving.account_features VALUES ('C-1', '[1,2,3]') "
                             "ON CONFLICT (account_id) DO UPDATE SET embedding = excluded.embedding"),
            ("ingest", True, "DELETE FROM serving.account_features WHERE account_id = 'C-9'"),
            ("ingest", False, "SELECT * FROM crm.accounts"),
            ("ingest", False, "INSERT INTO erp.credit_requests VALUES ('R-9', 'k9')"),
            ("agent_app", True, "SELECT * FROM crm.accounts"),
            ("agent_app", True, "SELECT * FROM erp.orders"),
            ("agent_app", True, "SELECT embedding <-> '[1,2,3]' FROM serving.account_features"),
            ("agent_app", True, insert.format(2)),
            ("agent_app", True, insert.format(2)),  # gửi lại cùng khóa không lỗi và không thêm dòng
            ("agent_app", False, "UPDATE erp.credit_requests SET id = 'R-3'"),
            ("agent_app", False, "DELETE FROM erp.credit_requests"),
            ("agent_app", False, "INSERT INTO erp.orders VALUES ('O-2', 1)"),
            ("agent_app", False, "UPDATE crm.accounts SET credit_vnd = 2"),
            ("agent_app", False, "INSERT INTO serving.account_features VALUES ('C-3', NULL)"),
            ("agent_app", False, "CREATE TABLE erp.x (id int)"),
            ("agent_app", False, "CREATE TABLE public.x (id int)"),
        ]
        for role, allowed, sql in cases:
            result = role_sql(role, probe, sql)
            ok = result.returncode == 0 if allowed else "permission denied" in result.stderr
            t.check(f"{role} {'được' if allowed else 'KHÔNG được'}: {sql[:62]}", ok, "" if ok else result.stderr.strip()[:120])
        rows = admin_sql(probe, "SELECT count(*) FROM erp.credit_requests").stdout.strip()
        t.check("gửi lại cùng idempotency_key vẫn một dòng", rows == "1", f"{rows} dòng")
    finally:
        admin_sql("postgres", f"DROP DATABASE IF EXISTS {probe} WITH (FORCE)")
    check_source_grants(t, "capstone")


def check_source_grants(t, database):
    """Kiểm tra cùng ma trận trên DB tạm và các bảng nguồn thật, không ghi dữ liệu."""
    tables = ("crm.accounts", "erp.orders", "erp.credit_requests")
    privileges = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
    result = admin_sql(database, """
        SELECT name, role_name, privilege,
               has_table_privilege(role_name, to_regclass(name), privilege)
        FROM (VALUES ('crm.accounts'), ('erp.orders'), ('erp.credit_requests')) AS src(name)
        CROSS JOIN (VALUES ('agent_app'), ('cdc')) AS roles(role_name)
        CROSS JOIN (VALUES ('SELECT'), ('INSERT'), ('UPDATE'), ('DELETE'), ('TRUNCATE')) AS perms(privilege);
    """)
    if not t.check(f"{database}: đọc đủ ma trận quyền", result.returncode == 0 and
                   len(result.stdout.splitlines()) == len(tables) * 2 * len(privileges)):
        return
    grants = {}
    for line in result.stdout.splitlines():
        table, role, privilege, allowed = line.split("|")
        grants[table, role, privilege] = allowed
    for table in tables:
        if not grants[table, "agent_app", "SELECT"]:
            if database == "capstone":
                t.skip(f"quyền trên {database}.{table}", "chưa có bảng nguồn, kiểm lại sau khi nạp CP2 và chạy make db-init")
            else:
                t.check(f"{database}: có bảng {table}", False)
            continue
        for role in ("agent_app", "cdc"):
            expected = {"SELECT"}
            if role == "agent_app" and table == "erp.credit_requests":
                expected.add("INSERT")
            actual = {perm for perm in privileges if grants[table, role, perm] == "t"}
            t.check(f"{database}: {role} trên {table}", actual == expected, ", ".join(sorted(actual)))
