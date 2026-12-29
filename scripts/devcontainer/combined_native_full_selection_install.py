"""Static full-mode selection from already admitted deployment and package.

No user request, token, approval or signing operation is added. The existing
protected installer derives this exact immutable private controller selector
from the admitted deployment and independently qualified installed sources.
Actual request/ACK still must be read and independently qualified at run time.
"""

from __future__ import annotations

import fcntl
import os
import posixpath
import stat
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_delivery import _file_identity
from scripts.devcontainer.combined_native_installation_package import NativeInstallationIntent
from scripts.devcontainer.combined_native_policy_review_install import (
    QualifiedNativePolicyReaderScope,
    qualify_native_policy_reader_scope,
)
from scripts.devcontainer.combined_native_policy_review_install import (
    _valid as _valid_policy_scope,
)
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope, _scope_valid
from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan, decode_combined_plan
from scripts.devcontainer.issuer_receipt import _write_once_public_receipt
from scripts.devcontainer.portable_docker import VOLUME, private_subpath

SCHEMA = 'kaori.automation.combined_native_full_selection.v1'
READER = Path('/run/kaori/combined-native-full-selection')
WRITER = Path('/run/kaori/combined-native-full-selection-writer')
_FILE = 'selection.json'
_LIMIT = 4096
_RELATIVE = 'combined-independent-witness/full-selection/'


@dataclass(frozen=True, slots=True, repr=False)
class FullNativeControllerSelection:
    scope: NativeWitnessScope
    deployment_fingerprint: str
    installation_intent_fingerprint: str
    public_package_fingerprint: str
    installation_fingerprint: str
    registry_fingerprint: str
    policy_generation: str
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False
    full_preflight_verified: bool = False


def _deny():
    return AutomationPilotDenied('Protected full-native installation selection unavailable or unqualified')


def _valid(value):
    return (
        type(value) is FullNativeControllerSelection
        and _scope_valid(value.scope)
        and all(
            _digest(v)
            for v in (
                value.deployment_fingerprint,
                value.installation_intent_fingerprint,
                value.public_package_fingerprint,
                value.installation_fingerprint,
                value.registry_fingerprint,
                value.policy_generation,
            )
        )
        and type(value.expires_at) is datetime
        and value.execution_authorized is value.mutation_authorized is value.full_preflight_verified is False
    )


def full_selection_record(deployment, policy, *, clock):
    """Exact static selector; not a request, ACK, native role or attempt permit."""
    try:
        if (
            type(deployment) is not CombinedDeploymentPlan
            or decode_combined_plan(deployment.encode()) != deployment
            or type(policy) is not QualifiedNativePolicyReaderScope
            or not _valid_policy_scope(policy)
            or not clock() < policy.expires_at
        ):
            raise _deny()
        artifact = deployment.artifact
        if (artifact.project, artifact.source, artifact.connection_id) != (
            policy.scope.project,
            policy.scope.source,
            policy.scope.connection_id,
        ):
            raise _deny()
        selected = FullNativeControllerSelection(
            policy.scope,
            deployment.fingerprint,
            policy.intent_fingerprint,
            policy.package_fingerprint,
            policy.installation_fingerprint,
            policy.registry_fingerprint,
            policy.policy_generation,
            policy.expires_at,
        )
        if not _valid(selected):
            raise _deny()
        return selected
    except Exception:
        raise _deny() from None


def selection_wire(selected):
    if not _valid(selected):
        raise _deny()
    d = asdict(selected)
    d['expires_at'] = selected.expires_at.isoformat()
    raw = canonical_statement({'schema': SCHEMA, 'mode': 'full_native_read_only', **d})
    if len(raw) > _LIMIT:
        raise _deny()
    return raw


def prepare_full_selection(*, expected_deployment, read_deployment, package_read_ports, read_role_mounts):
    """Installed-source and deployment readbacks, no signature or observation."""
    try:
        if read_deployment() != expected_deployment:
            raise _deny()

        def read():
            return qualify_native_policy_reader_scope(
                package_read_ports=package_read_ports, read_role_mounts=read_role_mounts
            )

        policy = read()
        selection = full_selection_record(expected_deployment, policy, clock=package_read_ports['clock'])
        if read() != policy or read_deployment() != expected_deployment:
            raise _deny()
        return selection
    except Exception:
        raise _deny() from None


