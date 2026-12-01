"""SOW: photos on lines (from the inspection report or uploaded)

Revision ID: b3e8f1a7d4c2
Revises: a9d3e6f2c8b1
Create Date: 2026-12-01 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b3e8f1a7d4c2'
down_revision: Union[str, None] = 'a9d3e6f2c8b1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'sow_photos',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sow_id', sa.Integer(), sa.ForeignKey('sows.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('line_id', sa.Integer(), sa.ForeignKey('sow_lines.id', ondelete='SET NULL'), nullable=True, index=True),
        sa.Column('filename', sa.String(80), nullable=False),
        sa.Column('source', sa.String(10), nullable=False, server_default='upload'),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('sow_photos')
