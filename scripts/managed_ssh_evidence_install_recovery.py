"""One-time installer-only admission for existing enrolled SSH proof roles.

Called inside an already-authorized native installer/recovery operation.
It receives the generated temporary root from that caller; it never creates,
stores or grants root, reads SSH material, or signs a credential proof.
"""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from scripts.devcontainer.managed_ssh_evidence_installer import installation_payload, reconcile_installed_role_metadata
from scripts.devcontainer.managed_ssh_evidence_installer_packet import qualify_installer_packet
from scripts.devcontainer.managed_ssh_evidence_plan import verify_managed_install_permit
from scripts.devcontainer.managed_ssh_evidence_protocol import decode

INTAKE = Path('/run/kaori/managed-ssh-installer/intake.json')
SCHEMA = 'kaori.local.managed_ssh_native_install.v1'


def _deny():
    return ValueError('Managed SSH native installer admission refused; preserve target.')


@dataclass(slots=True, repr=False)
class ManagedSSHInstallRecovery:
    project: str
    source: str
    image: str
    cluster: str
    message: dict
    mode: str = field(default='managed-ssh-install', init=False)
    completed: bool = field(default=False, init=False)

    def validate(self, *, now=None):
        try:
            now = now or datetime.now(UTC)
            if (
                os.getenv('APP_ENV') != 'production'
                or os.getenv('KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY') != '1'
                or type(self.message) is not dict
                or set(self.message) != {'schema', 'packet', 'public', 'install'}
                or self.message['schema'] != SCHEMA
            ):
                raise _deny()
            packet = self.message['packet']
            if (packet['project'], packet['source'], packet['image'], packet['cluster']) != (
                self.project,
                self.source,
                self.image,
                self.cluster,
            ):
                raise _deny()
            verified = qualify_installer_packet(packet, now=now)
            raw = decode(self.message['install'], 16384)
            payload = json.loads(raw)['payload']
            issued = datetime.fromisoformat(payload['issued_at'])
            if installation_payload(verified.selection, verified.issuer, self.message['public'], now=issued) != payload:
                raise _deny()
            pins = (payload['sign_identity_sha256'], payload['inspect_identity_sha256'])
            install = verify_managed_install_permit(
                raw,
                verified.pin,
                selection=verified.selection,
                plan=verified.plan,
                source=self.source,
                image=self.image,
                sign_identity_sha256=pins[0],
                inspect_identity_sha256=pins[1],
                now=now,
            )
            if install is None:
                raise _deny()
            return verified, install, raw
        except Exception:
            raise _deny() from None

    def plan_fingerprint(self):
        _, install, _ = self.validate()
        return install.plan_fingerprint

    def enroll(self, transport, root, *, boundary_current=lambda: True, require_existing=False):
        if self.completed or boundary_current() is not True:
            raise _deny()
        verified, install, raw = self.validate()

        def current(ref):
            try:
                fresh, exact, original = self.validate()
                return (
                    boundary_current() is True
                    and ref == install.evidence_ref
                    and exact == install
                    and original == raw
                    and fresh == verified
                )
            except Exception:
                return False

        if (
            reconcile_installed_role_metadata(
                verified.selection,
                verified.issuer,
                self.message['public'],
                raw=raw,
                pin=verified.pin,
                transport=transport,
                bootstrap_root=root,
                authority_current=current,
                clock=lambda: datetime.now(UTC),
                require_existing=require_existing,
            )
            != 'complete'
        ):
            raise _deny()
        self.completed = True

    def present(self, transport):
        # Existing independent recovery dispatcher calls this only after
        # generated root and operator tokens are successfully retired.
        if not self.completed:
            raise _deny()
        verified, install, _ = self.validate()
        _require_current_cluster(transport, cluster_id=self.cluster)
        if os.getenv('KAORI_MANAGED_SSH_INSTALL_READBACK') == '1':
            directory = Path('/run/kaori/managed-ssh-installer-result')
            fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                if (
                    info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o700
                    or os.fstatvfs(fd).f_flag & os.ST_RDONLY
                ):
                    raise _deny()
                result = canonical_statement(
                    {
                        'schema': 'kaori.local.managed_ssh_native_installed.v1',
                        'install_ref': install.evidence_ref,
                        'plan_ref': verified.plan.fingerprint,
                        'temporary_authority': 'retired',
                    }
                )
                handle = os.open(
                    'readback.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd
                )
                with os.fdopen(handle, 'wb') as stream:
                    stream.write(result)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(fd)
            finally:
                os.close(fd)
        print(
            'NATIVE_MANAGED_SSH_IDENTITIES=PASS; install_ref='
            + install.evidence_ref
            + '; plan_ref='
            + verified.plan.fingerprint
            + '; temporary_authority=retired',
            flush=True,
        )


def read_intake(project, source, image, cluster):
    """Only actual protected readonly installer intake; no caller path."""
    try:
        if os.geteuid() != 1000 or os.getenv('KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY') != '1':
            raise _deny()
        fd = os.open(INTAKE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 1000
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o444)
                or info.st_nlink != 1
                or not os.fstatvfs(stream.fileno()).f_flag & os.ST_RDONLY
                or not 0 < info.st_size <= 65536
            ):
                raise _deny()
            raw = stream.read(65537)
        message = json.loads(raw)
        if canonical_statement(message) != raw:
            raise _deny()
        admission = ManagedSSHInstallRecovery(project, source, image, cluster, message)
        admission.validate()
        return admission
    except Exception:
        raise _deny() from None
