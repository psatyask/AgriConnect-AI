"""assistant_actions: drafts the assistant prepared that wait for the user's approval

Revision ID: 0010
Revises: 0009
"""
from alembic import op
import sqlalchemy as sa

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'assistant_actions',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('session_id', sa.Integer(), sa.ForeignKey('assistant_sessions.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('message_id', sa.Integer(), sa.ForeignKey('assistant_messages.id', ondelete='SET NULL'), nullable=True, index=True),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('kind', sa.String(30), nullable=False),
        sa.Column('draft', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, index=True),
        sa.Column('result_id', sa.String(40), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table('assistant_actions')
