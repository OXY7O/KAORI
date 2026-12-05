"""Persist exact selected storage receipt independently of pending proof."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_storage_active_receipt'
down_revision = '20261202_storage_target_proof'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('storage_runtime_authority', sa.Column('active_receipt', sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    table = sa.table('storage_runtime_authority', sa.column('active_receipt'), sa.column('active_source'))
    if (
        op.get_bind()
        .execute(
            sa.select(table.c.active_source)
            .where(
                sa.or_(
                    table.c.active_receipt.is_not(None),
                    table.c.active_source != 'legacy',
                )
            )
            .limit(1)
        )
        .first()
        is not None
    ):
        raise RuntimeError('Committed storage authority requires explicit recovery before downgrade.')
    op.drop_column('storage_runtime_authority', 'active_receipt')
