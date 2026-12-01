"""SOW: contractor links limited to categories; sections removed (Tal: not needed)

Revision ID: d5a1c7e9f3b4
Revises: c4f9a2b6e3d8
Create Date: 2026-12-01 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd5a1c7e9f3b4'
down_revision: Union[str, None] = 'c4f9a2b6e3d8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('sow_quotes', schema=None) as batch_op:
        batch_op.add_column(sa.Column('categories', sa.Text(), nullable=True))
    # Sections ("Main work" / "Additional / small fixes") are no longer used: every line
    # stays, in one list (only empty default sections existed when this ran).
    op.execute("UPDATE sow_lines SET group_id = NULL")
    op.execute("DELETE FROM sow_groups")


def downgrade() -> None:
    with op.batch_alter_table('sow_quotes', schema=None) as batch_op:
        batch_op.drop_column('categories')
