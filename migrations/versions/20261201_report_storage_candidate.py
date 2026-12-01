"""Add inactive encrypted Report S3 configuration (#5532)."""

import sqlalchemy as sa
from alembic import op

revision = '20261201_report_storage_candidate'
down_revision = '20261201_idp_service_credential'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'report_storage_candidates',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('revision', sa.String(32), nullable=False),
        sa.Column('endpoint_url', sa.String(500), nullable=False),
        sa.Column('bucket', sa.String(255), nullable=False),
        sa.Column('region', sa.String(80), nullable=False),
        sa.Column('prefix', sa.String(500), nullable=False),
        sa.Column('force_path_style', sa.Boolean(), nullable=False),
        sa.Column('access_key_id', sa.Text(), nullable=False),
        sa.Column('secret_access_key', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_report_storage_candidate_singleton'),
    )


def downgrade() -> None:
    table = sa.table('report_storage_candidates', sa.column('id', sa.Integer()))
    if op.get_bind().execute(sa.select(table.c.id).limit(1)).first() is not None:
        raise RuntimeError('Remove the inactive candidate through an approved recovery migration first.')
    op.drop_table('report_storage_candidates')
