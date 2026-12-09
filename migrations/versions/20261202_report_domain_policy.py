"""Persist operator-owned report domain defaults without implicit adoption."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_report_domain_policy'
down_revision = '20261202_storage_active_receipt'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'report_domain_policy',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('schedule_timezone', sa.String(128), nullable=False),
        sa.Column('pdf_classification', sa.String(64), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_report_domain_policy_singleton'),
        sa.CheckConstraint('revision > 0', name='ck_report_domain_policy_revision'),
    )


def downgrade() -> None:
    table = sa.table('report_domain_policy', sa.column('id'))
    if op.get_bind().execute(sa.select(table.c.id).limit(1)).first() is not None:
        raise RuntimeError('Committed report policy requires explicit recovery before downgrade.')
    op.drop_table('report_domain_policy')
