"""dpop identity: usage records keyed by the e-actes token, local users/keys dropped

Auth moves to e-actes.app (DESIGN.md §2): DPoP-bound ES256 access tokens verified
offline. Identity for logs and quotas is the token's `sub` (user UUID) and `sid`
(device), so usage_records no longer references local rows: the foreign keys go,
`api_key_id` becomes `device_id`, and the users / api_keys tables are dropped.

Existing usage rows are kept as history: their user_id / device_id values are the
legacy local UUIDs (a different identity space than the e-actes sub/sid), so quotas
of the new identities start fresh.

Revision ID: f3a91c2d7b58
Revises: c1b453e6dfd9
Create Date: 2026-12-21 23:30:00

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from alembic.operations import BatchOperations

import app.db.base

revision: str = "f3a91c2d7b58"
down_revision: str | None = "c1b453e6dfd9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _usage_records(device_column: str) -> sa.Table:
    """The usage_records shape without foreign keys. Batch mode rebuilds the table on
    every backend (`recreate="always"`): the new table is created from this shape, the
    rows copied, the old table — its foreign keys and indexes with it — dropped. Same
    path on SQLite (which cannot drop constraints in place) and PostgreSQL."""
    return sa.Table(
        "usage_records",
        sa.MetaData(),
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column(device_column, sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=40), nullable=True),
        sa.Column("input_format", sa.String(length=10), nullable=False),
        sa.Column("bytes_in", sa.Integer(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("native_pages", sa.Integer(), nullable=False),
        sa.Column("ocr_pages", sa.Integer(), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=True),
        sa.Column("processing_time_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", app.db.base.UTCDateTime(timezone=True), nullable=False),
        # Named as PostgreSQL names them by default: a rebuilt table would otherwise keep
        # the `_alembic_tmp_usage_records_*` names.
        sa.PrimaryKeyConstraint("id", name="usage_records_pkey"),
        sa.UniqueConstraint("request_id", name="usage_records_request_id_key"),
    )


def _usage_indexes(batch_op: BatchOperations) -> None:
    batch_op.create_index(batch_op.f("ix_usage_records_user_id"), ["user_id"], unique=False)
    batch_op.create_index("ix_usage_records_user_created", ["user_id", "created_at"], unique=False)
    batch_op.create_index(batch_op.f("ix_usage_records_created_at"), ["created_at"], unique=False)


def upgrade() -> None:
    with op.batch_alter_table(
        "usage_records", copy_from=_usage_records("api_key_id"), recreate="always"
    ) as batch_op:
        batch_op.alter_column(
            "api_key_id",
            new_column_name="device_id",
            existing_type=sa.String(length=36),
            existing_nullable=False,
        )
        _usage_indexes(batch_op)
    op.drop_table("api_keys")
    op.drop_table("users")


def downgrade() -> None:
    # Local-identity schema restored (empty users/api_keys). The usage foreign keys are
    # NOT restored: the kept history carries e-actes UUIDs that no local row matches, so
    # PostgreSQL would refuse them (SQLite merely does not enforce them).
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("monthly_credit_limit", sa.Integer(), nullable=True),
        sa.Column("created_at", app.db.base.UTCDateTime(timezone=True), nullable=False),
        sa.Column("updated_at", app.db.base.UTCDateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_users_email"), ["email"], unique=True)
    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("key_prefix", sa.String(length=64), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("expires_at", app.db.base.UTCDateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", app.db.base.UTCDateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", app.db.base.UTCDateTime(timezone=True), nullable=True),
        sa.Column("created_at", app.db.base.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("api_keys", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_api_keys_key_prefix"), ["key_prefix"], unique=True)
        batch_op.create_index(batch_op.f("ix_api_keys_user_id"), ["user_id"], unique=False)
    with op.batch_alter_table(
        "usage_records", copy_from=_usage_records("device_id"), recreate="always"
    ) as batch_op:
        batch_op.alter_column(
            "device_id",
            new_column_name="api_key_id",
            existing_type=sa.String(length=36),
            existing_nullable=False,
        )
        _usage_indexes(batch_op)
