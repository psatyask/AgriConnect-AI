"""knowledge_cards: reviewed short answers served before the passage search

Revision ID: 0009
Revises: 0008
"""
from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'knowledge_cards',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('chunk_id', sa.Integer(), sa.ForeignKey('knowledge_chunks.id', ondelete='SET NULL'), nullable=True, index=True),
        sa.Column('doc_id', sa.Integer(), sa.ForeignKey('knowledge_docs.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('page', sa.Integer(), nullable=False),
        sa.Column('question', sa.Text(), nullable=False),
        sa.Column('answer', sa.Text(), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, index=True),
        sa.Column('embedding', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('knowledge_cards')
