"""Seed independent legacy authority without adopting or activating storage."""

from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = '20261202_storage_runtime'
down_revision = '20261202_storage_ca_custody'
branch_labels = None
depends_on = None


def upgrade() -> None:
    table = op.create_table(
        'storage_runtime_authority',
        sa.Column('domain', sa.String(16), primary_key=True),
        sa.Column('active_source', sa.String(16), nullable=False),
        sa.Column('active_backend', sa.String(16), nullable=True),
        sa.Column('active_revision', sa.String(32), nullable=True),
        sa.Column('epoch', sa.BigInteger(), nullable=False),
        sa.Column('phase', sa.String(16), nullable=False),
        sa.Column('transition_id', sa.String(32), nullable=True),
        sa.Column('requested_backend', sa.String(16), nullable=True),
        sa.Column('requested_revision', sa.String(32), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("domain IN ('report', 'archive')", name='ck_storage_runtime_domain'),
        sa.CheckConstraint("active_source IN ('legacy', 'committed')", name='ck_storage_runtime_source'),
        sa.CheckConstraint("phase IN ('idle', 'draining', 'failed')", name='ck_storage_runtime_phase'),
        sa.CheckConstraint('epoch >= 0', name='ck_storage_runtime_epoch'),
        sa.CheckConstraint(
            "(active_source = 'legacy' AND active_backend IS NULL AND active_revision IS NULL) OR "
            "(active_source = 'committed' AND active_backend IS NOT NULL AND ((active_backend = "
            "'local' AND active_revision IS NULL) OR (active_backend = 's3' AND active_revision IS "
            'NOT NULL)))',
            name='ck_storage_runtime_active',
        ),
        sa.CheckConstraint(
            "(phase = 'idle' AND transition_id IS NULL AND requested_backend IS NULL AND "
            "requested_revision IS NULL) OR (phase IN ('draining', 'failed') AND transition_id IS "
            "NOT NULL AND requested_backend IS NOT NULL AND ((requested_backend = 'local' AND "
            "requested_revision IS NULL) OR (requested_backend = 's3' AND requested_revision IS "
            'NOT NULL)))',
            name='ck_storage_runtime_pending',
        ),
    )
    op.bulk_insert(
        table,
        [
            {'domain': domain, 'active_source': 'legacy', 'epoch': 0, 'phase': 'idle', 'updated_at': datetime.now(UTC)}
            for domain in ('report', 'archive')
        ],
    )


def downgrade() -> None:
    table = sa.table(
        'storage_runtime_authority',
        sa.column('active_source'),
        sa.column('phase'),
        sa.column('epoch'),
    )
    if (
        op.get_bind()
        .execute(
            sa.select(table.c.epoch)
            .where(
                sa.or_(table.c.active_source != 'legacy', table.c.phase != 'idle', table.c.epoch != 0),
            )
            .limit(1)
        )
        .first()
        is not None
    ):
        raise RuntimeError('Storage runtime transition history requires an explicit recovery migration.')
    op.drop_table('storage_runtime_authority')
