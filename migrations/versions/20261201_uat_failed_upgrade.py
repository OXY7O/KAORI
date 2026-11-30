"""Disposable failed-upgrade qualification fixture (#5661); never merge."""

import sqlalchemy as sa
from alembic import op

revision = '20261201_uat_failed_upgrade'
down_revision = '20261129_initial_admin_password'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'uat_failed_upgrade_probe',
        sa.Column('id', sa.Integer(), primary_key=True),
    )
    print('UAT_FAILED_UPGRADE_5661_INTENTIONAL', flush=True)
    raise RuntimeError('UAT_FAILED_UPGRADE_5661_INTENTIONAL')


def downgrade() -> None:
    op.drop_table('uat_failed_upgrade_probe')
