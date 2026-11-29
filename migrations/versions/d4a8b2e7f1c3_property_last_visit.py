"""rentals: last visit date (6-month house visit reminder)

Revision ID: d4a8b2e7f1c3
Revises: c7f3a9d2e6b8
Create Date: 2026-11-29 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4a8b2e7f1c3'
down_revision: Union[str, None] = 'c7f3a9d2e6b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('properties', schema=None) as batch_op:
        batch_op.add_column(sa.Column('last_visit_date', sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('properties', schema=None) as batch_op:
        batch_op.drop_column('last_visit_date')
