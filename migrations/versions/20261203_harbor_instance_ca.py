"""Persist public CA trust with the Harbor connection identity."""

import sqlalchemy as sa
from alembic import op

revision = '20261203_harbor_instance_ca'
down_revision = '20261203_report_revisions'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('harbor_instances', sa.Column('tls_ca_pem', sa.Text(), nullable=True))


def downgrade() -> None:
    harbor = sa.table('harbor_instances', sa.column('tls_ca_pem', sa.Text()))
    if (
        op.get_bind().execute(sa.select(harbor.c.tls_ca_pem).where(harbor.c.tls_ca_pem.is_not(None)).limit(1)).first()
        is not None
    ):
        raise RuntimeError('Persisted Harbor CA trust requires explicit preservation before downgrade.')
    op.drop_column('harbor_instances', 'tls_ca_pem')
