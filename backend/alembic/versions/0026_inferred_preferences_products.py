"""M4: inferred_preferences extends for own product soft recommendations.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-13
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "inferred_preferences",
        sa.Column(
            "kind",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'gift'"),
        ),
    )
    op.add_column(
        "inferred_preferences",
        sa.Column(
            "product_id",
            sa.Integer(),
            sa.ForeignKey("products.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "inferred_preferences",
        sa.Column("price_label", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "inferred_preferences",
        sa.Column(
            "is_seasonal",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_check_constraint(
        "ck_inferred_pref_kind",
        "inferred_preferences",
        "kind IN ('gift', 'product')",
    )
    op.create_index(
        "ix_inferred_pref_product_id",
        "inferred_preferences",
        ["product_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_inferred_pref_product_id", table_name="inferred_preferences")
    op.drop_constraint("ck_inferred_pref_kind", "inferred_preferences", type_="check")
    op.drop_column("inferred_preferences", "is_seasonal")
    op.drop_column("inferred_preferences", "price_label")
    op.drop_column("inferred_preferences", "product_id")
    op.drop_column("inferred_preferences", "kind")
