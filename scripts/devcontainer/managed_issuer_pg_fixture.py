"""Synthetic disposable PostgreSQL + actual native provider lifecycle qualification."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet
from flask import Flask
from sqlalchemy import text

from app.access.scope_policy import CredentialIssuerScope
from app.extensions.db import db
from app.models.audit import AuditEvent
from app.models.integration import IntegrationInstance
from app.models.openbao import OpenBaoInstance
from app.models.rbac import Permission, RolePermission
from app.models.user import User
from app.secrets_pki import issuer_lifecycle
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from scripts.devcontainer.issuer_custody import prepare_pending_bundle

DSN = 'postgresql://postgres:fixture-only@postgres:5432/issuer_fixture'


def main():
    mode, pin = sys.argv[1], json.loads(sys.argv[2])
    assert os.environ.get('APP_ENV') == 'development'
    assert mode in ('request', 'observe', 'approve')
    os.environ.update(
        {
            'KAORI_DEV_VSCODE_NATIVE': '1',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER': 'openbao',
            'KAORI_INTERNAL_SECRET_STORE_ENDPOINT': 'https://secret-store:8200',
        }
    )
    app = Flask(__name__)
    app.config.update(
        APP_ENV='development',
        TESTING=True,
        SQLALCHEMY_DATABASE_URI=DSN,
        INTEGRATION_CREDENTIAL_KEY=Fernet.generate_key().decode(),
        SECRET_KEY='fixture-only',
        SQLALCHEMY_ENGINE_OPTIONS={'isolation_level': 'READ COMMITTED', 'connect_args': {'connect_timeout': 5}},
    )
    db.init_app(app)
    target = pin['bundle']['possession']['target']
    scope = CredentialIssuerScope(
        target['integration_instance_id'],
        target['provider_key'],
        target['provider_namespace'],
        target['mount'],
        target['deployment_ref'],
    )
    with app.app_context():
        for _ in range(30):
            try:
                with db.engine.connect() as conn:
                    assert conn.scalar(text('SELECT current_database()')) == 'issuer_fixture'
                break
            except Exception:
                time.sleep(1)
        else:
            raise RuntimeError('Fixture database unavailable.')
        if mode == 'request':
            # Reuse the existing isolated PG fixture schema; no application or
            # authority mutation is mocked. Only the earlier setup review is seeded.
            spec = importlib.util.spec_from_file_location(
                'issuer_fixture_setup', '/candidate/tests/integrations/test_issuer_lifecycle_postgresql_5245.py'
            )
            fixture = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(fixture)
            fixture._setup(db.engine)
            AuditEvent.__table__.create(db.engine)
            with db.engine.begin() as conn:
                conn.execute(
                    OpenBaoInstance.__table__.update().values(
                        ownership='internal',
                        internal_slot='bundled',
                        endpoint='https://secret-store:8200',
                        cluster_id=pin['cluster'],
                        tls_ca_pem=None,
                    )
                )
                conn.execute(User.__table__.update().where(User.id == 2).values(is_super_admin=True))
                conn.execute(
                    Permission.__table__.insert().values(
                        id=7, key='integrations.manage', module='integrations', action='manage'
                    )
                )
                conn.execute(RolePermission.__table__.insert().values(role_id=1, permission_id=7))
                conn.execute(
                    IntegrationInstance.__table__.insert().values(
                        id=2,
                        integration_type='configuration_automation',
                        provider_key='ansible',
                        adapter_key='ansible',
                        environment='development',
                        name='fixture-ansible',
                        lifecycle_status='active',
                    )
                )
            authority = resolve_deployment_authority(scope, now=datetime.now(UTC))
            assert authority is not None
            # The explicit fixture-only prerequisite models a completed setup review.
            from app.infrastructure_automation.issuer_setup_review import _ACTIONS, _TARGET, _actor_snapshot

            owner, checker = db.session.get(User, 1), db.session.get(User, 2)
            record = AuditEvent(
                action=_ACTIONS['verified'],
                target_type=_TARGET,
                target_id=f'2:{scope.deployment_ref}',
                summary='Synthetic fixture setup review',
                metadata_json={
                    'state': 'verified',
                    'request_id': 'fixture-setup',
                    'requester_id': 1,
                    'reviewer_id': 2,
                    'requester_access': _actor_snapshot(owner),
                    'reviewer_access': _actor_snapshot(checker),
                    'request_audit_id': 1,
                    'deployment_evidence_ref': authority.evidence_ref,
                },
            )
            db.session.add(record)
            db.session.commit()
            db.session.remove()
            for actor, permission in (
                (1, issuer_lifecycle._REQUEST),
                (2, issuer_lifecycle._APPROVE),
                (2, issuer_lifecycle._REVOKE),
            ):
                fixture._grant((app, db.engine, scope, {}), actor, permission)
            issued = issuer_lifecycle.request_issuer_enrollment(
                actor_id=1,
                intent=issuer_lifecycle.IssuerEnrollmentIntent(scope, 0, datetime.now(UTC) + timedelta(minutes=5)),
                inspection_token='',
                local_preparation=True,
                use_managed_inspection=True,
            )
            bundle = prepare_pending_bundle(2, allow_empty=True)
            assert bundle['possession']['challenge_sha256'] == issued.challenge_sha256
            print(json.dumps(bundle))
        elif mode == 'observe':
            print(json.dumps(prepare_pending_bundle(2, allow_empty=True)))
        else:
            bundle = prepare_pending_bundle(2, allow_empty=True)
            assert bundle == pin['bundle']
            db.session.remove()
            # use the canonical draft revision from the committed initial request
            intent = issuer_lifecycle.IssuerApprovalIntent(scope, bundle['possession']['challenge_sha256'], 1, '')
            args = dict(
                actor_id=2,
                intent=intent,
                inspection_token='',
                local_preparation=True,
                use_managed_inspection=True,
                use_delivered_possession=True,
            )
            assert issuer_lifecycle.approve_issuer_enrollment(**args) == 2
            try:
                issuer_lifecycle.approve_issuer_enrollment(**args)
            except issuer_lifecycle.IssuerLifecycleDenied:
                pass
            else:
                raise RuntimeError('Replay accepted.')
            assert prepare_pending_bundle(2, allow_empty=True) is None
            print('MANAGED_POSTGRES_CHECKER_COMMIT_AND_REPLAY_REFUSAL=PASS')


if __name__ == '__main__':
    main()
