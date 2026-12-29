"""Independent installer retirement evidence for source-only upgrades.

Historical installation receipt is not proof of current provider authority.
An exact stable role scope and read-only local key health may be rebound to
a separately signed current issuer install. Runtime still independently
qualifies native role metadata and exact owner request before each attempt.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_protocol import canonical_statement

SCHEMA = 'kaori.local.managed_ssh_install_readback.v1'


def _deny():
    return ValueError('Managed SSH installer retirement readback refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _fields(issuer, installation):
    return dict(
        schema=SCHEMA,
        project=issuer.project,
        connection_id=issuer.connection_id,
        source_sha=issuer.source_sha,
        job_image=issuer.job_image,
        cluster_id=issuer.cluster_id,
        deployment_ref=issuer.deployment_ref,
        key_sha256=issuer.key_sha256,
        install_ref=installation.install_ref,
        plan_ref=installation.plan_ref,
        identity_pins=list(installation.identity_pins),
    )


def native_payload(issuer, installation, result, *, now):
    expected = {
        'schema': 'kaori.local.managed_ssh_native_installed.v1',
        'install_ref': installation.install_ref,
        'plan_ref': installation.plan_ref,
        'temporary_authority': 'retired',
    }
    if result != expected or now.utcoffset() != timedelta(0) or not now < installation.expires_at:
        raise _deny()
    return {
        **_fields(issuer, installation),
        'kind': 'native',
        'native_source': issuer.source_sha,
        'native_readback_ref': sha256(canonical_statement(result)).hexdigest(),
        'issued_at': now.isoformat(),
    }


def rebound_payload(issuer, installation, origin_raw, origin, *, now):
    """Root signer explicitly attests reuse of an independently verified native record."""
    if origin['kind'] != 'native' or now.utcoffset() != timedelta(0) or not now < installation.expires_at:
        raise _deny()
    expected = _fields(issuer, installation)
    for k in ('project', 'connection_id', 'cluster_id', 'deployment_ref', 'key_sha256', 'plan_ref', 'identity_pins'):
        if origin.get(k) != expected[k]:
            raise _deny()
    return {
        **expected,
        'kind': 'rebind',
        'native_source': origin['source_sha'],
        'native_readback_ref': sha256(origin_raw).hexdigest(),
        'issued_at': now.isoformat(),
    }


def verify_record(raw, pin, issuer, installation, *, now):
    """Verify exact historical root-signed record at its installation time."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 16384 or type(pin) is not bytes or len(pin) != 32:
            raise _deny()
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != {'payload', 'signature'}
            or canonical_statement(value) != raw
            or not _hex(value['signature'], 128)
        ):
            raise _deny()
        data = value['payload']
        expected = _fields(issuer, installation)
        issued = datetime.fromisoformat(data['issued_at'])
        if (
            type(data) is not dict
            or set(data) != set(expected) | {'kind', 'native_source', 'native_readback_ref', 'issued_at'}
            or any(data.get(k) != v for k, v in expected.items())
            or data['kind'] not in ('native', 'rebind')
            or not _hex(data['native_source'], 40)
            or not _hex(data['native_readback_ref'])
            or issued.utcoffset() != timedelta(0)
            or issued.isoformat() != data['issued_at']
            or not issued <= now
            or not issued < installation.expires_at
            or (data['kind'] == 'native' and data['native_source'] != issuer.source_sha)
        ):
            raise _deny()
        openssl = shutil.which('openssl')
        if openssl is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-managed-ssh-readback-') as directory:
            folder = Path(directory)
            (folder / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
            (folder / 'statement').write_bytes(canonical_statement(data))
            (folder / 'signature').write_bytes(bytes.fromhex(value['signature']))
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
        return data
    except Exception:
        raise _deny() from None
