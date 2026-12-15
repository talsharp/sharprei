"""SMS Inbox: reply type on each draft, for the score page

Revision ID: b8e4f0c2d6a3
Revises: a7d3e9b1c5f2
Create Date: 2026-12-15 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b8e4f0c2d6a3'
down_revision: Union[str, None] = 'a7d3e9b1c5f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('sms_items', sa.Column('draft_type', sa.String(length=60), nullable=False, server_default=''))


def downgrade() -> None:
    op.drop_column('sms_items', 'draft_type')
