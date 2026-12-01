"""Independent canonical registration handover (#5605 / #5690).

Review candidate only. Caller is the isolated lifecycle operator, with
admitted workload keys, private receipt root, exact provider enrollment,
and lifecycle writer exclusion. Never called by the application runtime.
"""

from __future__ import annotations

import hmac
import os
import secrets
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    _registered,
    _verify_registration_policy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    expiry_state,
    observe_runtime_expiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_registration import (
    read_registration_delivery,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    plan_development_rotation,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_native_successor import (
    NativeRuntimeIssuer,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    _json,
    _private_directory,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_operator_token,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.service import (
    connection_values,
    internal_provider_enabled,
    verify_connection,
)
from app.platform_operations.notifications.service import stage_operational_activity


@dataclass(frozen=True, slots=True)
class RegistrationHandover:
    provider_id: int
    delivery_ref: str


def _deny() -> ValueError:
    return ValueError('Registration handover unqualified; reconcile pending custody before any retry.')


def rotate_workload_registration(
    *,
    root: Path,
    cluster_id: str,
    provider_id: int,
    prior_ref: str,
    prior_accessor: str,
    execution_budget: timedelta,
) -> RegistrationHandover | None:
    """Replace the existing encrypted row after exact independent native proof.

    A not-due generation is left unchanged. An unknown/expired generation,
    ambiguous issue/commit or retained pending slot blocks ordinary rotation.
    The private accessor receipt is persisted before commit; the SecretID
    is never written to a host file. A successful handover does not retire
    its predecessor: independent reconciliation/retirement owns that boundary.
    """
    root_fd = None
    pending_fd = None
    try:
        if not internal_provider_enabled() or not root.is_absolute():
            raise _deny()
        root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(root_fd)
        # Check pending even when the current generation is not due. A
        # retained intent is reconciliation work, not a healthy idle cycle.
        try:
            os.stat('registration.pending', dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise _deny()

        from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_retirement import (
            read_active_registration,
        )

        active = read_active_registration(root_fd, cluster_id=cluster_id, provider_id=provider_id)
        if active['delivery_ref'] != prior_ref or active['accessor'] != prior_accessor:
            raise _deny()
        inspection_token = acquire_operator_token(authority='inspection', cluster_id=cluster_id)
        prior = read_registration_delivery(
            cluster_id=cluster_id, provider_id=provider_id, expected_ref=prior_ref,
            receipt_ref=prior_ref, accessor=prior_accessor,
        )
        observation = observe_runtime_expiry(
            scope='registration', cluster_id=cluster_id, delivery_ref=prior_ref,
            secret_id=prior.secret_id, token=inspection_token, expected_accessor=prior_accessor,
        )
        plan = plan_development_rotation(
            (ConsumerExpiry('registration', 'registration', cluster_id, prior_ref, observation),),
            scope='registration', cluster_id=cluster_id, expected={'registration': prior_ref},
            now=datetime.now(UTC), execution_budget=execution_budget,
        )
        if plan.mode == 'not_due':
            db.session.rollback()
            return None
        if plan.mode != 'overlap_candidate':
            raise _deny()
        row = _registered(cluster_id, lock=True)
        if row is None or row.integration_instance_id != provider_id or not hmac.compare_digest(
            row.secret_id, prior.secret_id,
        ):
            raise _deny()
        previous = connection_values(row)
        issuer = NativeRuntimeIssuer(
            scope='registration', cluster_id=cluster_id,
            issuer_token=acquire_operator_token(authority='registration', cluster_id=cluster_id),
            inspection_token=inspection_token,
        )
        # Exclusive pending slot is durable before the single native request.
        os.mkdir('registration.pending', mode=0o700, dir_fd=root_fd)
        os.fsync(root_fd)
        pending_fd = os.open(
            'registration.pending', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd,
        )
        _private_directory(pending_fd)
        successor_ref = secrets.token_hex(32)
        _json(pending_fd, 'intent.json', {
            'scope': 'registration', 'cluster_id': cluster_id, 'provider_id': provider_id,
            'prior_ref': prior_ref, 'prior_accessor': prior_accessor, 'successor_ref': successor_ref,
        })
        successor = issuer.issue('registration', successor_ref)
        if hmac.compare_digest(successor.secret_id, prior.secret_id) or hmac.compare_digest(
            successor.accessor, prior_accessor,
        ):
            raise _deny()
        _json(pending_fd, 'issued.json', {
            'delivery_ref': successor_ref, 'accessor': successor.accessor,
        })
        verified = issuer.verify('registration', successor_ref, successor)
        now = datetime.now(UTC)
        if (
            expiry_state(
                verified, scope='registration', cluster_id=cluster_id, delivery_ref=successor_ref, now=now,
            ) != 'healthy'
            or verified.expires_at - now < timedelta(hours=23)
            or observation.expires_at - now < timedelta(hours=6)
        ):
            raise _deny()
        updated = replace(previous, secret_id=successor.secret_id)
        _verify_registration_policy(updated)
        verify_connection(updated)
        if observation.expires_at - datetime.now(UTC) < timedelta(hours=6):
            raise _deny()
        _json(pending_fd, 'commit-intent.json', {
            'delivery_ref': successor_ref, 'expires_at': verified.expires_at.isoformat(),
        })
        row.secret_id = successor.secret_id
        row.integration_instance.last_checked_at = datetime.now(UTC)
        stage_operational_activity(
            user_id=None,
            event_type='openbao_registration_secret_rotated',
            status='success',
            title='OpenBao registration credential replaced',
            message='Scoped successor verified before canonical handover.',
            metadata={
                'integration_instance_id': provider_id, 'provider': 'openbao', 'ownership': 'internal',
                'cluster_id': cluster_id, 'delivery_ref': successor_ref,
            },
            delivery_policy='audit_only',
        )
        # On any ambiguous acknowledgement, preserve both accessors and
        # never revoke or issue again without reconciliation.
        db.session.commit()
        committed = read_registration_delivery(
            cluster_id=cluster_id, provider_id=provider_id, expected_ref=successor_ref,
            receipt_ref=successor_ref, accessor=successor.accessor,
        )
        if not hmac.compare_digest(committed.secret_id, successor.secret_id):
            raise _deny()
        issuer.verify('registration', successor_ref, successor)
        db.session.rollback()
        _json(pending_fd, 'committed.json', {'delivery_ref': successor_ref})
        return RegistrationHandover(provider_id, successor_ref)
    except Exception:
        try:
            db.session.rollback()
        except Exception:
            pass
        raise _deny() from None
    finally:
        if pending_fd is not None:
            os.close(pending_fd)
        if root_fd is not None:
            os.close(root_fd)
