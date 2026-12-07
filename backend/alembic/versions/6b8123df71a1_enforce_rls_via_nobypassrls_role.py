"""enforce_rls_via_nobypassrls_role

Revision ID: 6b8123df71a1
Revises: fcd2bd8a6e28
Create Date: 2026-12-07 13:42:13.031214

"""
from typing import Sequence, Union

from alembic import op

from app.db.rls import build_app_role_sql, build_revoke_app_role_sql


# revision identifiers, used by Alembic.
revision: str = '6b8123df71a1'
down_revision: Union[str, Sequence[str], None] = 'fcd2bd8a6e28'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create NOBYPASSRLS role enclave_app and grant table permissions."""
    for stmt in build_app_role_sql():
        op.execute(stmt)


def downgrade() -> None:
    """Revoke table permissions from enclave_app."""
    for stmt in build_revoke_app_role_sql():
        op.execute(stmt)
