"""Disposable native upgrade/rollback UAT fixture (#5661); never promote."""

import sqlalchemy as sa
from alembic import op

revision = '20261130_uat_upgrade_probe'
down_revision = '20261129_initial_admin_password'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'uat_upgrade_probe',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('marker', sa.String(64), nullable=False),
    )
    probe = sa.table('uat_upgrade_probe', sa.column('id', sa.Integer()), sa.column('marker', sa.String()))
    op.bulk_insert(probe, [{'id': 1, 'marker': 'native-upgrade-5661'}])


def downgrade() -> None:
    op.drop_table('uat_upgrade_probe')
