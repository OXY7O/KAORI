"""Mark original Report S3 reader generations as permanently read-only."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_report_retained_reader'
down_revision = '20261202_report_domain_policy'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('reports', sa.Column('storage_disconnect', sa.JSON(none_as_null=True), nullable=True))
    op.add_column(
        'report_storage_candidates',
        sa.Column('retained_read_only', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    reports = sa.table('reports', sa.column('storage_disconnect', sa.JSON()))
    if (
        op.get_bind()
        .execute(
            sa.select(reports.c.storage_disconnect)
            .where(
                reports.c.storage_disconnect.is_not(None),
            )
            .limit(1)
        )
        .first()
        is not None
    ):
        raise RuntimeError('Disconnected Report evidence requires explicit recovery before downgrade.')
    table = sa.table('report_storage_candidates', sa.column('retained_read_only', sa.Boolean()))
    if (
        op.get_bind()
        .execute(
            sa.select(table.c.retained_read_only)
            .where(
                table.c.retained_read_only.is_(True),
            )
            .limit(1)
        )
        .first()
        is not None
    ):
        raise RuntimeError('Historical reader custody requires explicit recovery before downgrade.')
    op.drop_column('report_storage_candidates', 'retained_read_only')
    op.drop_column('reports', 'storage_disconnect')
