"""add interest flags and messages table

Revision ID: e4a1f6c2d9b3
Revises: b7e1d4f09a62
Create Date: 2026-12-28 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e4a1f6c2d9b3'
down_revision: Union[str, Sequence[str], None] = 'b7e1d4f09a62'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('matches', sa.Column('creator_interested', sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column('matches', sa.Column('brand_interested', sa.Boolean(), server_default=sa.false(), nullable=False))

    op.create_table(
        'messages',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('match_id', sa.UUID(), nullable=False),
        sa.Column('sender_type', sa.Enum('creator', 'brand', name='message_sender_type'), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['match_id'], ['matches.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_messages_match_id'), 'messages', ['match_id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f('ix_messages_match_id'), table_name='messages')
    op.drop_table('messages')
    op.execute('DROP TYPE IF EXISTS message_sender_type')
    op.drop_column('matches', 'brand_interested')
    op.drop_column('matches', 'creator_interested')
