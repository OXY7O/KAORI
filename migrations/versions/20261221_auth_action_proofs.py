"""Store single-use Authentication action proof metadata (#6463)."""

import sqlalchemy as sa
from alembic import op

revision = '20261221_auth_action_proofs'
down_revision = '20261203_integration_origins'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'authentication_action_proofs',
        sa.Column('token_digest', sa.String(64), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('session_generation', sa.BigInteger(), nullable=False),
        sa.Column('purpose', sa.String(48), nullable=False),
        sa.Column('intent_digest', sa.String(64), nullable=False),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('consumed_at', sa.DateTime(timezone=True)),
        sa.Column('cancelled_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint('expires_at > issued_at', name='ck_auth_action_proofs_lifetime'),
        sa.CheckConstraint(
            'consumed_at IS NULL OR cancelled_at IS NULL', name='ck_auth_action_proofs_one_terminal_state',
        ),
    )
    op.create_index('ix_auth_action_proofs_expires_at', 'authentication_action_proofs', ['expires_at'])
    op.create_index('ix_authentication_action_proofs_user_id', 'authentication_action_proofs', ['user_id'])


def downgrade():
    op.drop_table('authentication_action_proofs')
