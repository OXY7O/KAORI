"""Persist explicit independent integration origin decisions (#5948)."""

import sqlalchemy as sa
from alembic import op

revision = '20261203_integration_origins'
down_revision = '20261203_openbao_instance_ca'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'integration_origin_approvals',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('provider_key', sa.String(80), nullable=False),
        sa.Column('origin', sa.String(500), nullable=False),
        sa.Column('approved', sa.Boolean(), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('actor_id', sa.Integer(), nullable=False),
        sa.Column('evidence_reference', sa.String(500), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('provider_key', 'origin', name='uq_integration_origin_provider'),
        sa.CheckConstraint("provider_key IN ('harbor', 'vault', 'openbao')", name='ck_integration_origin_provider'),
        sa.CheckConstraint('revision >= 1', name='ck_integration_origin_revision'),
    )


def downgrade() -> None:
    approvals = sa.table('integration_origin_approvals', sa.column('id', sa.Integer()))
    if op.get_bind().execute(sa.select(approvals.c.id).limit(1)).first() is not None:
        raise RuntimeError('Preserve origin decisions before downgrade.')
    op.drop_table('integration_origin_approvals')
