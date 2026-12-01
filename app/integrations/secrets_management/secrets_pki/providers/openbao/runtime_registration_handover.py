"""Independent canonical registration enrollment, handover and cycle (#5605 / #5690).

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
from typing import Any

from app.extensions.db import db
from app.integrations.secrets_management.secrets_pki.providers.openbao.bootstrap import (
    REGISTRATION_MOUNT,
    _data,
    _plan,
    _policy,
    _policy_matches,
    _registered,
    _transport,
    _verify_registration_policy,
    _write,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    ExpiryState,
    _POLICY,
    _ROLE_PATHS,
    _printable,
    expiry_state,
    observe_runtime_expiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_registration_retirement import (
    _native_role,
    _optional,
    _read,
    _receipt,
    candidate_retirement_policy,
    finalize_registration_rotation,
    read_active_registration,
    read_registration_delivery,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    candidate_issuer_policy,
    inspect_issuer_candidate,
    plan_development_rotation,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_native_successor import (
    NativeRuntimeIssuer,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    CycleResult,
    _exists,
    _json,
    _open_root,
    _private_directory,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_operator_token,
    candidate_workload_enrollment,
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
    qualification_rotate: bool = False,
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
        if plan.mode == 'not_due' and not qualification_rotate:
            db.session.rollback()
            return None
        # Explicit isolated qualification may replace a healthy generation early.
        # It never overrides unknown/expired/insufficient overlap evidence.
        if plan.mode not in ('overlap_candidate', 'not_due'):
            raise _deny()
        if qualification_rotate and (
            os.getenv('KAORI_REGISTRATION_WORKLOAD_CANDIDATE') != 'true'
            or not os.getenv('KAORI_DEV_SESSION_NAMESPACE', '').startswith('kaori-dev-fresh-')
        ):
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


_AUTHORITIES = ('registration', 'registration-retirement', 'inspection')


def _enrollment_denied() -> ValueError:
    return ValueError('Registration workload enrollment unqualified; inspect isolated target without replay.')


def _matches(actual: dict[str, Any] | None, expected: dict[str, object]) -> bool:
    return actual is not None and all(actual.get(key) == value for key, value in expected.items())


def _policies() -> dict[str, str]:
    return dict((
        candidate_issuer_policy('registration'),
        candidate_retirement_policy('registration'),
        (_POLICY, _policy(
            ('auth/token/lookup-self', ('read',)),
            *((f'auth/{role}/secret-id/lookup', ('update',)) for role in _ROLE_PATHS.values()),
        )),
    ))


def enroll_registration(*, root: Path, cluster_id: str, token: str) -> int:
    """Create missing exact enrollment objects or compare existing complete objects.

    Run only inside an explicitly confirmed disposable native setup operator
    job with separately generated keys and existing lifecycle exclusion.
    A partial enrollment or conflicting object blocks; never repair by update.
    Initial receipt is bound to the actual canonical row via native lookup.
    """
    fd = None
    try:
        if not root.is_absolute() or root.resolve(strict=True) != root:
            raise _enrollment_denied()
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        _private_directory(fd)
        if _optional(fd, 'registration.active.json') is not None:
            raise _enrollment_denied()
        try:
            os.stat('registration.pending', dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise _enrollment_denied()
        transport = _transport(cluster_id)
        authority = _data(transport, token, '/v1/auth/token/lookup-self')
        if authority is None or authority.get('policies') != ['root'] or _plan(transport, token):
            raise _enrollment_denied()
        row = _registered(cluster_id, lock=True)
        if row is None or row.auth_mount != REGISTRATION_MOUNT:
            raise _enrollment_denied()
        values = connection_values(row)
        _verify_registration_policy(values)
        verify_connection(values)
        provider_id = row.integration_instance_id

        enrollments = [candidate_workload_enrollment(authority=name, cluster_id=cluster_id)
                       for name in _AUTHORITIES]
        public_keys: set[str] = set()
        for entry in enrollments:
            keys = entry.config.get('jwt_validation_pubkeys')
            if not isinstance(keys, list) or len(keys) != 1 or not isinstance(keys[0], str):
                raise _enrollment_denied()
            public_keys.add(keys[0])
        if len(public_keys) != len(enrollments):
            raise _enrollment_denied()
        mounts = _data(transport, token, '/v1/sys/auth')
        if mounts is None:
            raise _enrollment_denied()
        pending: list[tuple[str, dict[str, Any]]] = []
        policies = _policies()
        for name, policy in policies.items():
            path = '/v1/sys/policies/acl/' + name
            data = _data(transport, token, path)
            if data is None:
                pending.append((path, {'policy': policy}))
            elif not _policy_matches(data, policy):
                raise _enrollment_denied()
        for entry in enrollments:
            base = '/v1/auth/' + entry.mount
            mount = mounts.get(entry.mount + '/')
            if mount is None:
                pending.extend([
                    ('/v1/sys/auth/' + entry.mount, {'type': 'jwt'}),
                    (base + '/config', entry.config),
                    (base + '/role/operator', entry.role_config),
                ])
            else:
                if mount.get('type') != 'jwt':
                    raise _enrollment_denied()
                if not _matches(_data(transport, token, base + '/config'), entry.config):
                    raise _enrollment_denied()
                if not _matches(_data(transport, token, base + '/role/operator'), entry.role_config):
                    raise _enrollment_denied()
        # Preflight all existing objects before creating any missing object.
        for path, payload in pending:
            _write(transport, token, path, payload)
        for name, policy in policies.items():
            actual = _data(transport, token, '/v1/sys/policies/acl/' + name)
            if actual is None or not _policy_matches(actual, policy):
                raise _enrollment_denied()
        for entry in enrollments:
            base = '/v1/auth/' + entry.mount
            config = _data(transport, token, base + '/config')
            role = _data(transport, token, base + '/role/operator')
            if not _matches(config, entry.config) or not _matches(role, entry.role_config):
                raise _enrollment_denied()
            if config is None or role is None:
                raise _enrollment_denied()
            if any(config.get(key) not in (None, '', [], {}) for key in (
                'oidc_discovery_url', 'jwks_url', 'jwks_pairs', 'default_role', 'provider_config',
            )) or any(role.get(key) not in (None, '', [], {}) for key in (
                'groups_claim', 'claim_mappings', 'cel_program', 'token_bound_cidrs',
            )):
                raise _enrollment_denied()
            code, response = transport._request(base + '/role', method='LIST', token=token)
            if code != 200 or response.get('data', {}).get('keys') != ['operator']:
                raise _enrollment_denied()
        issuer = acquire_operator_token(authority='registration', cluster_id=cluster_id)
        inspect_issuer_candidate(scope='registration', cluster_id=cluster_id, token=issuer)
        retirement = acquire_operator_token(authority='registration-retirement', cluster_id=cluster_id)
        _native_role(transport, cluster_id=cluster_id, token=retirement)
        inspection = acquire_operator_token(authority='inspection', cluster_id=cluster_id)
        code, response = transport._request(
            '/v1/auth/' + _ROLE_PATHS['registration'] + '/secret-id/lookup',
            method='POST', token=inspection, payload={'secret_id': values.secret_id},
        )
        actual = response.get('data')
        accessor = actual.get('secret_id_accessor') if isinstance(actual, dict) else None
        if code != 200 or not _printable(accessor):
            raise _enrollment_denied()
        ref = secrets.token_hex(32)
        observation = observe_runtime_expiry(
            scope='registration', cluster_id=cluster_id, delivery_ref=ref,
            secret_id=values.secret_id, expected_accessor=accessor, token=inspection,
        )
        if expiry_state(
            observation, scope='registration', cluster_id=cluster_id, delivery_ref=ref, now=datetime.now(UTC),
        ) != 'healthy':
            raise _enrollment_denied()
        _json(fd, 'registration.active.json', _receipt(cluster_id, provider_id, ref, accessor))
        return provider_id
    except Exception:
        raise _enrollment_denied() from None
    finally:
        try:
            db.session.rollback()
        finally:
            if fd is not None:
                os.close(fd)


def registration_cycle(
    *, root: Path, cluster_id: str, provider_id: int, execution_budget: timedelta,
    qualification_rotate: bool = False,
) -> CycleResult:
    """Connect canonical handover and finalization without issuing twice.

    A retained pending slot ALWAYS has precedence over a new issue request.
    A complete commit can be reconciled on the following invocation; an
    incomplete or unprovable commit stays blocked. No sleep or manual
    token prompt. An independently admitted runner must own lifecycle exclusion.
    """
    fd = None
    try:
        fd = _open_root(root, cluster_id)
        active = read_active_registration(fd, cluster_id=cluster_id, provider_id=provider_id)
        if _exists(fd, 'registration.pending'):
            # A qualification request never issues another successor while pending.
            state = finalize_registration_rotation(root=root, cluster_id=cluster_id, provider_id=provider_id)
            return CycleResult('registration', state)
        result = rotate_workload_registration(
            root=root, cluster_id=cluster_id, provider_id=provider_id,
            prior_ref=active['delivery_ref'], prior_accessor=active['accessor'],
            execution_budget=execution_budget, qualification_rotate=qualification_rotate,
        )
        if result is None:
            return CycleResult('registration', 'not_due')
        return CycleResult('registration', 'handover_committed')
    except Exception:
        raise _cycle_denied() from None
    finally:
        if fd is not None:
            os.close(fd)


def _cycle_denied() -> ValueError:
    return ValueError('Credential lifecycle cycle blocked; reconcile admitted custody before continuing.')


def registration_lifetime_status(*, root: Path, cluster_id: str, provider_id: int) -> ExpiryState:
    """Observe the exact committed registration without issuance or receipt writes.

    A pending transaction is not healthy admission even if current login works.
    Only an independently enrolled inspection identity is used.
    """
    fd = None
    try:
        fd = _open_root(root, cluster_id)
        if _exists(fd, 'registration.pending'):
            return 'unknown'
        active = read_active_registration(fd, cluster_id=cluster_id, provider_id=provider_id)
        current = read_registration_delivery(
            cluster_id=cluster_id, provider_id=provider_id,
            expected_ref=active['delivery_ref'], receipt_ref=active['delivery_ref'],
            accessor=active['accessor'],
        )
        observation = observe_runtime_expiry(
            scope='registration', cluster_id=cluster_id, delivery_ref=current.delivery_ref,
            secret_id=current.secret_id, expected_accessor=current.accessor,
            token=acquire_operator_token(authority='inspection', cluster_id=cluster_id),
        )
        return expiry_state(
            observation, scope='registration', cluster_id=cluster_id,
            delivery_ref=current.delivery_ref, now=datetime.now(UTC),
        )
    except Exception:
        return 'unknown'
    finally:
        try:
            db.session.rollback()
        finally:
            if fd is not None:
                os.close(fd)


def registration_rotation_evidence(*, root: Path, cluster_id: str, provider_id: int) -> bool:
    """Check exact completed replacement metadata for the currently active generation.

    This is not proof of human acceptance, scheduler execution or optional
    consumer continuity. No private credential material is returned.
    """
    fd = None
    completed_fd = None
    try:
        fd = _open_root(root, cluster_id)
        if _exists(fd, 'registration.pending'):
            return False
        active = read_active_registration(fd, cluster_id=cluster_id, provider_id=provider_id)
        ref = active['delivery_ref']
        completed_fd = os.open(
            'registration.completed-' + ref, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd,
        )
        _private_directory(completed_fd)
        intent = _read(completed_fd, 'intent.json')
        issued = _read(completed_fd, 'issued.json')
        confirmed = _read(completed_fd, 'retirement-confirmed.json')
        confirmed_at = datetime.fromisoformat(confirmed['confirmed_at'])
        return (
            intent['scope'] == 'registration' and intent['cluster_id'] == cluster_id
            and intent['provider_id'] == provider_id and intent['successor_ref'] == ref
            and issued == {'delivery_ref': ref, 'accessor': active['accessor']}
            and confirmed['delivery_ref'] == ref and confirmed['prior_ref'] == intent['prior_ref']
            and confirmed_at.utcoffset() == timedelta(0)
            and datetime.now(UTC) - confirmed_at >= timedelta(minutes=15)
        )
    except Exception:
        return False
    finally:
        if completed_fd is not None:
            os.close(completed_fd)
        if fd is not None:
            os.close(fd)
