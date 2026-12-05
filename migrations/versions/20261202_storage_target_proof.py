"""Persist requested-target readiness separately from active runtime evidence."""

import sqlalchemy as sa
from alembic import op

revision = '20261202_storage_target_proof'
down_revision = '20261202_storage_bindings'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'storage_runtime_authority',
        sa.Column(
            'target_readiness',
            sa.JSON(none_as_null=True),
            nullable=True,
        ),
    )


def downgrade() -> None:
    table = sa.table('storage_runtime_authority', sa.column('target_readiness'))
    if (
        op.get_bind()
        .execute(
            sa.select(table.c.target_readiness)
            .where(
                table.c.target_readiness.is_not(None),
            )
            .limit(1)
        )
        .first()
        is not None
    ):
        raise RuntimeError('Pending storage target proof requires explicit recovery.')
    op.drop_column('storage_runtime_authority', 'target_readiness')
