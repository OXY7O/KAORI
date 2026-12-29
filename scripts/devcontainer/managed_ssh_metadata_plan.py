"""Host-safe, pure scope for a dedicated metadata-only inventory collector.

No provider access, enrollment, credential reads, token issuance, or
operational authority. The existing independently verified issuer permit
and immutable enrollment receipt are the sole inputs; no collected DB
metadata or draft cohort is required to plan this separate identity.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.managed_issuer_host_controller import InstallPermit
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import Receipt

SCHEMA = 'kaori.local.managed_ssh_metadata_install.v1'
CHILD_POLICY = 'kaori-ssh-uat-metadata'
PARENT_TTL = 180
CHILD_TTL = 120


def _deny():
    return ValueError('Managed SSH metadata authority refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _acl(*rules):
    # This small host-safe renderer is tested against the existing provider
    # policy contract. The native installer additionally compares its bytes.
    return (
        '\n\n'.join(
            f'path "{path}" {{\n  capabilities = [{", ".join(json.dumps(v) for v in capabilities)}]\n}}'
            for path, capabilities in rules
        )
        + '\n'
    )


def child_acl():
    return _acl(
        ('auth/token/lookup-self', ('read',)),
        ('auth/token/revoke-self', ('update',)),
        ('sys/policies/acl/' + CHILD_POLICY, ('read',)),
        ('sys/mounts', ('read',)),
        ('kaori-automation/metadata', ('list',)),
        ('kaori-automation/metadata/*', ('read', 'list')),
    )


@dataclass(frozen=True, slots=True, repr=False)
class MetadataPlan:
    fingerprint: str
    parent_policy: str
    parent_acl: str
    child_policy: str
    child_acl: str
    child_role_name: str

    @property
    def authority(self):
        return 'managed-ssh-metadata-' + self.fingerprint

    @property
    def child_role(self):
        return {
            'allowed_policies': [self.child_policy],
            'disallowed_policies': ['default'],
            'orphan': False,
            'renewable': False,
            'token_no_default_policy': True,
            'token_explicit_max_ttl': CHILD_TTL,
            'token_type': 'service',
        }


def metadata_plan(issuer, receipt, *, now):
    try:
        if (
            type(issuer) is not InstallPermit
            or type(receipt) is not Receipt
            or now.utcoffset() != timedelta(0)
            or not issuer.issued_at <= now < issuer.expires_at
            or issuer.cluster_id != receipt.cluster
            or str(UUID(receipt.cluster)) != receipt.cluster
            or str(UUID(receipt.record)) != receipt.record
            or not all(_hex(v) for v in (receipt.ref, issuer.deployment_ref, issuer.key_sha256))
            or issuer.key_version != 1
            or issuer.source_owner_id == issuer.checker_id
            or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', issuer.project)
            or not re.fullmatch(r'local-ssh-enrollment-' + receipt.record + r'-[a-f0-9]{64}\.verified', receipt.name)
            or datetime.fromisoformat(receipt.created_at) > now
        ):
            raise _deny()
        scope = dict(
            schema='kaori.local.managed_ssh_metadata_scope.v1',
            project=issuer.project,
            cluster=issuer.cluster_id,
            connection=issuer.connection_id,
            instance=issuer.issuer_instance_id,
            deployment=issuer.deployment_ref,
            key=issuer.key_sha256,
            key_version=issuer.key_version,
            owner=issuer.source_owner_id,
            checker=issuer.checker_id,
            receipt_ref=receipt.ref,
            record=receipt.record,
            created_at=receipt.created_at,
            mount='kaori-automation',
            child_policy=CHILD_POLICY,
            child_acl=child_acl(),
            parent_ttl=PARENT_TTL,
            child_ttl=CHILD_TTL,
        )
        fingerprint = sha256(canonical_statement(scope)).hexdigest()
        parent = 'kaori-managed-ssh-metadata-issuer-' + fingerprint
        role = 'kaori-managed-ssh-metadata-lease-' + fingerprint
        parent_acl = _acl(
            ('auth/token/lookup-self', ('read',)),
            ('auth/token/revoke-self', ('update',)),
            ('sys/policies/acl/' + parent, ('read',)),
            ('sys/policies/acl/' + CHILD_POLICY, ('read',)),
            ('auth/token/roles/' + role, ('read',)),
            ('auth/token/create/' + role, ('update',)),
        )
        return MetadataPlan(fingerprint, parent, parent_acl, CHILD_POLICY, child_acl(), role)
    except Exception:
        raise _deny() from None


def metadata_payload(issuer, receipt, identity_pin, *, now):
    plan = metadata_plan(issuer, receipt, now=now)
    if not _hex(identity_pin):
        raise _deny()
    return dict(
        schema=SCHEMA,
        state='active',
        purpose='collect-enrolled-public-metadata',
        project=issuer.project,
        source_sha=issuer.source_sha,
        job_image=issuer.job_image,
        issuer_install_ref=issuer.evidence_ref,
        connection_id=issuer.connection_id,
        issuer_instance_id=issuer.issuer_instance_id,
        cluster_id=issuer.cluster_id,
        deployment_ref=issuer.deployment_ref,
        key_sha256=issuer.key_sha256,
        receipt_ref=receipt.ref,
        plan_ref=plan.fingerprint,
        identity_pin=identity_pin,
        issued_at=now.isoformat(),
        expires_at=issuer.expires_at.isoformat(),
    )


@dataclass(frozen=True, slots=True, repr=False)
class MetadataPermit:
    raw: bytes
    plan: MetadataPlan
    evidence_ref: str
    identity_pin: str
    expires_at: datetime


def verify_metadata_permit(raw, pin, issuer, receipt, identity_pin, *, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384 or type(pin) is not bytes or len(pin) != 32:
            raise _deny()
        envelope = json.loads(raw)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != raw
            or not _hex(envelope['signature'], 128)
        ):
            raise _deny()
        body = envelope['payload']
        issued = datetime.fromisoformat(body['issued_at'])
        if (
            issued.utcoffset() != timedelta(0)
            or not issuer.issued_at <= issued <= now < issuer.expires_at
            or body != metadata_payload(issuer, receipt, identity_pin, now=issued)
            or sha256(pin).hexdigest() == issuer.key_sha256
        ):
            raise _deny()
        executable = shutil.which('openssl')
        if executable is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-ssh-metadata-public-') as temporary:
            directory = Path(temporary)
            (directory / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
            (directory / 'statement').write_bytes(canonical_statement(body))
            (directory / 'signature').write_bytes(bytes.fromhex(envelope['signature']))
            checked = subprocess.run(
                [
                    executable,
                    'pkeyutl',
                    '-verify',
                    '-pubin',
                    '-keyform',
                    'DER',
                    '-inkey',
                    str(directory / 'pin.der'),
                    '-rawin',
                    '-in',
                    str(directory / 'statement'),
                    '-sigfile',
                    str(directory / 'signature'),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=10,
            )
            if checked.returncode:
                raise _deny()
        return MetadataPermit(
            raw, metadata_plan(issuer, receipt, now=now), sha256(raw).hexdigest(), identity_pin, issuer.expires_at
        )
    except Exception:
        raise _deny() from None
