"""Add non-destructive Report publication revision lineage."""

import sqlalchemy as sa
from alembic import op

revision = '20261203_report_revisions'
down_revision = '20261202_report_retained_reader'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('reports') as batch:
        batch.add_column(sa.Column('revision_series', sa.String(32), nullable=True))
        batch.add_column(sa.Column('revision_number', sa.Integer(), nullable=False, server_default='1'))
        batch.create_unique_constraint('uq_reports_revision_series_number', ['revision_series', 'revision_number'])
        batch.create_check_constraint('ck_reports_revision_number', 'revision_number >= 1')


def downgrade() -> None:
    reports = sa.table('reports', sa.column('revision_series', sa.String(32)))
    if (
        op.get_bind()
        .execute(sa.select(reports.c.revision_series).where(reports.c.revision_series.is_not(None)).limit(1))
        .first()
        is not None
    ):
        raise RuntimeError('Report publication revision lineage requires explicit preservation before downgrade.')
    with op.batch_alter_table('reports') as batch:
        batch.drop_constraint('ck_reports_revision_number', type_='check')
        batch.drop_constraint('uq_reports_revision_series_number', type_='unique')
        batch.drop_column('revision_number')
        batch.drop_column('revision_series')
