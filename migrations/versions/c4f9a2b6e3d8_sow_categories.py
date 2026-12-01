"""SOW: a category (trade) per line, and the category list

Revision ID: c4f9a2b6e3d8
Revises: b3e8f1a7d4c2
Create Date: 2026-12-01 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c4f9a2b6e3d8'
down_revision: Union[str, None] = 'b3e8f1a7d4c2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DEFAULTS = ["Electrical", "Plumbing", "Roof & Gutters", "HVAC", "Paint", "Exterior", "Windows & Doors",
            "Carpentry & Deck", "Masonry & Foundation", "Flooring", "Kitchen & Bath", "General"]


def upgrade() -> None:
    with op.batch_alter_table('sow_lines', schema=None) as batch_op:
        batch_op.add_column(sa.Column('category', sa.String(60), nullable=True))
    table = op.create_table(
        'sow_categories',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(60), nullable=False, unique=True),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
    )
    op.bulk_insert(table, [{"name": n, "position": i} for i, n in enumerate(DEFAULTS)])


def downgrade() -> None:
    op.drop_table('sow_categories')
    with op.batch_alter_table('sow_lines', schema=None) as batch_op:
        batch_op.drop_column('category')
