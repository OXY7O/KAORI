"""Create-only public status from an independently qualified installed package.

No new signing key, proof, provider access, approval, or operational action.
A future separately admitted installer mounts only this public projection.
"""

from __future__ import annotations

import fcntl
import os
import stat
from dataclasses import asdict

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation import remote_combined_setup_status as status
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_delivery import read_public_package
from scripts.devcontainer.combined_native_installation_package import NativeInstallationIntent
from scripts.devcontainer.combined_native_witness_producer import _scope_valid
from scripts.devcontainer.issuer_receipt import _read_public_install_file, _write_once_public_receipt
from scripts.devcontainer.portable_docker import VOLUME, VOLUME_KEY, private_subpath


def _deny():
    return AutomationPilotDenied('Protected native setup status unavailable or unqualified')


def prepare_native_setup_status(*, package_read_ports, read_role_mounts):
    """Qualify actual protected package twice, not source lists supplied by UI."""
    try:
        if type(package_read_ports) is not dict or set(package_read_ports) != {
            'intent',
            'expected_fingerprint',
            'read_approval',
            'read_scope',
            'read_custody',
            'read_custody_origin',
            'qualify_custody_origin',
            'read_owner_authorities',
            'read_native_pin',
            'read_provider_source',
            'read_policy_generation',
            'clock',
        }:
            raise _deny()
        package = read_public_package(**package_read_ports)
        registry, installation = package.registry, package.installation
        if (
            len({r.source_fingerprint for r in registry.registrations}) != len(registry.registrations)
            or read_role_mounts() != dict(package.topology.roles)
            or read_public_package(**package_read_ports) != package
            or read_role_mounts() != dict(package.topology.roles)
        ):
            raise _deny()
        raw = canonical_statement(
            {
                'schema': status.SCHEMA,
                'scope': asdict(installation.scope),
                'intent_fingerprint': package.intent.fingerprint,
                'package_fingerprint': package_read_ports['expected_fingerprint'],
                'installation_fingerprint': installation.fingerprint,
                'registry_fingerprint': registry.fingerprint,
                'policy_generation': package.topology.policy_generation,
                'registered': sorted(r.purpose for r in registry.registrations),
                'unavailable': sorted(registry.unavailable),
                'issued_at': max(installation.issued_at, registry.issued_at).isoformat(),
                'expires_at': min(installation.expires_at, registry.expires_at).isoformat(),
                'execution_authorized': False,
                'mutation_authorized': False,
                'full_preflight_verified': False,
            }
        )
        status.parse_setup_status(raw)
        return raw
    except Exception:
        raise _deny() from None


def _subpath(intent):
    if (
        type(intent) is not NativeInstallationIntent
        or not _scope_valid(intent.scope)
        or not _digest(intent.fingerprint)
    ):
        raise _deny()
    return private_subpath(intent.scope.project, status.RELATIVE + intent.fingerprint)


def setup_status_mount(intent, role):
    if role not in ('reader', 'writer'):
        raise _deny()
    target = status.READER if role == 'reader' else status.WRITER
    arg = f'type=volume,source={VOLUME},volume-subpath={_subpath(intent)},volume-nocopy,target={target}'
    return arg + ',readonly' if role == 'reader' else arg


def read_installed_setup_status(*, package_read_ports, read_role_mounts):
    """Independent read-only installer readback before workspace attachment."""
    try:
        raw = prepare_native_setup_status(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)
        intent = package_read_ports['intent']
        directory = status.require_setup_mount(intent.scope.project, intent.fingerprint, role='reader')
        if (
            os.listdir(directory) != [status.FILE]
            or status.read_authority_file(directory, status.FILE, max_bytes=status.LIMIT) != raw
            or prepare_native_setup_status(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)
            != raw
            or status.read_authority_file(directory, status.FILE, max_bytes=status.LIMIT) != raw
            or os.listdir(directory) != [status.FILE]
        ):
            raise _deny()
        status.require_setup_mount(intent.scope.project, intent.fingerprint, role='reader')
        return raw
    except Exception:
        raise _deny() from None


def setup_status_workspace_fragment(*, package_read_ports, read_role_mounts):
    """Workspace-only redacted setup status mount, no actual Compose apply."""
    before = read_installed_setup_status(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)
    intent = package_read_ports['intent']
    fragment = {
        'services': {
            'workspace': {
                'volumes': [
                    {
                        'type': 'volume',
                        'source': VOLUME_KEY,
                        'target': str(status.READER),
                        'read_only': True,
                        'volume': {'nocopy': True, 'subpath': _subpath(intent)},
                    }
                ]
            }
        },
        'volumes': {VOLUME_KEY: {'external': True, 'name': VOLUME}},
    }
    if read_installed_setup_status(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts) != before:
        raise _deny()
    return fragment


def install_native_setup_status(*, package_read_ports, read_role_mounts):
    """Create one immutable public record for the exact installed generation."""
    fd = None
    try:
        if os.geteuid() != 0:
            raise _deny()
        intent = package_read_ports['intent']
        _subpath(intent)

        def current():
            return prepare_native_setup_status(package_read_ports=package_read_ports, read_role_mounts=read_role_mounts)

        raw = current()
        directory = status.require_setup_mount(intent.scope.project, intent.fingerprint, role='writer')
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or os.fstatvfs(fd).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.listdir(fd):
            if (
                os.listdir(fd) != [status.FILE]
                or _read_public_install_file(fd, status.FILE, status.LIMIT) != raw
                or current() != raw
            ):
                raise _deny()
            return 'already-recorded'

        def verify():
            if current() != raw:
                raise _deny()
            status.require_setup_mount(intent.scope.project, intent.fingerprint, role='writer')

        recorded = _write_once_public_receipt(fd, status.FILE, raw, verify)
        if (
            recorded != raw
            or os.listdir(fd) != [status.FILE]
            or current() != raw
            or _read_public_install_file(fd, status.FILE, status.LIMIT) != raw
        ):
            raise _deny()
        return 'published'
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
