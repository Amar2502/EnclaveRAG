"""PostgreSQL Row-Level Security (RLS) policy and least-privilege role definitions."""

APP_ROLE_NAME = "enclave_app"

TENANT_SCOPED_TABLES: tuple[str, ...] = (
    "layers",
    "users",
    "documents",
    "audit_logs",
)

ALL_APP_TABLES: tuple[str, ...] = ("tenants", *TENANT_SCOPED_TABLES)

_TENANT_POLICY_EXPR = (
    "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"
)


def build_app_role_sql() -> list[str]:
    """Create a NOLOGIN NOBYPASSRLS role used by tenant-scoped transactions."""
    table_list = ", ".join(ALL_APP_TABLES)
    return [
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE_NAME}') THEN
                CREATE ROLE {APP_ROLE_NAME} NOLOGIN NOBYPASSRLS;
            END IF;
        END
        $$;
        """,
        f"GRANT {APP_ROLE_NAME} TO CURRENT_USER;",
        f"GRANT USAGE ON SCHEMA public TO {APP_ROLE_NAME};",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table_list} TO {APP_ROLE_NAME};",
    ]


def build_revoke_app_role_sql() -> list[str]:
    """Revoke table grants from the least-privilege app role (for migration downgrades)."""
    table_list = ", ".join(ALL_APP_TABLES)
    return [
        f"REVOKE ALL PRIVILEGES ON {table_list} FROM {APP_ROLE_NAME};",
    ]


def build_enable_rls_sql() -> list[str]:
    """Return SQL statements to enable, force, and create fail-closed RLS policies."""
    statements: list[str] = list(build_app_role_sql())
    for table in TENANT_SCOPED_TABLES:
        policy_name = f"tenant_isolation_{table}"
        statements.extend(
            [
                f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;",
                f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;",
                f"DROP POLICY IF EXISTS {policy_name} ON {table};",
                (
                    f"CREATE POLICY {policy_name} ON {table} "
                    f"USING ({_TENANT_POLICY_EXPR}) "
                    f"WITH CHECK ({_TENANT_POLICY_EXPR});"
                ),
            ]
        )
    return statements


def build_disable_rls_sql() -> list[str]:
    """Return SQL statements to drop tenant RLS policies (for migration downgrades)."""
    statements: list[str] = []
    for table in TENANT_SCOPED_TABLES:
        policy_name = f"tenant_isolation_{table}"
        statements.extend(
            [
                f"DROP POLICY IF EXISTS {policy_name} ON {table};",
                f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY;",
            ]
        )
    return statements
