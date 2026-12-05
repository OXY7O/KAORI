"""Persist candidate-only destination authority separately from verification proof."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_storage_authority'
down_revision = '20261201_storage_revisions'
branch_labels = None
depends_on = None


def upgrade() -> None:
    for domain in ('report', 'archive'):
        op.add_column(
            f'{domain}_storage_candidates',
            sa.Column('approved_target_digest', sa.String(64), nullable=True),
        )


def downgrade() -> None:
    for domain in ('report', 'archive'):
        table = sa.table(f'{domain}_storage_candidates', sa.column('approved_target_digest'))
        if (
            op.get_bind()
            .execute(
                sa.select(table.c.approved_target_digest).where(table.c.approved_target_digest.is_not(None)).limit(1)
            )
            .first()
            is not None
        ):
            raise RuntimeError('Committed target authority requires an explicit recovery migration.')
    for domain in ('report', 'archive'):
        op.drop_column(f'{domain}_storage_candidates', 'approved_target_digest')
