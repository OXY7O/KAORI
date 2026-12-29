"""Independent source upgrade binding for immutable historical SSH receipt.

A new source/image never rewrites the earlier enrollment receipt. The
installer signs a strictly public binding after exact current enrolled
metadata and role plan are qualified. The runtime re-reads the unchanged
receipt and independently signed binding; no provider or material access.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


def _deny():
    return ValueError('Managed SSH historical receipt binding refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


@dataclass(frozen=True, slots=True, repr=False)
class Receipt:
    name: str
    ref: str
    source: str
    image: str
    cluster: str
    record: str
    created_at: str


def read_receipt(path):
    """Bounded no-follow read of the original protected UID receipt."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or not 0 < info.st_size <= 512
            ):
                raise _deny()
            raw = stream.read(513)
        fields = raw.decode('ascii').split()
        if len(fields) != 8 or raw != (' '.join(fields) + '\n').encode('ascii'):
            raise _deny()
        source, image, cluster, record, digest, mode, version, created = fields
        timestamp = created.removeprefix('created_at=')
        if (
            not _hex(source, 40)
            or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
            or str(UUID(cluster)) != cluster
            or str(UUID(record)) != record
            or not _hex(digest)
            or (mode, version) != ('create', 'version=1')
            or not created.startswith('created_at=')
            or re.fullmatch(r'[0-9T:.Z-]{27}', timestamp) is None
            or datetime.fromisoformat(timestamp).strftime('%Y-%m-%dT%H:%M:%S.%fZ') != timestamp
            or path.name != f'local-ssh-enrollment-{record}-{digest}.verified'
        ):
            raise _deny()
        return Receipt(path.name, sha256(raw).hexdigest(), source, image, cluster, record, timestamp)
    except Exception:
        raise _deny() from None


def _fields(issuer, install, receipt):
    if (
        type(receipt) is not Receipt
        or receipt.cluster != issuer.cluster_id
        or not _hex(receipt.ref)
        or not _hex(install.install_ref)
        or not _hex(install.plan_ref)
    ):
        raise _deny()
    return dict(
        schema='kaori.local.managed_ssh_receipt_binding.v1',
        state='active',
        purpose='bind-existing-enrolled-ssh-receipt',
        project=issuer.project,
        connection_id=issuer.connection_id,
        source_sha=issuer.source_sha,
        job_image=issuer.job_image,
        cluster_id=issuer.cluster_id,
        install_ref=install.install_ref,
        plan_ref=install.plan_ref,
        receipt_name=receipt.name,
        receipt_ref=receipt.ref,
        enrolled_source_sha=receipt.source,
        enrolled_job_image=receipt.image,
        record_id=receipt.record,
        created_at=receipt.created_at,
    )


def binding_payload(issuer, install, receipt, bundle, *, now):
    """Prepare a public binding only from the current qualified installer selection."""
    try:
        value = json.loads(bundle)
        selector = value['selector']
        credential = selector['credential']
        if (
            canonical_statement(value) != bundle
            or value['schema'] != 'kaori.local.ssh_evidence_intake.v1'
            or value['connection_id'] != issuer.connection_id
            or selector['deployment_ref'] != issuer.deployment_ref
            or selector['provider_key'] != 'openbao'
            or credential['version'] != 1
            or credential['provider_namespace'] != ''
            or credential['mount'] != 'kaori-automation'
            or value['path'] != 'ssh-enrollment/' + receipt.record
            or datetime.fromisoformat(credential['provider_created_time']) != datetime.fromisoformat(receipt.created_at)
            or sha256(bytes.fromhex(value['verification_key'])).hexdigest() != issuer.key_sha256
            or not datetime.fromisoformat(value['issued_at']) <= now < datetime.fromisoformat(value['expires_at'])
            or not now < install.expires_at
            or now.utcoffset() != timedelta(0)
        ):
            raise _deny()
        return {
            **_fields(issuer, install, receipt),
            'issued_at': now.isoformat(),
            'expires_at': install.expires_at.isoformat(),
        }
    except Exception:
        raise _deny() from None


def verify_binding(raw, pin, issuer, install, receipt, *, now):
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
        body = value['payload']
        issued = datetime.fromisoformat(body['issued_at'])
        expiry = datetime.fromisoformat(body['expires_at'])
        if (
            issued.utcoffset() != timedelta(0)
            or expiry.utcoffset() != timedelta(0)
            or not issued <= now < expiry == install.expires_at
            or expiry - issued > timedelta(days=30)
            or body
            != {**_fields(issuer, install, receipt), 'issued_at': issued.isoformat(), 'expires_at': expiry.isoformat()}
        ):
            raise _deny()
        openssl = shutil.which('openssl')
        if openssl is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-managed-ssh-receipt-') as directory:
            folder = Path(directory)
            (folder / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
            (folder / 'statement').write_bytes(canonical_statement(body))
            (folder / 'signature').write_bytes(bytes.fromhex(value['signature']))
            result = subprocess.run(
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
            if result.returncode:
                raise _deny()
        return receipt
    except Exception:
        raise _deny() from None
