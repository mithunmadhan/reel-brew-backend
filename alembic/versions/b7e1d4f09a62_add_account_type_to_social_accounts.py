"""add account_type to social_accounts

Revision ID: b7e1d4f09a62
Revises: a3f7c9e21b48
Create Date: 2026-12-27 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7e1d4f09a62'
down_revision: Union[str, Sequence[str], None] = 'a3f7c9e21b48'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('social_accounts', sa.Column('account_type', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('social_accounts', 'account_type')
