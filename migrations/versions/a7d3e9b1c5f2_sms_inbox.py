"""SMS Inbox: drafts for seller replies, settings, stopped contacts

Revision ID: a7d3e9b1c5f2
Revises: d5a1c7e9f3b4
Create Date: 2026-12-15 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'a7d3e9b1c5f2'
down_revision: Union[str, None] = 'd5a1c7e9f3b4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'sms_items',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('contact_id', sa.String(length=120), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False, server_default='pending'),
        sa.Column('kind', sa.String(length=20), nullable=False, server_default='reply'),
        sa.Column('name', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('address', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('labels', sa.Text(), nullable=False, server_default='[]'),
        sa.Column('conversation', sa.Text(), nullable=False, server_default='[]'),
        sa.Column('newest_msg_id', sa.String(length=120), nullable=False, server_default=''),
        sa.Column('last_incoming_at', sa.DateTime(), nullable=True),
        sa.Column('draft_case', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('draft_reason', sa.Text(), nullable=False, server_default=''),
        sa.Column('draft_reply', sa.Text(), nullable=False, server_default=''),
        sa.Column('draft_label', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('draft_workflow', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('draft_confidence', sa.Integer(), nullable=True),
        sa.Column('draft_model', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('draft_needs_tal', sa.Boolean(), nullable=False, server_default='1'),
        sa.Column('draft_error', sa.Text(), nullable=False, server_default=''),
        sa.Column('final_reply', sa.Text(), nullable=False, server_default=''),
        sa.Column('final_label', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('final_workflow', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('note', sa.Text(), nullable=False, server_default=''),
        sa.Column('decided_at', sa.DateTime(), nullable=True),
        sa.Column('decided_by', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('send_after', sa.DateTime(), nullable=True),
        sa.Column('sent_at', sa.DateTime(), nullable=True),
        sa.Column('result', sa.Text(), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_sms_items_contact_id', 'sms_items', ['contact_id'])
    op.create_index('ix_sms_items_status', 'sms_items', ['status'])
    op.create_table(
        'sms_settings',
        sa.Column('key', sa.String(length=80), primary_key=True),
        sa.Column('value', sa.Text(), nullable=False, server_default=''),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
    )
    op.create_table(
        'sms_stopped_contacts',
        sa.Column('contact_id', sa.String(length=120), primary_key=True),
        sa.Column('name', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('reason', sa.String(length=255), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('sms_stopped_contacts')
    op.drop_table('sms_settings')
    op.drop_table('sms_items')
