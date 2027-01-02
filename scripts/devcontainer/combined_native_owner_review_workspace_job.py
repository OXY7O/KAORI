"""Fixed protected workspace read job for the installed native owner service.

Only public current deployment context and exact committed approval are
returned. No signer, provider/host access, App write or generic command.
The warmed process uses the same fixed request schema on every read.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import UTC, datetime

from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex, _scope

SCHEMA = 'kaori.automation.native_owner_review_workspace_read.v1'
LIMIT = 16384


def _deny():
    return ValueError('Protected native review workspace read refused')


def qualify_request(value):
    if (
        type(value) is not dict
        or set(value) != {'schema', 'operation', 'scope', 'offer_fingerprint'}
        or value['schema'] != SCHEMA
        or value['operation']
        not in (
            'deployment',
            'key-deployment',
            'approval',
            'key-approval',
            'key-approved-context',
            'legacy-approved-context',
            'dns-approved-context',
            'dns-base-context',
            'full-attachment-base-context',
            'full-artifact-offer',
            'full-artifact-approval',
            'full-artifact-status',
            'dns-input-offer',
            'dns-refresh-request',
            'dns-registration-offer',
        )
        or (
            value['offer_fingerprint'] is not None
            if value['operation']
            in (
                'deployment',
                'key-deployment',
                'dns-base-context',
                'full-attachment-base-context',
                'full-artifact-offer',
                'full-artifact-status',
            )
            else not _hex(value['offer_fingerprint'])
        )
    ):
        raise _deny()
    _scope(value['scope'])
    return value


def read(value, *, now):
    from app.access.scope_policy import lock_explicit_permissions
    from app.extensions.db import db
    from app.infrastructure_automation import managed_native_setup_review as review
    from app.infrastructure_automation.kubernetes.inventory_document import is_source_only_inventory_preparation
    from app.infrastructure_automation.remote_combined_technical_review_ui import read_combined_review_source
    from app.infrastructure_automation.security_review import begin_security_review_transaction
    from app.models.integration import IntegrationInstance
    from app.models.user import User

    scope = qualify_request(value)['scope']
    if value['operation'] == 'dns-registration-offer':
        from app.infrastructure_automation.managed_native_dns_policy_review import current_dns_offer_for_registration

        return current_dns_offer_for_registration(
            scope=scope, registration_fingerprint=value['offer_fingerprint'], now=now
        )
    if value['operation'] == 'dns-refresh-request':
        from app.infrastructure_automation.managed_native_dns_policy_review import current_dns_refresh_request

        return current_dns_refresh_request(scope=scope, prior_offer_fingerprint=value['offer_fingerprint'], now=now)
    if value['operation'] == 'dns-input-offer':
        from app.infrastructure_automation.managed_native_dns_policy_review import current_dns_input_offer

        return current_dns_input_offer(scope=scope, offer_fingerprint=value['offer_fingerprint'], now=now)
    if value['operation'] in ('full-artifact-offer', 'full-artifact-approval', 'full-artifact-status'):
        from app.infrastructure_automation import managed_native_full_artifact_review as artifact

        if value['operation'] == 'full-artifact-offer':
            return artifact.current_full_artifact_offer(scope=scope, now=now)
        if value['operation'] == 'full-artifact-status':
            return artifact.current_full_artifact_status(scope=scope, now=now)
        return artifact.current_full_artifact_approval(
            scope=scope, offer_fingerprint=value['offer_fingerprint'], now=now
        )
    if value['operation'] == 'full-attachment-base-context':
        from app.infrastructure_automation.managed_native_dns_policy_review import read_full_attachment_base_context

        return read_full_attachment_base_context(scope=scope, now=now)
    if value['operation'] == 'dns-base-context':
        from app.infrastructure_automation.managed_native_dns_policy_review import read_dns_base_context

        return read_dns_base_context(scope=scope, now=now)
    if value['operation'] == 'dns-approved-context':
        from app.infrastructure_automation.managed_native_dns_policy_review import current_dns_policy_approved_context

        current = current_dns_policy_approved_context(
            connection_id=scope['connection_id'], offer_fingerprint=value['offer_fingerprint'], now=now
        )
        return current if current is not None and current['approval']['scope'] == scope else None
    if value['operation'] == 'legacy-approved-context':
        from app.infrastructure_automation.managed_native_key_review import (
            current_existing_development_custody_approval,
        )

        current = current_existing_development_custody_approval(
            connection_id=scope['connection_id'], offer_fingerprint=value['offer_fingerprint'], now=now
        )
        return current if current is not None and current['approval']['scope'] == scope else None
    if value['operation'] == 'key-approved-context':
        from app.infrastructure_automation.managed_native_key_review import current_five_key_approved_context

        current = current_five_key_approved_context(
            connection_id=scope['connection_id'], offer_fingerprint=value['offer_fingerprint'], now=now
        )
        return current if current is not None and current['approval']['scope'] == scope else None
    if value['operation'] == 'key-approval':
        from app.infrastructure_automation.managed_native_key_review import current_five_key_approval

        current = current_five_key_approval(
            connection_id=scope['connection_id'], offer_fingerprint=value['offer_fingerprint'], now=now
        )
        return current if current is not None and current['scope'] == scope else None
    if value['operation'] == 'approval':
        current = review.current_owner_approval(
            connection_id=scope['connection_id'], offer_fingerprint=value['offer_fingerprint'], now=now
        )
        return current if current is not None and current['scope'] == scope else None
    try:
        begin_security_review_transaction()
        source = read_combined_review_source()
        deployment = review._deployment(now)
        if (
            source is None
            or source.fingerprint != scope['source_review_fingerprint']
            or source.execution_authorized is not False
            or source.mutation_authorized is not False
            or review._application_source() != scope['source']
            or deployment is None
            or deployment.transit.cluster_id != scope['cluster']
            or deployment.scope.provider_key != 'openbao'
        ):
            return None
        if value['operation'] == 'key-deployment':
            from app.infrastructure_automation.managed_native_key_review import lock_key_review_actor_permissions

            if not lock_key_review_actor_permissions(deployment.source_owner_id, deployment.checker_id):
                return None
            checker = db.session.get(User, deployment.checker_id, populate_existing=True, with_for_update={'of': User})
            review._access(checker)
        elif not lock_explicit_permissions(deployment.source_owner_id, review._REQUIRED):
            return None
        actor = db.session.get(User, deployment.source_owner_id, populate_existing=True, with_for_update={'of': User})
        review._access(actor)
        connection = db.session.get(
            IntegrationInstance, scope['connection_id'], populate_existing=True, with_for_update=True
        )
        if (
            connection is None
            or connection.id != scope['connection_id']
            or connection.environment != 'development'
            or not is_source_only_inventory_preparation(connection)
            or connection.metadata_json.get('execution_environment_digest') != scope['ee_digest']
            or review._deployment(now) != deployment
            or read_combined_review_source() != source
        ):
            return None
        return dict(
            deployment_ref=deployment.scope.deployment_ref,
            deployment_evidence_ref=deployment.evidence_ref,
            source_owner_id=deployment.source_owner_id,
            checker_id=deployment.checker_id,
            cluster_id=deployment.transit.cluster_id,
            expires_at=deployment.expires_at.isoformat(),
        )
    except Exception:
        return None
    finally:
        db.session.rollback()


def main():
    if (
        os.geteuid() != 1000
        or os.getenv('APP_ENV') != 'development'
        or os.getenv('KAORI_MANAGED_NATIVE_OWNER_REVIEW_JOB') != '1'
        or os.getenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW') != '1'
        or sys.stdin.isatty()
        or sys.stdout.isatty()
    ):
        raise _deny()
    from app import create_app
    from app.extensions.db import db

    app = create_app()
    timed = os.getenv('KAORI_MANAGED_NATIVE_OWNER_REVIEW_TIMED') == '1'
    end = time.monotonic() + (1800 if timed else 1200)
    first = None
    for _ in range(4096):
        raw = sys.stdin.buffer.readline(LIMIT + 1)
        if not raw:
            return
        if time.monotonic() >= end or len(raw) > LIMIT or not raw.endswith(b'\n'):
            raise _deny()
        value = json.loads(raw)
        if canonical(value) + b'\n' != raw:
            raise _deny()
        checked = qualify_request(value)
        if timed and checked['operation'] not in ('legacy-approved-context', 'key-deployment'):
            raise _deny()
        if first is None:
            first = checked['scope']
        elif first != checked['scope']:
            raise _deny()
        with app.app_context():
            try:
                result = read(checked, now=datetime.now(UTC))
            finally:
                db.session.rollback()
        response = canonical({'value': result}) + b'\n'
        if len(response) > LIMIT:
            raise _deny()
        sys.stdout.buffer.write(response)
        sys.stdout.buffer.flush()
    raise _deny()


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: protected native review workspace read refused') from None
