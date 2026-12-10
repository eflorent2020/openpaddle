"""integer credits

Credits are always whole numbers (credits = ceil(...), PROMPT §1), so the Numeric(10,2)
columns become Integer (ARCHITECTURE §7 / R11). Existing values are rounded up, which is
a no-op for values written by the app.

Revision ID: c1b453e6dfd9
Revises: 006b917f7f14
Create Date: 2026-12-10 23:55:00

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1b453e6dfd9"
down_revision: str | None = "006b917f7f14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NUMERIC = sa.Numeric(precision=10, scale=2)


def _round_up(table: str, column: str) -> None:
    # Portable ceil for non-negative values (SQLite has no CEIL before 3.44).
    op.execute(
        f"UPDATE {table} SET {column} = CAST({column} AS INTEGER) + 1 "
        f"WHERE {column} IS NOT NULL AND {column} > CAST({column} AS INTEGER)"
    )


def upgrade() -> None:
    _round_up("usage_records", "credits")
    _round_up("users", "monthly_credit_limit")
    with op.batch_alter_table("usage_records", schema=None) as batch_op:
        batch_op.alter_column(
            "credits", existing_type=_NUMERIC, type_=sa.Integer(), existing_nullable=False
        )
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column(
            "monthly_credit_limit",
            existing_type=_NUMERIC,
            type_=sa.Integer(),
            existing_nullable=True,
        )


def downgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.alter_column(
            "monthly_credit_limit",
            existing_type=sa.Integer(),
            type_=_NUMERIC,
            existing_nullable=True,
        )
    with op.batch_alter_table("usage_records", schema=None) as batch_op:
        batch_op.alter_column(
            "credits", existing_type=sa.Integer(), type_=_NUMERIC, existing_nullable=False
        )
