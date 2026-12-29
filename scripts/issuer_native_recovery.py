"""Exact issuer inspection and possession operations under independent recovery.

Only the portable operator may invoke these operations, after the existing
quorum. The root never leaves the recovery process. No issuer lifecycle
decision, key creation, rotation, secret payload, or execution is performed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import stat
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    decode_transit_signature,
    qualify_transit_public_key,
    valid_transit_binding,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.secrets_pki.credential_issuer_resolution import verify_issuer_possession
from app.secrets_pki.issuer_authority import (
    DeploymentAuthority,
    resolve_deployment_authority,
    scoped_deployment_reference,
)
from scripts.devcontainer.issuer_custody import _expected

INTAKE = Path('/run/kaori/issuer-recovery-intake.json')
TTL = 900


def require(condition: bool) -> None:
    if not condition:
        raise ValueError('Exact issuer recovery scope is unqualified.')


def inspection_policy(authority: DeploymentAuthority) -> tuple[str, str]:
    binding, scope = authority.transit, authority.scope
    require(
        valid_transit_binding(binding)
        and binding.provider_key == scope.provider_key == 'openbao'
        and binding.endpoint == 'https://secret-store:8200'
        and binding.namespace == scope.provider_namespace == ''
        and scope.mount == 'kaori-automation'
        and scope.deployment_ref
        == scoped_deployment_reference(scope, endpoint=binding.endpoint, cluster_id=binding.cluster_id)
    )
    return (
        'kaori-issuer-inspection-' + scope.deployment_ref,
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        f'path "{binding.transit_mount}/keys/{binding.key_name}" {{ capabilities = ["read"] }}\n',
    )


def _key(transport, token: str, authority: DeploymentAuthority) -> bytes:
    binding = authority.transit
    status, reply = transport._request(f'/v1/{binding.transit_mount}/keys/{binding.key_name}', token=token)
    key = qualify_transit_public_key(reply.get('data'), binding)
    require(status == 200 and key is not None)
    assert key is not None
    return key


def _validate_token(transport, token: str, authority: DeploymentAuthority, name: str) -> None:
    status, reply = transport._request('/v1/auth/token/lookup-self', token=token)
    data = reply.get('data', {})
    require(
        status == 200
        and data.get('policies') == [name]
        and data.get('identity_policies') in (None, [])
        and type(data.get('ttl')) is int
        and 0 < data['ttl'] <= TTL
        and data.get('renewable') is False
        and data.get('orphan') is True
    )
    _key(transport, token, authority)


@dataclass(slots=True)
class IssuerRecovery:
    mode: str
    cluster: str
    bundle: dict
    tokens: list[str] = field(default_factory=list, init=False, repr=False)
    signature: str | None = field(default=None, init=False, repr=False)

    def validate(self, *, now: datetime | None = None) -> DeploymentAuthority:
        now = now or datetime.now(UTC)
        require(self.mode in ('inspect', 'sign'))
        if self.mode == 'inspect':
            require(set(self.bundle) == {'scope', 'deployment_evidence_ref'})
            scope = CredentialIssuerScope(**self.bundle['scope'])
        else:
            expected = _expected(self.bundle)
            target = expected.target
            scope = CredentialIssuerScope(
                target.integration_instance_id,
                target.provider_key,
                target.provider_namespace,
                target.mount,
                target.deployment_ref,
            )
        authority = resolve_deployment_authority(scope, now=now)
        require(authority is not None)
        assert authority is not None
        inspection_policy(authority)
        require(
            authority.transit.cluster_id == self.cluster
            and authority.evidence_ref == self.bundle['deployment_evidence_ref']
        )
        if self.mode == 'inspect':
            require(authority.expires_at >= now + timedelta(seconds=TTL))
        else:
            require(
                expected.issued_at <= now < min(expected.expires_at, authority.expires_at)
                and expected.expires_at - expected.issued_at <= timedelta(minutes=10)
                and expected.key_sha256 == authority.transit.key_sha256
                and expected.source_owner_id == authority.source_owner_id
                and self.bundle['checker_id'] == authority.checker_id
                and self.bundle['key_version'] == authority.transit.key_version
            )
        return authority

    def enroll(self, transport, root: str) -> None:
        require(not self.tokens and self.signature is None)
        authority = self.validate()
        require(transport.endpoint == authority.transit.endpoint and transport.namespace == '')
        _require_current_cluster(transport, cluster_id=self.cluster)
        key = _key(transport, root, authority)
        if self.mode == 'sign':
            expected = _expected(self.bundle)
            require(key.hex() == self.bundle['public_key_hex'])
            binding = authority.transit
            self.validate()
            status, reply = transport._request(
                f'/v1/{binding.transit_mount}/sign/{binding.key_name}',
                method='POST',
                token=root,
                payload={
                    'input': base64.b64encode(canonical_statement(self.bundle['possession'])).decode('ascii'),
                    'key_version': binding.key_version,
                },
            )
            signature = reply.get('data', {}).get('signature')
            native = decode_transit_signature(signature, key_version=binding.key_version)
            require(
                status == 200
                and native is not None
                and verify_issuer_possession(
                    expected,
                    signature=native,
                    verification_key=Ed25519PublicKey.from_public_bytes(key),
                    now=datetime.now(UTC),
                )
            )
            self.signature = signature
            return
        name, policy = inspection_policy(authority)
        path = '/v1/sys/policies/acl/' + name
        status, reply = transport._request(path, token=root)
        if status == 404:
            status, _ = transport._request(path, method='PUT', token=root, payload={'policy': policy})
            require(status == 204)
        status, reply = transport._request(path, token=root)
        require(status == 200 and reply.get('data', {}).get('policy', '').strip() == policy.strip())
        issued: list[tuple[str, str]] = []
        try:
            for _ in range(2):
                self.validate()
                status, reply = transport._request(
                    '/v1/auth/token/create-orphan',
                    method='POST',
                    token=root,
                    payload={
                        'policies': [name],
                        'no_default_policy': True,
                        'ttl': '900s',
                        'explicit_max_ttl': '900s',
                        'renewable': False,
                        'type': 'service',
                    },
                )
                auth = reply.get('auth', {})
                token, accessor = auth.get('client_token'), auth.get('accessor')
                require(
                    status == 200
                    and isinstance(token, str)
                    and isinstance(accessor, str)
                    and re.fullmatch(r'[!-~]{1,4096}', token) is not None
                    and re.fullmatch(r'[!-~]{1,4096}', accessor) is not None
                )
                issued.append((token, accessor))
                _validate_token(transport, token, authority, name)
            require(len({token for token, _ in issued}) == 2 and len({a for _, a in issued}) == 2)
        except BaseException:
            retired = True
            for _, accessor in issued:
                try:
                    status, _ = transport._request(
                        '/v1/auth/token/revoke-accessor', method='POST', token=root, payload={'accessor': accessor}
                    )
                    retired = retired and status == 204
                except Exception:
                    retired = False
            require(retired)
            raise
        self.tokens = [token for token, _ in issued]

    def present(self, transport) -> None:
        """Only after successful retirement of the recovered root and operator token."""
        authority = self.validate()
        _require_current_cluster(transport, cluster_id=self.cluster)
        if self.mode == 'inspect':
            name, _ = inspection_policy(authority)
            require(len(self.tokens) == 2)
            for token in self.tokens:
                _validate_token(transport, token, authority, name)
            print('ISSUER_INSPECTION_DELEGATION=PASS; no signing or execution.', flush=True)
            for label, token in zip(('Owner', 'Checker'), self.tokens, strict=True):
                print(f'{label} inspection token (private): {token}', flush=True)
            self.tokens.clear()
        else:
            require(self.signature is not None)
            print('ISSUER_POSSESSION_SIGNATURE=PASS; no custody or approval.', flush=True)
            print('Native versioned signature (public proof): ' + self.signature, flush=True)


def read_intake(mode: str, cluster: str, *, project: str = '', source: str = ''):
    require(os.geteuid() == 1000 and os.getenv('KAORI_LOCAL_ISSUER_RECOVERY') == '1')
    fd = os.open(INTAKE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 1000
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o444
            and 0 < info.st_size <= 16384
            and bool(os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY)
        )
        raw = stream.read(16385)
    value = json.loads(raw)
    require(isinstance(value, dict) and raw == canonical_statement(value))
    if mode == 'managed-install':
        from scripts.managed_issuer_upgrade_recovery import ManagedIssuerUpgradeRecovery

        def public_receipt(name):
            path = '/run/kaori/managed-issuer-' + name
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as receipt:
                meta = os.fstat(receipt.fileno())
                require(
                    stat.S_ISREG(meta.st_mode)
                    and meta.st_uid == 1000
                    and stat.S_IMODE(meta.st_mode) == 0o600
                    and meta.st_nlink == 1
                    and 0 < meta.st_size < 128
                    and bool(os.fstatvfs(receipt.fileno()).f_flag & os.ST_RDONLY)
                )
                return receipt.read(128).decode('ascii')

        installed = public_receipt('installed-source').removesuffix('\n')
        require(public_receipt('native-local-recovery-verified') == f'{installed} {cluster}\n')
        managed = ManagedIssuerUpgradeRecovery(cluster, project, source, value, installed_source=installed)
        managed.validate()
        return managed
    recovery = IssuerRecovery(mode, cluster, value)
    recovery.validate()
    return recovery


def prepare_inspection_bundle(connection: int, *, managed_upgrade: bool = False) -> dict:
    """Rollback-only application-context preflight; never install a provider policy."""
    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.models.integration import IntegrationInstance
    from app.secrets_pki.credential_issuer_resolution import (
        _record_target,
        expired_issuer_history_qualified,
        issuer_candidate_key,
    )
    from app.secrets_pki.issuer_lifecycle import (
        _history,
        _latest,
        _scope_admission,
        begin_issuer_transaction,
        expired_renewal_challenge,
        require_issuer_source,
        require_local_issuer_preparation,
    )
    from app.secrets_pki.issuer_web import local_issuer_setup_review_scope

    scope = local_issuer_setup_review_scope()
    now = datetime.now(UTC)
    authority = resolve_deployment_authority(scope, now=now) if scope else None
    require(authority is not None and review.local_connection(db.session.get(IntegrationInstance, connection)))
    assert authority is not None and scope is not None
    status, receipt = review._current_review(review._latest(connection, scope), scope)
    require(status == 'verified' and receipt == authority)
    db.session.rollback()
    try:
        begin_issuer_transaction()
        require_local_issuer_preparation(scope)
        for actor, permission in (
            (authority.source_owner_id, 'request_credential_issuer'),
            (authority.checker_id, 'approve_credential_issuer'),
            (authority.checker_id, 'revoke_credential_issuer'),
        ):
            grant = _scope_admission(actor, scope, 'secrets_pki.' + permission, now)
            require(grant.expires_at is not None and grant.expires_at >= now + timedelta(seconds=TTL))
        latest = _latest(scope)
        if latest is not None and latest.lifecycle_status == 'draft':
            source = require_issuer_source(scope, authority)
            require(expired_renewal_challenge(scope, authority, source, latest, now) is not None)
        elif latest is not None:
            require(
                latest.provider_key == scope.provider_key
                and latest.deployment_ref == scope.deployment_ref
                and latest.key_sha256 == authority.transit.key_sha256
                and latest.requested_by_user_id == authority.source_owner_id
                and latest.approved_by_user_id == authority.checker_id
                and (
                    # Managed identity installation is deliberately independent
                    # of the existing active issuer's renewal/expiry. Never
                    # renew or revoke the current issuer to install workloads.
                    (
                        managed_upgrade
                        and issuer_candidate_key(
                            target=_record_target(latest),
                            source=require_issuer_source(scope, authority),
                            latest=latest,
                            now=now,
                        )
                        is not None
                    )
                    or expired_issuer_history_qualified(latest, _history(latest.key_sha256), now=now)
                )
            )
        public = {'scope': asdict(scope), 'deployment_evidence_ref': authority.evidence_ref}
        if managed_upgrade:
            public.update(
                {
                    'cluster_id': authority.transit.cluster_id,
                    'key_sha256': authority.transit.key_sha256,
                    'key_version': authority.transit.key_version,
                    'expires_at': authority.expires_at.isoformat(),
                    'source_owner_id': authority.source_owner_id,
                    'checker_id': authority.checker_id,
                }
            )
        return public
    finally:
        db.session.rollback()


def main() -> None:
    import argparse
    import runpy
    import sys
    from contextlib import redirect_stdout

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('inspect', 'sign', 'managed-upgrade'))
    parser.add_argument('--connection', type=int, required=True)
    args = parser.parse_args()
    try:
        require(os.getenv('APP_ENV') == 'development' and args.connection > 0)
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        with redirect_stdout(sys.stderr):
            from run import app
            from scripts.devcontainer.issuer_custody import prepare_pending_bundle

            with app.app_context():
                value = (
                    prepare_inspection_bundle(args.connection, managed_upgrade=args.mode == 'managed-upgrade')
                    if args.mode in ('inspect', 'managed-upgrade')
                    else prepare_pending_bundle(args.connection)
                )
        sys.stdout.buffer.write(canonical_statement(value))
    except Exception:
        raise SystemExit('Exact issuer recovery preparation refused; preserve target.') from None


if __name__ == '__main__':
    main()
