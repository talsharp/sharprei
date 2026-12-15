"""SMS Inbox: mark the replies Claude handled alone

Revision ID: c9f5a1d3e7b4
Revises: b8e4f0c2d6a3
Create Date: 2026-12-15 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c9f5a1d3e7b4'
down_revision: Union[str, None] = 'b8e4f0c2d6a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('sms_items', sa.Column('auto', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('sms_items', 'auto')
