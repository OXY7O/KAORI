"""Preserve immutable encrypted storage generations for cutover and rollback."""

import sqlalchemy as sa
from alembic import op

revision = '20261201_storage_revisions'
down_revision = '20261201_archive_s3_candidate'
branch_labels = None
depends_on = None


def upgrade() -> None:
    for domain in ('report', 'archive'):
        table = f'{domain}_storage_candidates'
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f'ck_{domain}_storage_candidate_singleton', type_='check')
            batch.create_unique_constraint(f'uq_{domain}_storage_candidate_revision', ['revision'])
            batch.add_column(sa.Column('verified_target_digest', sa.String(64), nullable=True))


def downgrade() -> None:
    # No silent loss of generations or proof when returning to singleton schema.
    for domain in ('report', 'archive'):
        table = sa.table(f'{domain}_storage_candidates', sa.column('id'), sa.column('verified_target_digest'))
        if (
            op.get_bind()
            .execute(
                sa.select(table.c.id)
                .where(sa.or_(table.c.id != 1, table.c.verified_target_digest.is_not(None)))
                .limit(1)
            )
            .first()
            is not None
        ):
            raise RuntimeError('Storage revision history requires explicit recovery migration.')
    for domain in ('report', 'archive'):
        with op.batch_alter_table(f'{domain}_storage_candidates') as batch:
            batch.drop_column('verified_target_digest')
            batch.drop_constraint(f'uq_{domain}_storage_candidate_revision', type_='unique')
            batch.create_check_constraint(f'ck_{domain}_storage_candidate_singleton', 'id = 1')
