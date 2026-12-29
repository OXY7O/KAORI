"""One authorized native recovery: metadata role, fresh collection, proof roles.

The root is generated/retired by the pre-existing independent recovery
dispatcher. Only public signed packets cross the bounded rendezvous; no
root or native operator token enters host, workspace or metadata collector.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_install import _public_pin
from scripts.devcontainer.managed_ssh_evidence_protocol import decode
from scripts.devcontainer.managed_ssh_metadata_install import install_metadata_identity
from scripts.devcontainer.managed_ssh_metadata_packet import qualify_metadata_packet
from scripts.devcontainer.managed_ssh_metadata_plan import verify_metadata_permit
from scripts.devcontainer.managed_ssh_metadata_rendezvous import (
    WAIT_SECONDS,
    publish_frame,
    read_frame,
    ready_payload,
    verify_continuation,
)
from scripts.managed_ssh_evidence_install_recovery import ManagedSSHInstallRecovery

SCHEMA = 'kaori.local.managed_ssh_combined_install.v1'
PROOF = 'kaori.local.managed_ssh_combined_proof.v1'
READBACK = 'kaori.local.managed_ssh_combined_installed.v1'
INTAKE = Path('/run/kaori/managed-ssh-installer/intake.json')
REQUESTS = Path('/run/kaori/managed-ssh-installer-requests')
RESULTS = Path('/run/kaori/managed-ssh-installer-result')


def _deny():
    return ValueError('Managed SSH metadata combined recovery refused; preserve target.')


def abort_requested():
    return read_frame(REQUESTS, 'abort.json', require_readonly=True) is not None


def wait_for_proof(ready):
    """No root transport actions while awaiting a host-signed continuation."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if abort_requested():
            raise _deny()
        proof = read_frame(REQUESTS, 'proof.json', require_readonly=True)
        if proof is not None:
            return proof
        time.sleep(0.25)
    raise _deny()


def verify_fresh_proof_packet(proof, verified, install, metadata, permit, continuation, *, now):
    """Same exact issuer/receipt, fresh prepared selection and disjoint keys."""
    try:
        value = json.loads(decode(proof['install'], 16384))['payload']
        collected = datetime.fromisoformat(continuation['collected_at'])
        receipt = verified.receipt
        if (
            verified.issuer != metadata.issuer
            or receipt.record_id != metadata.receipt.record
            or receipt.created_at != datetime.fromisoformat(metadata.receipt.created_at)
            or not collected <= verified.selection.issued_at <= now < verified.selection.expires_at
            or permit.identity_pin in (value['sign_identity_sha256'], value['inspect_identity_sha256'])
            or install.plan_fingerprint != verified.plan.fingerprint
        ):
            raise _deny()
    except Exception:
        raise _deny() from None


