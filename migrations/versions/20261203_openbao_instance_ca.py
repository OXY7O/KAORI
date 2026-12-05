"""Persist external OpenBao CA; keep bundled CA installer-owned."""

import sqlalchemy as sa
from alembic import op

revision = '20261203_openbao_instance_ca'
down_revision = '20261203_vault_instance_ca'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('openbao_instances') as batch:
        batch.add_column(sa.Column('tls_ca_pem', sa.Text(), nullable=True))
        batch.create_check_constraint('ck_openbao_internal_ca_owner', "ownership = 'external' OR tls_ca_pem IS NULL")


def downgrade() -> None:
    bao = sa.table('openbao_instances', sa.column('tls_ca_pem', sa.Text()))
    if (
        op.get_bind().execute(sa.select(bao.c.tls_ca_pem).where(bao.c.tls_ca_pem.is_not(None)).limit(1)).first()
        is not None
    ):
        raise RuntimeError('Persisted external OpenBao CA requires explicit preservation before downgrade.')
    with op.batch_alter_table('openbao_instances') as batch:
        batch.drop_constraint('ck_openbao_internal_ca_owner', type_='check')
        batch.drop_column('tls_ca_pem')
