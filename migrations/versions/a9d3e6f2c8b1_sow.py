"""Tools › SOW: scope of work, sections, lines, contractor quotes

Revision ID: a9d3e6f2c8b1
Revises: f2b7c9e4a1d6
Create Date: 2026-12-01 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a9d3e6f2c8b1'
down_revision: Union[str, None] = 'f2b7c9e4a1d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'sows',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('title', sa.String(255), nullable=False),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'sow_groups',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sow_id', sa.Integer(), sa.ForeignKey('sows.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
    )
    op.create_table(
        'sow_lines',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sow_id', sa.Integer(), sa.ForeignKey('sows.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('group_id', sa.Integer(), sa.ForeignKey('sow_groups.id', ondelete='SET NULL'), nullable=True),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('location', sa.String(120), nullable=False, server_default=''),
        sa.Column('work', sa.Text(), nullable=False, server_default=''),
        sa.Column('must', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('inspection_priority', sa.String(10), nullable=True),
        sa.Column('inspection_page', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'sow_quotes',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sow_id', sa.Integer(), sa.ForeignKey('sows.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('token', sa.String(40), nullable=False, unique=True, index=True),
        sa.Column('contractor_name', sa.String(120), nullable=False),
        sa.Column('provider_id', sa.Integer(), sa.ForeignKey('service_providers.id', ondelete='SET NULL'), nullable=True),
        sa.Column('contractor_notes', sa.Text(), nullable=True),
        sa.Column('submitted_at', sa.DateTime(), nullable=True),
        sa.Column('opened_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'sow_quote_prices',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('quote_id', sa.Integer(), sa.ForeignKey('sow_quotes.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('line_id', sa.Integer(), sa.ForeignKey('sow_lines.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('price', sa.Numeric(12, 2), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.UniqueConstraint('quote_id', 'line_id'),
    )


def downgrade() -> None:
    for t in ('sow_quote_prices', 'sow_quotes', 'sow_lines', 'sow_groups', 'sows'):
        op.drop_table(t)
