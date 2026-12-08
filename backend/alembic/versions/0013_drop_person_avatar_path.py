"""删 persons.avatar_path（D-1 A）

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-08

对应 `docs/29` D-1（用户 2026-12-08 拍板「A 删」）、`ARCHITECTURE` v3.6 §23.6、`docs/06` v1.3。

**为什么要删**：字段存在、API 返回，但**全项目没有任何写入点**，永远是 `None`。
留着只会让人以为「头像能传」。补头像上传要新接口 + 存储 + 裁剪，超出 V1 范围。
"""

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE persons DROP COLUMN IF EXISTS avatar_path")


def downgrade() -> None:
    op.execute("ALTER TABLE persons ADD COLUMN IF NOT EXISTS avatar_path text")
