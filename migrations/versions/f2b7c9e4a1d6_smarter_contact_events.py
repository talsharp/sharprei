"""Smarter Contact webhook events (stage 1: watching)

Revision ID: f2b7c9e4a1d6
Revises: e6c1a4f9b2d7
Create Date: 2026-12-01 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f2b7c9e4a1d6'
down_revision: Union[str, None] = 'e6c1a4f9b2d7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'smarter_contact_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('event_id', sa.String(length=120), nullable=True, unique=True),
        sa.Column('event_type', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('contact_id', sa.String(length=120), nullable=True),
        sa.Column('is_test', sa.Boolean(), nullable=False, server_default='0'),
        sa.Column('signature_ok', sa.Boolean(), nullable=True),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('received_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_smarter_contact_events_contact_id', 'smarter_contact_events', ['contact_id'])
    op.create_index('ix_smarter_contact_events_received_at', 'smarter_contact_events', ['received_at'])


def downgrade() -> None:
    op.drop_table('smarter_contact_events')
