"""SMS rounds: which campaign/platform they belong to (Launch Control 2026 archive)

Revision ID: e6c1a4f9b2d7
Revises: d4a8b2e7f1c3
Create Date: 2026-11-29 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e6c1a4f9b2d7'
down_revision: Union[str, None] = 'd4a8b2e7f1c3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Every round so far was sent with Launch Control.
    with op.batch_alter_table('campaign_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('campaign', sa.String(length=60), nullable=False,
                                      server_default='Launch Control 2026'))


def downgrade() -> None:
    with op.batch_alter_table('campaign_runs', schema=None) as batch_op:
        batch_op.drop_column('campaign')
