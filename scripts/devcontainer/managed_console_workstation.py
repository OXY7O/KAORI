"""Bind a protected Workstation native read to the existing receipt producer.

The deployment supplies the authenticated asset registration, protected
guest-identity context and a supervised SDK process. No live enrollment,
credential lookup implementation, scheduler, or generic HTTP entry point.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.ssh_host_key import qualify_ed25519_host_key
from scripts.devcontainer.managed_console_provider import NativeConsoleReadback
from scripts.devcontainer.workstation_vix import VixSdk, VixUnavailable, file_digest


@dataclass(frozen=True, slots=True, repr=False)
class WorkstationAsset:
    vmx_path: Path
    vmx_sha256: str
    sdk_path: Path
    sdk_sha256: str


def _ref(fields):
    return hashlib.sha256(canonical_statement(fields)).hexdigest()


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def workstation_asset_ref(asset):
    if type(asset) is not WorkstationAsset or not _digest(asset.vmx_sha256):
        raise VixUnavailable('Native asset enrollment unavailable.')
    if not asset.vmx_path.is_absolute() or asset.vmx_path.suffix.lower() != '.vmx':
        raise VixUnavailable('Native asset enrollment unavailable.')
    return _ref(
        dict(
            schema='kaori.workstation.asset.v1', path=os.path.normcase(str(asset.vmx_path)), vmx_sha256=asset.vmx_sha256
        )
    )


def workstation_source_ref(asset):
    if type(asset) is not WorkstationAsset or not _digest(asset.sdk_sha256):
        raise VixUnavailable('Native source enrollment unavailable.')
    if not asset.sdk_path.is_absolute() or asset.sdk_path.name.lower() != 'vix.dll':
        raise VixUnavailable('Native source enrollment unavailable.')
    from scripts.devcontainer import workstation_vix

    return _ref(
        dict(
            schema='kaori.workstation.provider.v1',
            sdk_path=os.path.normcase(str(asset.sdk_path)),
            sdk_sha256=asset.sdk_sha256,
            adapter_sha256=file_digest(Path(__file__).resolve(), maximum=1024 * 1024),
            driver_sha256=file_digest(Path(workstation_vix.__file__).resolve(), maximum=1024 * 1024),
        )
    )


def _public_key(raw):
    # OpenSSH public files may contain one optional printable comment.
    # Never return that comment or arbitrary guest output to the controller.
    if type(raw) is not bytes or len(raw) > 1024 or b'\x00' in raw:
        raise VixUnavailable('Native public key unavailable.')
    try:
        line = raw.decode('ascii').removesuffix('\n').removesuffix('\r')
        if not line or any(ord(x) < 32 or ord(x) > 126 for x in line):
            raise ValueError()
        fields = line.split(' ', 2)
        if len(fields) < 2:
            raise ValueError()
        normalized = ' '.join(fields[:2])
        blob = base64.b64decode(fields[1], validate=True)
        digest = 'sha256:' + hashlib.sha256(blob).hexdigest()
        if qualify_ed25519_host_key(normalized, expected_digest=digest) is None:
            raise ValueError()
        return normalized
    except (ValueError, UnicodeError):
        raise VixUnavailable('Native public key unavailable.') from None


def read_workstation_public_key(
    *,
    asset,
    native_asset_ref,
    provider_source_ref,
    deadline,
    clock,
    read_identity,
    scratch,
    sdk_factory=VixSdk,
    request_current=None,
):
    """One exact read through the provider-only credential lease; never retry."""
    try:

        def current():
            now = clock()
            return (
                (request_current is None or request_current() is True)
                and now.utcoffset() == timedelta(0)
                and deadline.utcoffset() == timedelta(0)
                and now < deadline
                and workstation_asset_ref(asset) == native_asset_ref
                and workstation_source_ref(asset) == provider_source_ref
                and file_digest(asset.vmx_path, maximum=2 * 1024 * 1024) == asset.vmx_sha256
                and file_digest(asset.sdk_path, maximum=64 * 1024 * 1024) == asset.sdk_sha256
            )

        if not current():
            raise VixUnavailable('Native asset or source not current.')
        sdk = sdk_factory(asset.sdk_path, asset.sdk_sha256)
        if not current():
            raise VixUnavailable('Native source not current.')
        with read_identity(native_asset_ref) as (user, secret):
            try:
                if not current():
                    raise VixUnavailable('Native asset not current.')
                raw = sdk.observe_public_key(asset.vmx_path, user=user, secret=secret, current=current, scratch=scratch)
            finally:
                if type(secret) is bytearray:
                    secret[:] = b'\0' * len(secret)
        key = _public_key(raw)
        if not current():
            raise VixUnavailable('Native read not current.')
        return NativeConsoleReadback(native_asset_ref, provider_source_ref, key, clock())
    except Exception:
        raise VixUnavailable('Native Workstation observation refused.') from None
