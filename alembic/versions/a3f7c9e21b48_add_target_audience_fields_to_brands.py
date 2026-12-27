"""add target audience fields to brands

Revision ID: a3f7c9e21b48
Revises: 91f39e2ae39a
Create Date: 2026-12-26 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a3f7c9e21b48'
down_revision: Union[str, Sequence[str], None] = '91f39e2ae39a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('brands', sa.Column('target_age_min', sa.Integer(), nullable=True))
    op.add_column('brands', sa.Column('target_age_max', sa.Integer(), nullable=True))
    op.add_column('brands', sa.Column('target_gender', sa.Text(), nullable=True))
    op.add_column('brands', sa.Column('target_locations', sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('brands', 'target_locations')
    op.drop_column('brands', 'target_gender')
    op.drop_column('brands', 'target_age_max')
    op.drop_column('brands', 'target_age_min')
