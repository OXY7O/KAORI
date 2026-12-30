"""Bounded native proof delegation; no signing, publishing or grant approval.

Only the existing independent operator recovery dispatcher may call the
delegation after validating a verified enrollment receipt and signed authority.
Tokens are private, distinct, nonrenewable, and must be retired on every exit.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from app.access.scope_policy import CredentialIssuerScope
from app.commands.openbao import _read_local_enrollment_receipt
from app.common.credential_version_proof import (
    CredentialVersionSelector,
    ProviderCredentialVersionSelector,
    canonical_statement,
)
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import qualify_transit_public_key
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import (
    qualify_native_ssh_metadata,
)
from app.secrets_pki.issuer_authority import resolve_deployment_authority
from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths
from scripts.devcontainer.credential_evidence_intake import (
    ProofDelegationPolicy,
    PublicationSelection,
    build_proof_delegation_policies,
)


def _deny() -> ValueError:
    return ValueError('Exact SSH evidence delegation is unavailable.')


def _token(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[!-~]{1,4096}', value) is not None


def retire_pair(transport, tokens: tuple[str, ...]) -> None:
    """Attempt every known token once; report rather than hide uncertain retirement."""
    failed = False
    for token in tokens:
        try:
            status, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=token, payload={})
            if status != 204 or transport._request('/v1/auth/token/lookup-self', token=token)[0] != 403:
                failed = True
        except Exception:
            failed = True
    if failed:
        raise _deny()


def _confirm_policy(transport, root: str, descriptor: ProofDelegationPolicy) -> None:
    route = '/v1/sys/policies/acl/' + descriptor.name
    status, response = transport._request(route, token=root)
    if status == 404:
        status, _ = transport._request(route, token=root, method='PUT', payload={'policy': descriptor.policy})
        if status != 204:
            raise _deny()
        status, response = transport._request(route, token=root)
    if status != 200 or response.get('data', {}).get('policy', '').strip() != descriptor.policy.strip():
        raise _deny()


def issue_pair(
    transport, root: str, descriptors: tuple[ProofDelegationPolicy, ProofDelegationPolicy]
) -> tuple[str, str]:
    """Internal exact pair creator; caller must derive descriptors from qualified selection."""
    tokens: list[str] = []
    try:
        if len(descriptors) != 2 or descriptors[0].name == descriptors[1].name:
            raise _deny()
        if not _token(root):
            raise _deny()
        for descriptor in descriptors:
            _confirm_policy(transport, root, descriptor)
        for descriptor in descriptors:
            status, response = transport._request(
                '/v1/auth/token/create-orphan', token=root, method='POST', payload=descriptor.token_request
            )
            token = response.get('auth', {}).get('client_token')
            if _token(token) and token != root and token not in tokens:
                tokens.append(token)
            if status != 200 or len(tokens) == 0 or token != tokens[-1] or token == root:
                raise _deny()
            status, response = transport._request('/v1/auth/token/lookup-self', token=token)
            identity = response.get('data', {})
            if (
                status != 200
                or identity.get('policies') != [descriptor.name]
                or identity.get('identity_policies') not in (None, [])
                or identity.get('renewable') is not False
                or identity.get('orphan') is not True
                or type(identity.get('ttl')) is not int
                or not 0 < identity['ttl'] <= 300
            ):
                raise _deny()
        if len(tokens) != 2:
            raise _deny()
        return tokens[0], tokens[1]
    except Exception:
        retire_pair(transport, tuple(tokens))
        raise _deny() from None


def serialize_intake(connection_id: int, selection: PublicationSelection) -> bytes:
    """Private in-memory operator input, not a signed or authorized statement."""
    if (
        type(connection_id) is not int
        or connection_id <= 0
        or re.fullmatch(r'[a-f0-9]{64}', selection.cohort_ref) is None
    ):
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.local.ssh_evidence_intake.v1',
            'connection_id': connection_id,
            'cohort_ref': selection.cohort_ref,
            'issuer_evidence_ref': selection.issuer_evidence_ref,
            'verification_key': selection.verification_key_hex,
            'selector': asdict(selection.native.selector),
            'path': selection.native.path,
            'deployment_evidence_ref': selection.native.deployment.evidence_ref,
            'issued_at': selection.issued_at.isoformat(),
            'expires_at': selection.expires_at.isoformat(),
        }
    )


def validate_intake(
    bundle: bytes, *, receipt: EnrolledSSHVersion, cluster: str, now: datetime, managed: bool = False
) -> PublicationSelection:
    """Verify immutable enrolled record and current signed deployment independently."""
    try:
        if type(bundle) is not bytes or not 0 < len(bundle) <= 16384:
            raise _deny()
        value = json.loads(bundle)
        selected = dict(value['selector'])
        selected['credential'] = CredentialVersionSelector(**selected['credential'])
        selector = ProviderCredentialVersionSelector(**selected)
        credential = selector.credential
        scope = CredentialIssuerScope(
            credential.integration_instance_id,
            selector.provider_key,
            credential.provider_namespace,
            credential.mount,
            selector.deployment_ref,
        )
        deployment = resolve_deployment_authority(scope, now=now)
        issued, expires = datetime.fromisoformat(value['issued_at']), datetime.fromisoformat(value['expires_at'])
        if (
            deployment is None
            or deployment.evidence_ref != value['deployment_evidence_ref']
            or deployment.transit.endpoint != 'https://secret-store:8200'
            or deployment.transit.cluster_id != cluster
            or receipt.cluster_id != cluster
            or value['path'] != 'ssh-enrollment/' + receipt.record_id
            or datetime.fromisoformat(credential.provider_created_time) != receipt.created_at
            or re.fullmatch(r'[a-f0-9]{64}', value['issuer_evidence_ref']) is None
            or re.fullmatch(r'[a-f0-9]{64}', value['verification_key']) is None
            or sha256(bytes.fromhex(value['verification_key'])).hexdigest() != deployment.transit.key_sha256
            or not issued <= now < expires
            or expires - issued > timedelta(hours=1)
        ):
            raise _deny()
        selection = PublicationSelection(
            NativeCredentialSelection(selector, deployment, value['path']),
            issued,
            expires,
            value['cohort_ref'],
            value['issuer_evidence_ref'],
            value['verification_key'],
        )
        if serialize_intake(value['connection_id'], selection) != bundle:
            raise _deny()
        build_proof_delegation_policies(selection, now=now)
        if managed is True:
            from scripts.devcontainer.managed_ssh_receipt_lineage import bind_managed_receipt_lineage

            selection = bind_managed_receipt_lineage(selection, now=now)
        return selection
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise _deny() from None


def requalify_intake(
    bundle: bytes, current: PublicationSelection, *, receipt: EnrolledSSHVersion, cluster: str, now: datetime
) -> PublicationSelection:
    original = validate_intake(bundle, receipt=receipt, cluster=cluster, now=now)
    if (
        original.native != current.native
        or original.cohort_ref != current.cohort_ref
        or original.issuer_evidence_ref != current.issuer_evidence_ref
        or original.verification_key_hex != current.verification_key_hex
        or original.expires_at > current.expires_at
    ):
        raise _deny()
    return original


BASE = Path('/run/kaori/ssh-evidence')
INTAKE = BASE / 'intake.json'
HANDOFF = BASE / 'tokens'


def read_private_file(path: Path, *, max_bytes: int, readonly: bool = False) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 1000
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != (0o400 if readonly else 0o600)
            or not 0 < info.st_size <= max_bytes
            or (readonly and not os.statvfs(path).f_flag & os.ST_RDONLY)
        ):
            raise _deny()
        return stream.read(max_bytes + 1)


@dataclass(slots=True, repr=False)
class SSHEvidenceDelegation:
    cluster: str
    receipt: EnrolledSSHVersion
    bundle: bytes = field(repr=False)
    tokens: tuple[str, ...] = field(default=(), init=False, repr=False)

    def validate(self, *, now: datetime | None = None) -> PublicationSelection:
        return validate_intake(self.bundle, receipt=self.receipt, cluster=self.cluster, now=now or datetime.now(UTC))

    def enroll(self, transport, root: str) -> None:
        if self.tokens:
            raise _deny()
        now = datetime.now(UTC)
        selection = self.validate(now=now)
        native = selection.native
        binding = native.deployment.transit
        if transport.endpoint != binding.endpoint or transport.namespace != '':
            raise _deny()
        _require_current_cluster(transport, cluster_id=self.cluster)
        metadata_path, _, _ = _paths(native)
        status, response = transport._request('/v1/' + metadata_path, token=root)
        if status != 200:
            raise _deny()
        qualify_native_ssh_metadata(native.selector, response)
        status, response = transport._request(f'/v1/{binding.transit_mount}/keys/{binding.key_name}', token=root)
        if status != 200 or qualify_transit_public_key(response.get('data'), binding) is None:
            raise _deny()
        self.tokens = issue_pair(transport, root, build_proof_delegation_policies(selection, now=datetime.now(UTC)))

    def retire(self, transport) -> None:
        tokens, self.tokens = self.tokens, ()
        retire_pair(transport, tokens)

    def write_handoff(self) -> None:
        self.validate()
        if len(self.tokens) != 2 or len(set(self.tokens)) != 2:
            raise _deny()
        fd = os.open(HANDOFF, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        with os.fdopen(fd, 'wb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 1000
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size != 0
            ):
                raise _deny()
            stream.write(('\n'.join(self.tokens) + '\n').encode('ascii'))
            stream.flush()
            os.fsync(fd)
        self.tokens = ()


def read_intake(cluster: str, receipt_name: str) -> SSHEvidenceDelegation:
    if re.fullmatch(r'local-ssh-enrollment-[a-f0-9-]{36}-[a-f0-9]{64}\.verified', receipt_name) is None:
        raise _deny()
    receipt_path = BASE / receipt_name
    if not os.statvfs(receipt_path).f_flag & os.ST_RDONLY:
        raise _deny()
    receipt = _read_local_enrollment_receipt(receipt_path)
    result = SSHEvidenceDelegation(cluster, receipt, read_private_file(INTAKE, max_bytes=16384, readonly=True))
    result.validate()
    return result
