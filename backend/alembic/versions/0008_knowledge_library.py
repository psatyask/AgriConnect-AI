"""knowledge_docs and knowledge_chunks: the document library behind the knowledge agent

Revision ID: 0008
Revises: 0007
"""
from alembic import op
import sqlalchemy as sa

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'knowledge_docs',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False, unique=True),
        sa.Column('pages', sa.Integer(), nullable=False),
        sa.Column('ingested_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        'knowledge_chunks',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column('doc_id', sa.Integer(), sa.ForeignKey('knowledge_docs.id', ondelete='CASCADE'), nullable=False, index=True),
        sa.Column('page', sa.Integer(), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('embedding', sa.JSON(), nullable=True),
    )


def downgrade() -> None:
    op.drop_table('knowledge_chunks')
    op.drop_table('knowledge_docs')
