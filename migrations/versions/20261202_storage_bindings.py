"""Persist qualified Local profiles and non-secret artifact reader bindings."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_storage_bindings'
down_revision = '20261202_storage_runtime'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'storage_local_profiles',
        sa.Column('domain', sa.String(16), primary_key=True),
        sa.Column('revision', sa.String(32), nullable=False),
        sa.Column('root_dir', sa.String(1024), nullable=False),
        sa.Column('verified_digest', sa.String(64), nullable=False),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("domain IN ('report', 'archive')", name='ck_storage_local_domain'),
        sa.UniqueConstraint('revision', name='uq_storage_local_revision'),
    )
    for name in ('reports', 'archive_artifacts'):
        op.add_column(name, sa.Column('storage_binding', sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    connection = op.get_bind()
    profiles = sa.table('storage_local_profiles', sa.column('domain'))
    if connection.execute(sa.select(profiles.c.domain).limit(1)).first() is not None:
        raise RuntimeError('Qualified Local profiles require an explicit recovery migration.')
    for name in ('reports', 'archive_artifacts'):
        table = sa.table(name, sa.column('storage_binding'))
        if (
            connection.execute(
                sa.select(table.c.storage_binding)
                .where(
                    table.c.storage_binding.is_not(None),
                )
                .limit(1)
            ).first()
            is not None
        ):
            raise RuntimeError('Committed artifact bindings require an explicit recovery migration.')
    for name in ('reports', 'archive_artifacts'):
        op.drop_column(name, 'storage_binding')
    op.drop_table('storage_local_profiles')