def _subpath(project, intent_fingerprint):
    if not _digest(intent_fingerprint):
        raise _deny()
    return private_subpath(project, _RELATIVE + intent_fingerprint)


def full_selection_mount(intent, role):
    if (
        type(intent) is not NativeInstallationIntent
        or not _scope_valid(intent.scope)
        or role not in ('reader', 'writer')
    ):
        raise _deny()
    target = READER if role == 'reader' else WRITER
    mount = f'type=volume,source={VOLUME},volume-subpath={_subpath(intent.scope.project, intent.fingerprint)},volume-nocopy,target={target}'
    return mount + ',readonly' if role == 'reader' else mount


def _directory(selected, role):
    if not _valid(selected) or role not in ('reader', 'writer') or role == 'writer' and os.geteuid() != 0:
        raise _deny()
    target = READER if role == 'reader' else WRITER
    suffix = (
        '/volumes/' + VOLUME + '/_data/' + _subpath(selected.scope.project, selected.installation_intent_fingerprint)
    )
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    required, forbidden = ('ro', 'rw') if role == 'reader' else ('rw', 'ro')
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or required not in rows[0][5].split(',')
        or forbidden in rows[0][5].split(',')
        or target.resolve(strict=True) != target
    ):
        raise _deny()
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or bool(os.fstatvfs(fd).f_flag & os.ST_RDONLY) != (role == 'reader')
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_selection_file(directory_fd, *, readonly):
    """Actual public file is root-owned, even for the nonroot protected reader."""
    fd = os.open(_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
    with os.fdopen(fd, 'rb') as source:
        info = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o444
            or info.st_nlink != 1
            or info.st_dev != os.fstat(directory_fd).st_dev
            or not 0 < info.st_size <= _LIMIT
            or bool(os.fstatvfs(source.fileno()).f_flag & os.ST_RDONLY) != readonly
        ):
            raise _deny()
        raw = source.read(_LIMIT + 1)
        if len(raw) != info.st_size or _file_identity(os.fstat(source.fileno())) != _file_identity(info):
            raise _deny()
        return raw


def read_protected_full_selection(expected, *, clock):
    """Lightweight exact immutable reader, never accepts a caller-selected file."""
    fd = None
    try:
        raw = selection_wire(expected)
        if not clock() < expected.expires_at:
            raise _deny()
        fd = _directory(expected, 'reader')
        fcntl.flock(fd, fcntl.LOCK_SH)
        if (
            os.listdir(fd) != [_FILE]
            or _read_selection_file(fd, readonly=True) != raw
            or _read_selection_file(fd, readonly=True) != raw
            or os.listdir(fd) != [_FILE]
            or not clock() < expected.expires_at
        ):
            raise _deny()
        return expected
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def install_full_selection(*, expected_deployment, read_deployment, package_read_ports, read_role_mounts):
    """Create exact selector once; never writes an approval or starts deployment."""
    fd = None
    try:

        def current():
            return prepare_full_selection(
                expected_deployment=expected_deployment,
                read_deployment=read_deployment,
                package_read_ports=package_read_ports,
                read_role_mounts=read_role_mounts,
            )

        selected = current()
        raw = selection_wire(selected)
        fd = _directory(selected, 'writer')
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.listdir(fd):
            if os.listdir(fd) != [_FILE] or _read_selection_file(fd, readonly=False) != raw or current() != selected:
                raise _deny()
            return 'already-recorded'

        def verify():
            if current() != selected:
                raise _deny()

        recorded = _write_once_public_receipt(fd, _FILE, raw, verify)
        if (
            recorded != raw
            or current() != selected
            or os.listdir(fd) != [_FILE]
            or _read_selection_file(fd, readonly=False) != raw
        ):
            raise _deny()
        return 'published'
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
