"""Host-only managed SSH installation custody and explicit activation.

Uses the existing independent host trust pin. An absent or incomplete
installation cannot enable the controller. Read-only runtime requalifies the
same exact signed permit, existing issuer installation and activation marker.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_host_controller import _directory_fd, _read, verify_install_permit
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_install_readback import verify_record
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import verify_binding


def _deny():
    return ValueError('Managed SSH host installation not qualified; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _time(value):
    t = datetime.fromisoformat(value)
    if t.utcoffset() != timedelta(0) or t.isoformat() != value:
        raise _deny()
    return t


@dataclass(frozen=True, slots=True, repr=False)
class HostInstallation:
    raw: bytes
    install_ref: str
    plan_ref: str
    identity_pins: tuple[str, str]
    expires_at: datetime
    receipt_binding_ref: str | None = None
    native_readback_ref: str | None = None


def verify_installation(raw, pin, issuer, *, now):
    """Verify exact independent scope, not a provider role or request grant."""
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
        value = envelope['payload']
        expected = dict(
            schema='kaori.local.managed_ssh_evidence_install.v1',
            state='active',
            purpose='publish-typed-public-ssh-evidence',
            project=issuer.project,
            connection_id=issuer.connection_id,
            source_sha=issuer.source_sha,
            job_image=issuer.job_image,
            key_sha256=issuer.key_sha256,
        )
        if (
            type(value) is not dict
            or set(value)
            != set(expected)
            | {'plan_fingerprint', 'sign_identity_sha256', 'inspect_identity_sha256', 'issued_at', 'expires_at'}
            or any(value.get(k) != v for k, v in expected.items())
            or type(value['connection_id']) is not int
            or not all(_hex(value[k]) for k in ('plan_fingerprint', 'sign_identity_sha256', 'inspect_identity_sha256'))
            or value['sign_identity_sha256'] == value['inspect_identity_sha256']
        ):
            raise _deny()
        issued, expires = _time(value['issued_at']), _time(value['expires_at'])
        if not issued <= now < expires or expires - issued > timedelta(days=30):
            raise _deny()
        openssl = shutil.which('openssl')
        if openssl is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-managed-ssh-public-') as directory:
            folder = Path(directory)
            (folder / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
            (folder / 'statement').write_bytes(canonical_statement(value))
            (folder / 'signature').write_bytes(bytes.fromhex(envelope['signature']))
            checked = subprocess.run(
                [
                    openssl,
                    'pkeyutl',
                    '-verify',
                    '-pubin',
                    '-keyform',
                    'DER',
                    '-inkey',
                    str(folder / 'pin.der'),
                    '-rawin',
                    '-in',
                    str(folder / 'statement'),
                    '-sigfile',
                    str(folder / 'signature'),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                check=False,
            )
            if checked.returncode:
                raise _deny()
        return HostInstallation(
            raw,
            sha256(raw).hexdigest(),
            value['plan_fingerprint'],
            (value['sign_identity_sha256'], value['inspect_identity_sha256']),
            expires,
        )
    except Exception:
        raise _deny() from None


def _names(issuer):
    if not _hex(issuer.source_sha, 40):
        raise _deny()
    return f'managed-ssh-evidence-{issuer.source_sha}.json', f'managed-ssh-evidence-active-{issuer.source_sha}.json'


def _activation(issuer, installation):
    if not _hex(installation.receipt_binding_ref) or not _hex(installation.native_readback_ref):
        raise _deny()
    return canonical_statement(
        dict(
            schema='kaori.local.managed_ssh_activation.v1',
            project=issuer.project,
            source_sha=issuer.source_sha,
            install_ref=installation.install_ref,
            plan_ref=installation.plan_ref,
            receipt_binding_ref=installation.receipt_binding_ref,
            native_readback_ref=installation.native_readback_ref,
        )
    )


def _binding_name(issuer):
    if not _hex(issuer.source_sha, 40):
        raise _deny()
    return f'managed-ssh-evidence-receipt-{issuer.source_sha}.json'


def _readback_name(issuer):
    if not _hex(issuer.source_sha, 40):
        raise _deny()
    return f'managed-ssh-evidence-readback-{issuer.source_sha}.json'


def read_installation(directory, pin, issuer, *, now):
    """Absent or unactivated means not available; tampering refuses."""
    name, active = _names(issuer)
    fd = _directory_fd(directory)
    try:
        try:
            raw = _read(fd, name, 16384)
        except FileNotFoundError:
            try:
                _read(fd, active, 1024)
            except FileNotFoundError:
                return None
            raise _deny()
        install = verify_installation(raw, pin, issuer, now=now)
        try:
            marker = _read(fd, active, 1024)
        except FileNotFoundError:
            return None
        binding_raw = _read(fd, _binding_name(issuer), 16384)
        native_raw = _read(fd, _readback_name(issuer), 16384)
        verify_record(native_raw, pin, issuer, install, now=now)
        install = replace(
            install,
            receipt_binding_ref=sha256(binding_raw).hexdigest(),
            native_readback_ref=sha256(native_raw).hexdigest(),
        )
        if marker != _activation(issuer, install):
            raise _deny()
        return install
    finally:
        os.close(fd)


def _write_once(fd, name, expected):
    try:
        if _read(fd, name, 16384) != expected:
            raise _deny()
        return
    except FileNotFoundError:
        pass
    stage = '.managed-ssh-' + secrets.token_hex(16)
    handle = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(expected)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(stage, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
            os.fsync(fd)
        except FileExistsError:
            pass
    finally:
        os.unlink(stage, dir_fd=fd)
    if _read(fd, name, 16384) != expected:
        raise _deny()


def verify_bound_receipt(directory, pin, issuer, installation, receipt, *, now):
    """Runtime independently verifies exact unchanged signed receipt binding."""
    try:
        fd = _directory_fd(directory)
        try:
            raw = _read(fd, _binding_name(issuer), 16384)
        finally:
            os.close(fd)
        if sha256(raw).hexdigest() != installation.receipt_binding_ref:
            raise _deny()
        return verify_binding(raw, pin, issuer, installation, receipt, now=now)
    except Exception:
        raise _deny() from None


def read_prepared_installation(directory, pin, issuer, receipt, *, now):
    """Installer health checks before activation, never grants proof authority."""
    name, _ = _names(issuer)
    fd = _directory_fd(directory)
    try:
        installation = verify_installation(_read(fd, name, 16384), pin, issuer, now=now)
        binding_raw = _read(fd, _binding_name(issuer), 16384)
        verify_binding(binding_raw, pin, issuer, installation, receipt, now=now)
        native_raw = _read(fd, _readback_name(issuer), 16384)
        verify_record(native_raw, pin, issuer, installation, now=now)
        return replace(
            installation,
            receipt_binding_ref=sha256(binding_raw).hexdigest(),
            native_readback_ref=sha256(native_raw).hexdigest(),
        )
    finally:
        os.close(fd)


def prepare_bound_installation(directory, pin, issuer, raw, binding_raw, native_raw, receipt, *, readback, now):
    """Installer-only immutable preparation; service remains unactivated."""
    installation = verify_installation(raw, pin, issuer, now=now)
    verify_binding(binding_raw, pin, issuer, installation, receipt, now=now)
    verify_record(native_raw, pin, issuer, installation, now=now)
    installation = replace(
        installation,
        receipt_binding_ref=sha256(binding_raw).hexdigest(),
        native_readback_ref=sha256(native_raw).hexdigest(),
    )
    if readback(installation) is not True:
        raise _deny()
    name, _ = _names(issuer)
    fd = _directory_fd(directory)
    try:
        _write_once(fd, name, raw)
        _write_once(fd, _binding_name(issuer), binding_raw)
        _write_once(fd, _readback_name(issuer), native_raw)
        if readback(installation) is not True:
            raise _deny()
    finally:
        os.close(fd)
    return installation


def activate_bound_installation(directory, pin, issuer, receipt, *, health, service_active, now):
    """Activate only exact prepared custody and verified running service."""
    installation = read_prepared_installation(directory, pin, issuer, receipt, now=now)
    if health(installation) is not True or service_active() is not True:
        raise _deny()
    _, active = _names(issuer)
    fd = _directory_fd(directory)
    try:
        _write_once(fd, active, _activation(issuer, installation))
    finally:
        os.close(fd)
    if read_installation(directory, pin, issuer, now=now) != installation:
        raise _deny()
    return installation


def existing_native_role_origin(directory, pin, issuer, receipt, *, now):
    """Read the actual activated native plan for reuse; never select an archive by age.

    The returned signed installation is historical naming evidence only. Every
    current-source role, native readback and permit is still requalified by the
    normal installer before activation. Ambiguous distinct origins hold.
    """
    fd = _directory_fd(directory)
    try:
        entries = os.listdir(fd)
        if len(entries) > 4096:
            raise _deny()
        matches = []
        historical = False
        for name in entries:
            match = re.fullmatch(r'managed-ssh-evidence-readback-([a-f0-9]{40})\.json', name)
            if match is None:
                continue
            source = match[1]
            if source != issuer.source_sha:
                historical = True
            raw = _read(fd, name, 16384)
            payload = json.loads(raw)['payload']
            if payload.get('kind') != 'native':
                continue
            historical_now = _time(payload['issued_at'])
            if historical_now > now:
                raise _deny()
            old = verify_install_permit(
                _read(fd, f'managed-issuer-{source}.json', 16384),
                pin,
                project=issuer.project,
                source=source,
                now=historical_now,
            )
            for field in (
                'project',
                'connection_id',
                'cluster_id',
                'deployment_ref',
                'key_sha256',
                'issuer_instance_id',
                'source_owner_id',
                'checker_id',
                'key_version',
            ):
                if getattr(old, field) != getattr(issuer, field):
                    raise _deny()
            installed = read_installation(directory, pin, old, now=historical_now)
            if installed is None:
                if source == issuer.source_sha:
                    # Same-source prepared recovery is separately qualified;
                    # it has not established an activated historical origin.
                    continue
                raise _deny()
            verify_bound_receipt(directory, pin, old, installed, receipt, now=historical_now)
            verified = verify_record(raw, pin, old, installed, now=historical_now)
            if verified['kind'] != 'native' or installed.native_readback_ref != sha256(raw).hexdigest():
                raise _deny()
            matches.append((historical_now, installed))
        if not matches:
            if historical:
                raise _deny()
            return None
        if len({(install.plan_ref, install.identity_pins) for _, install in matches}) != 1:
            raise _deny()
        return max(matches, key=lambda pair: pair[0])[1].raw
    except Exception:
        raise _deny() from None
    finally:
        os.close(fd)


def find_native_origin(directory, pin, issuer, installation, receipt, *, now):
    """Reuse only an activated, independently signed exact historical native install.

    This is historical installer evidence, not live trust or material access.
    An exact current plan and key pair is mandatory; runtime must recheck
    current native role metadata before any proof operation.
    """
    try:
        fd = _directory_fd(directory)
        try:
            entries = os.listdir(fd)
            if len(entries) > 4096:
                raise _deny()
            matches = []
            for name in entries:
                match = re.fullmatch(r'managed-ssh-evidence-readback-([a-f0-9]{40})\.json', name)
                if match is None or match[1] == issuer.source_sha:
                    continue
                raw = _read(fd, name, 16384)
                payload = json.loads(raw)['payload']
                if payload.get('kind') != 'native' or payload.get('plan_ref') != installation.plan_ref:
                    continue
                # If this exact scope has historical evidence, never silently
                # substitute newly generated keys or fall back to root recovery.
                if payload.get('identity_pins') != list(installation.identity_pins):
                    raise _deny()
                historical_now = _time(payload['issued_at'])
                if historical_now > now:
                    raise _deny()
                prior_raw = _read(fd, f'managed-issuer-{match[1]}.json', 16384)
                old = verify_install_permit(prior_raw, pin, project=issuer.project, source=match[1], now=historical_now)
                for field in (
                    'project',
                    'connection_id',
                    'cluster_id',
                    'deployment_ref',
                    'key_sha256',
                    'issuer_instance_id',
                    'source_owner_id',
                    'checker_id',
                    'key_version',
                ):
                    if getattr(old, field) != getattr(issuer, field):
                        raise _deny()
                old_install = read_installation(directory, pin, old, now=historical_now)
                if (
                    old_install is None
                    or old_install.plan_ref != installation.plan_ref
                    or old_install.identity_pins != installation.identity_pins
                ):
                    raise _deny()
                verify_bound_receipt(directory, pin, old, old_install, receipt, now=historical_now)
                origin = verify_record(raw, pin, old, old_install, now=historical_now)
                if old_install.native_readback_ref != sha256(raw).hexdigest() or origin['kind'] != 'native':
                    raise _deny()
                matches.append((historical_now, raw, origin))
            if not matches:
                return None
            _, raw, origin = max(matches, key=lambda match: match[0])
            return raw, origin
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None


def prepared_exists(directory, issuer):
    """An interrupted partial installation holds; never silently reissue."""
    name, active = _names(issuer)
    fd = _directory_fd(directory)
    try:
        present = []
        for item in (name, _binding_name(issuer), _readback_name(issuer), active):
            try:
                _read(fd, item, 16384)
                present.append(True)
            except FileNotFoundError:
                present.append(False)
        if any(present) and not all(present[:3]):
            raise _deny()
        return all(present[:3])
    finally:
        os.close(fd)


def historical_plan_exists(directory, plan_ref):
    """Existing matching retirement record prevents any key recreation."""
    if not _hex(plan_ref):
        raise _deny()
    fd = _directory_fd(directory)
    try:
        entries = os.listdir(fd)
        if len(entries) > 4096:
            raise _deny()
        for name in entries:
            if re.fullmatch(r'managed-ssh-evidence-readback-[a-f0-9]{40}\.json', name):
                data = json.loads(_read(fd, name, 16384))['payload']
                if data.get('plan_ref') == plan_ref:
                    return True
        return False
    finally:
        os.close(fd)
