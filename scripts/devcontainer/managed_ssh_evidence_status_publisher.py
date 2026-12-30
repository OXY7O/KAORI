"""Root-owned networkless informational managed SSH status publisher."""

from __future__ import annotations

import fcntl
import os
import secrets
import stat
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.managed_ssh_evidence_status import SCHEMA, qualify_controller_status
from app.secrets_pki.issuer_authority import inspect_signed_authority
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.issuer_receipt import _read_public_install_file
from scripts.devcontainer.managed_ssh_evidence_plan import (
    managed_evidence_plan,
    select_role_plan_from_install,
    verify_managed_install_permit,
)


def _deny():
    return ValueError('Managed SSH evidence controller status publication refused.')


def publish_controller_status(
    *,
    selection: PublicationSelection,
    raw_install: bytes,
    project: str,
    connection_id: int,
    source: str,
    image: str,
    identity_pins: tuple[str, str],
    status: str,
    directory: Path,
    now: datetime,
) -> str:
    """Replace one informational heartbeat; exact immutable evidence untouched."""
    fd = None
    try:
        if os.geteuid() != 0 or status not in ('idle', 'preparing', 'attention', 'ready'):
            raise _deny()
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise _deny()
        fcntl.flock(fd, fcntl.LOCK_EX)
        pin = _read_public_install_file(fd, 'root.pub', 66)
        selection = select_role_plan_from_install(
            selection, raw_install, pin, project=project, connection_id=connection_id, now=now
        )
        plan = managed_evidence_plan(selection, project=project, connection_id=connection_id, now=now)
        install = verify_managed_install_permit(
            raw_install,
            pin,
            selection=selection,
            plan=plan,
            source=source,
            image=image,
            sign_identity_sha256=identity_pins[0],
            inspect_identity_sha256=identity_pins[1],
            now=now,
        )
        deployment = selection.native.deployment
        name = f'deployment-{deployment.scope.deployment_ref}.json'
        receipt = _read_public_install_file(fd, name, 16384)
        verified = inspect_signed_authority(receipt, pin, schema='kaori.secrets.issuer_deployment.v1', now=now)
        if install is None or verified is None or verified[3] != deployment.evidence_ref:
            raise _deny()
        value = dict(
            schema=SCHEMA,
            project=project,
            connection_id=connection_id,
            deployment_ref=deployment.scope.deployment_ref,
            key_sha256=deployment.transit.key_sha256,
            plan_ref=plan.fingerprint,
            install_ref=install.evidence_ref,
            source_sha=source,
            job_image=image,
            status=status,
            observed_at=now.isoformat(),
        )
        raw = canonical_statement(value)
        if qualify_controller_status(raw, selection, connection_id=connection_id, now=now) != value:
            raise _deny()
        target = f'managed-ssh-status-{connection_id}.json'
        try:
            previous = os.stat(target, dir_fd=fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(previous.st_mode)
                or previous.st_uid != 0
                or previous.st_mode & 0o022
                or previous.st_nlink != 1
            ):
                raise _deny()
        except FileNotFoundError:
            pass
        stage = '.managed-ssh-status-' + secrets.token_hex(16)
        try:
            with os.fdopen(
                os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444, dir_fd=fd), 'wb'
            ) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if (
                _read_public_install_file(fd, 'root.pub', 66) != pin
                or _read_public_install_file(fd, name, 16384) != receipt
            ):
                raise _deny()
            os.replace(stage, target, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            try:
                os.unlink(stage, dir_fd=fd)
            except FileNotFoundError:
                pass
        if _read_public_install_file(fd, target, 4096) != raw:
            raise _deny()
        return sha256(raw).hexdigest()
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
