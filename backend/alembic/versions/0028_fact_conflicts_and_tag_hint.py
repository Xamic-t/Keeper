"""Sprint 2: add facts.tag_hint and facts.conflicts_with_fact_id.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-17
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("facts", sa.Column("tag_hint", sa.String(length=32), nullable=True))
    op.add_column(
        "facts",
        sa.Column(
            "conflicts_with_fact_id",
            sa.Integer(),
            sa.ForeignKey("facts.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("facts", "conflicts_with_fact_id")
    op.drop_column("facts", "tag_hint")
