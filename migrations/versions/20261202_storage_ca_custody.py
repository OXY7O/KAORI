"""Retain exact public CA material with approved storage candidate revisions."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_storage_ca_custody'
down_revision = '20261202_storage_authority'
branch_labels = None
depends_on = None


def upgrade() -> None:
    for domain in ('report', 'archive'):
        op.add_column(
            f'{domain}_storage_candidates',
            sa.Column('approved_ca_bundle', sa.LargeBinary(), nullable=True),
        )


def downgrade() -> None:
    for domain in ('report', 'archive'):
        table = sa.table(f'{domain}_storage_candidates', sa.column('approved_ca_bundle'))
        if (
            op.get_bind()
            .execute(sa.select(table.c.approved_ca_bundle).where(table.c.approved_ca_bundle.is_not(None)).limit(1))
            .first()
            is not None
        ):
            raise RuntimeError('Committed CA custody requires an explicit recovery migration.')
    for domain in ('report', 'archive'):
        op.drop_column(f'{domain}_storage_candidates', 'approved_ca_bundle')
