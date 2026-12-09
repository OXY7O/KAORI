"""Add encrypted identity-provider service credential persistence (#5611)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261201_idp_service_credential'
down_revision = '20261129_initial_admin_password'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('identity_providers', sa.Column('service_credential', sa.Text(), nullable=True))


def downgrade() -> None:
    # Old code cannot resolve a database-owned credential. Never discard it
    # silently or permit a legacy source to take over.
    providers = sa.table(
        'identity_providers',
        sa.column('service_credential', sa.Text()),
        sa.column('configuration_json', sa.JSON()),
    )
    selected = (
        sa.select(sa.literal(1))
        .select_from(providers)
        .where(
            sa.or_(
                providers.c.service_credential.is_not(None),
                providers.c.configuration_json['credential_source'].as_string() == 'database',
            )
        )
        .limit(1)
    )
    if op.get_bind().execute(selected).first() is not None:
        raise RuntimeError('Database-owned identity provider credentials require an explicit recovery migration.')
    op.drop_column('identity_providers', 'service_credential')
