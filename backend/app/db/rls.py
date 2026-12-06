"""PostgreSQL Row-Level Security (RLS) policy definitions for tenant isolation."""

TENANT_SCOPED_TABLES: tuple[str, ...] = (
    "layers",
    "users",
    "documents",
    "audit_logs",
)

_TENANT_POLICY_EXPR = (
    "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"
)


def build_enable_rls_sql() -> list[str]:
    """Return SQL statements to enable, force, and create fail-closed RLS policies."""
    statements: list[str] = []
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
