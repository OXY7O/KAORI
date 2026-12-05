"""Persist public CA trust with the MinIO connection identity."""

import sqlalchemy as sa
from alembic import op

revision = '20261203_minio_instance_ca'
down_revision = '20261203_harbor_instance_ca'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('minio_instances', sa.Column('tls_ca_pem', sa.Text(), nullable=True))


def downgrade() -> None:
    minio = sa.table('minio_instances', sa.column('tls_ca_pem', sa.Text()))
    if (
        op.get_bind().execute(sa.select(minio.c.tls_ca_pem).where(minio.c.tls_ca_pem.is_not(None)).limit(1)).first()
        is not None
    ):
        raise RuntimeError('Persisted MinIO CA trust requires explicit preservation before downgrade.')
    op.drop_column('minio_instances', 'tls_ca_pem')