@dataclass(slots=True, repr=False)
class CombinedMetadataRecovery:
    project: str
    source: str
    image: str
    cluster: str
    message: dict
    mode: str = field(default='managed-ssh-metadata-install', init=False)
    completed: bool = field(default=False, init=False)
    _proof: object = field(default=None, init=False, repr=False)

    def validate(self, *, now=None):
        try:
            now = now or datetime.now(UTC)
            if (
                os.getenv('APP_ENV') != 'production'
                or os.getenv('KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY') != '1'
                or os.getenv('KAORI_LOCAL_MANAGED_SSH_COMBINED_INSTALL') != '1'
                or type(self.message) is not dict
                or set(self.message)
                != {'schema', 'session_ref', 'metadata_packet', 'metadata_public', 'metadata_permit'}
                or self.message['schema'] != SCHEMA
                or not isinstance(self.message['session_ref'], str)
                or not re.fullmatch(r'[a-f0-9]{64}', self.message['session_ref'])
            ):
                raise _deny()
            metadata = qualify_metadata_packet(self.message['metadata_packet'], now=now)
            issuer = metadata.issuer
            if (issuer.project, issuer.source_sha, issuer.job_image, issuer.cluster_id) != (
                self.project,
                self.source,
                self.image,
                self.cluster,
            ):
                raise _deny()
            public = self.message['metadata_public']
            if type(public) is not dict or set(public) != {'public_der', 'public_sha256'}:
                raise _deny()
            identity = serialization.load_der_public_key(decode(public['public_der'], 4096))
            if not isinstance(identity, rsa.RSAPublicKey) or _public_pin(identity) != public['public_sha256']:
                raise _deny()
            raw = decode(self.message['metadata_permit'], 16384)
            permit = verify_metadata_permit(
                raw, metadata.pin, issuer, metadata.receipt, public['public_sha256'], now=now
            )
            return metadata, permit, identity
        except Exception:
            raise _deny() from None

    def plan_fingerprint(self):
        metadata, _, _ = self.validate()
        return metadata.plan.fingerprint

    def enroll(self, transport, root):
        try:
            if self.completed or self._proof is not None or abort_requested():
                raise _deny()
            metadata, permit, identity = self.validate()

            def current(ref):
                try:
                    fresh, current_permit, _ = self.validate()
                    return (
                        not abort_requested()
                        and ref == permit.evidence_ref
                        and fresh == metadata
                        and current_permit == permit
                    )
                except Exception:
                    return False

            if (
                install_metadata_identity(
                    issuer=metadata.issuer,
                    receipt=metadata.receipt,
                    identity=identity,
                    raw=permit.raw,
                    pin=metadata.pin,
                    transport=transport,
                    bootstrap_root=root,
                    authority_current=current,
                )
                != 'complete'
            ):
                raise _deny()
            ready = ready_payload(
                self.message['session_ref'], permit.evidence_ref, metadata.plan.fingerprint, now=datetime.now(UTC)
            )
            publish_frame(RESULTS, 'metadata-ready.json', ready)
            print('Refreshing enrolled metadata automatically before preparing proof identities...', flush=True)
            incoming = wait_for_proof(ready)
            if (
                type(incoming) is not dict
                or set(incoming) != {'schema', 'proof', 'continuation'}
                or incoming['schema'] != PROOF
            ):
                raise _deny()
            proof = incoming['proof']
            continuation = verify_continuation(
                decode(incoming['continuation'], 16384),
                metadata.pin,
                ready,
                proof,
                issuer_expiry=metadata.issuer.expires_at,
                now=datetime.now(UTC),
            )
            if not current(permit.evidence_ref):
                raise _deny()
            admission = ManagedSSHInstallRecovery(self.project, self.source, self.image, self.cluster, proof)
            verified, install, _ = admission.validate()
            verify_fresh_proof_packet(proof, verified, install, metadata, permit, continuation, now=datetime.now(UTC))
            admission.enroll(
                transport,
                root,
                require_existing=continuation['require_existing'],
                boundary_current=lambda: (
                    current(permit.evidence_ref)
                    and datetime.now(UTC) < datetime.fromisoformat(continuation['expires_at'])
                ),
            )
            if not current(permit.evidence_ref):
                raise _deny()
            self._proof = admission
            self.completed = True
        except Exception:
            raise _deny() from None

    def present(self, transport):
        """Only invoked by dispatcher after root and operator retirement."""
        if not self.completed or self._proof is None:
            raise _deny()
        metadata, permit, _ = self.validate()
        verified, install, _ = self._proof.validate()
        _require_current_cluster(transport, cluster_id=self.cluster)
        # The exact existing proof readback remains independently canonical.
        self._proof.present(transport)
        publish_frame(
            RESULTS,
            'combined-readback.json',
            dict(
                schema=READBACK,
                session_ref=self.message['session_ref'],
                metadata_ref=permit.evidence_ref,
                metadata_plan=metadata.plan.fingerprint,
                proof_ref=install.evidence_ref,
                proof_plan=verified.plan.fingerprint,
                temporary_authority='retired',
            ),
        )
        print('MANAGED_SSH_COMBINED_INSTALL=PASS; metadata refreshed; temporary authority retired', flush=True)


def read_intake(project, source, image, cluster):
    try:
        if os.geteuid() != 1000 or os.getenv('KAORI_LOCAL_MANAGED_SSH_COMBINED_INSTALL') != '1':
            raise _deny()
        fd = os.open(INTAKE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 1000
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o444)
                or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
                or not 0 < info.st_size <= 65536
            ):
                raise _deny()
            raw = stream.read(65537)
        message = json.loads(raw)
        if canonical_statement(message) != raw:
            raise _deny()
        admission = CombinedMetadataRecovery(project, source, image, cluster, message)
        admission.validate()
        return admission
    except Exception:
        raise _deny() from None
