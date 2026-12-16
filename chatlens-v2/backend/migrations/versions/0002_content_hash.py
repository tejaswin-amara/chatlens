"""Add content_hash column and unique deduplication index.

Revision ID: 0002_content_hash
Revises: 0001_initial_schema
Create Date: 2026-10-16 16:05:00.000000

"""

from typing import Sequence, Union

from alembic import op

revision: str = "0002_content_hash"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    ctx = op.get_context()
    if ctx.dialect.name == "postgresql":
        op.execute("ALTER TABLE messages ADD COLUMN IF NOT EXISTS content_hash TEXT;")
    else:
        conn = op.get_bind()
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(messages);").fetchall()}
        if "content_hash" not in cols:
            op.execute("ALTER TABLE messages ADD COLUMN content_hash TEXT;")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_messages_content_hash ON messages (content_hash);"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ux_messages_content_hash;")
    ctx = op.get_context()
    if ctx.dialect.name == "postgresql":
        op.execute("ALTER TABLE messages DROP COLUMN IF EXISTS content_hash;")
