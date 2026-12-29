"""Independent metadata installer retirement evidence; source rebind only."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer.managed_issuer_host_controller import (
    _directory_fd,
    _read,
    sign_with_existing_host_key,
    verify_install_permit,
)
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_host_installation import (
    _write_once,
    read_installation,
    verify_bound_receipt,
)
from scripts.devcontainer.managed_ssh_metadata_plan import verify_metadata_permit

SCHEMA = 'kaori.local.managed_ssh_metadata_readback.v1'


def _deny():
    return ValueError('Managed SSH metadata retirement readback refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _fields(issuer, receipt, permit, proof):
    return dict(
        schema=SCHEMA,
        project=issuer.project,
        source_sha=issuer.source_sha,
        job_image=issuer.job_image,
        issuer_install_ref=issuer.evidence_ref,
        cluster=issuer.cluster_id,
        receipt_ref=receipt.ref,
        metadata_ref=permit.evidence_ref,
        plan_ref=permit.plan.fingerprint,
        identity_pin=permit.identity_pin,
        proof_ref=proof.install_ref,
        proof_plan=proof.plan_ref,
    )


def native_payload(issuer, receipt, permit, proof, result, *, now):
    if (
        type(result) is not dict
        or set(result)
        != {'schema', 'session_ref', 'metadata_ref', 'metadata_plan', 'proof_ref', 'proof_plan', 'temporary_authority'}
        or result['schema'] != 'kaori.local.managed_ssh_combined_installed.v1'
        or not _hex(result['session_ref'])
        or result['metadata_ref'] != permit.evidence_ref
        or result['metadata_plan'] != permit.plan.fingerprint
        or result['proof_ref'] != proof.install_ref
        or result['proof_plan'] != proof.plan_ref
        or result['temporary_authority'] != 'retired'
        or now.utcoffset() != timedelta(0)
        or not now < permit.expires_at
    ):
        raise _deny()
    return {
        **_fields(issuer, receipt, permit, proof),
        'kind': 'native',
        'native_source': issuer.source_sha,
        'native_readback_ref': sha256(canonical_statement(result)).hexdigest(),
        'issued_at': now.isoformat(),
    }


def rebound_payload(issuer, receipt, permit, proof, origin_raw, origin, *, now):
    if origin['kind'] != 'native' or now.utcoffset() != timedelta(0) or not now < permit.expires_at:
        raise _deny()
    expected = _fields(issuer, receipt, permit, proof)
    for field in ('project', 'cluster', 'receipt_ref', 'plan_ref', 'identity_pin', 'proof_plan'):
        if origin.get(field) != expected[field]:
            raise _deny()
    return {
        **expected,
        'kind': 'rebind',
        'native_source': origin['source_sha'],
        'native_readback_ref': sha256(origin_raw).hexdigest(),
        'issued_at': now.isoformat(),
    }


def verify_record(raw, pin, issuer, receipt, permit, proof, *, now):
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
        data = envelope['payload']
        expected = _fields(issuer, receipt, permit, proof)
        issued = datetime.fromisoformat(data['issued_at'])
        if (
            set(data) != set(expected) | {'kind', 'native_source', 'native_readback_ref', 'issued_at'}
            or any(data.get(k) != v for k, v in expected.items())
            or data['kind'] not in ('native', 'rebind')
            or not _hex(data['native_source'], 40)
            or not _hex(data['native_readback_ref'])
            or issued.utcoffset() != timedelta(0)
            or issued.isoformat() != data['issued_at']
            or not issuer.issued_at <= issued <= now
            or not issued < permit.expires_at
            or (data['kind'] == 'native' and data['native_source'] != issuer.source_sha)
        ):
            raise _deny()
        exe = shutil.which('openssl')
        if exe is None:
            raise _deny()
        with tempfile.TemporaryDirectory(prefix='kaori-ssh-metadata-readback-') as temp:
            folder = Path(temp)
            (folder / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
            (folder / 'statement').write_bytes(canonical_statement(data))
            (folder / 'signature').write_bytes(bytes.fromhex(envelope['signature']))
            result = subprocess.run(
                [
                    exe,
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
                check=False,
                timeout=10,
            )
            if result.returncode:
                raise _deny()
        return data
    except Exception:
        raise _deny() from None


def _names(source):
    if not _hex(source, 40):
        raise _deny()
    return f'managed-ssh-metadata-permit-{source}.json', f'managed-ssh-metadata-readback-{source}.json'


def read_bound(directory, pin, issuer, receipt, proof, *, now):
    """Absent is a safe hold; partial or modified files refuse."""
    fd = _directory_fd(directory)
    try:
        permit_name, record_name = _names(issuer.source_sha)
        try:
            raw = _read(fd, permit_name, 16384)
        except FileNotFoundError:
            try:
                _read(fd, record_name, 16384)
            except FileNotFoundError:
                return None
            raise _deny()
        identity_pin = json.loads(raw)['payload']['identity_pin']
        permit = verify_metadata_permit(raw, pin, issuer, receipt, identity_pin, now=now)
        record = _read(fd, record_name, 16384)
        verify_record(record, pin, issuer, receipt, permit, proof, now=now)
        return permit
    finally:
        os.close(fd)


def persist(directory, pin, issuer, receipt, permit, proof, payload, *, now):
    """Only exact independent native retirement/rebind gets immutable files."""
    signed = canonical_statement(
        {
            'payload': payload,
            'signature': sign_with_existing_host_key(directory, canonical_statement(payload), pin).hex(),
        }
    )
    verify_record(signed, pin, issuer, receipt, permit, proof, now=now)
    fd = _directory_fd(directory)
    try:
        permit_name, record_name = _names(issuer.source_sha)
        _write_once(fd, permit_name, permit.raw)
        _write_once(fd, record_name, signed)
    finally:
        os.close(fd)
    if read_bound(directory, pin, issuer, receipt, proof, now=now) != permit:
        raise _deny()


def find_native_origin(directory, pin, issuer, receipt, permit, *, now):
    """Historical native metadata record plus old active proof installation."""
    try:
        fd = _directory_fd(directory)
        try:
            entries = os.listdir(fd)
            if len(entries) > 4096:
                raise _deny()
            matches = []
            for name in entries:
                match = re.fullmatch(r'managed-ssh-metadata-readback-([a-f0-9]{40})\.json', name)
                if match is None or match[1] == issuer.source_sha:
                    continue
                raw = _read(fd, name, 16384)
                body = json.loads(raw)['payload']
                if body.get('kind') != 'native' or body.get('plan_ref') != permit.plan.fingerprint:
                    continue
                if body.get('identity_pin') != permit.identity_pin or body.get('receipt_ref') != receipt.ref:
                    raise _deny()
                old_proof_native = _read(fd, f'managed-ssh-evidence-readback-{match[1]}.json', 16384)
                historical = max(
                    datetime.fromisoformat(body['issued_at']),
                    datetime.fromisoformat(json.loads(old_proof_native)['payload']['issued_at']),
                )
                if historical > now:
                    raise _deny()
                old = verify_install_permit(
                    _read(fd, f'managed-issuer-{match[1]}.json', 16384),
                    pin,
                    project=issuer.project,
                    source=match[1],
                    now=historical,
                )
                old_permit = read_bound(
                    directory,
                    pin,
                    old,
                    receipt,
                    (proof := read_installation(directory, pin, old, now=historical)),
                    now=historical,
                )
                if (
                    proof is None
                    or old_permit is None
                    or old_permit.plan != permit.plan
                    or old_permit.identity_pin != permit.identity_pin
                ):
                    raise _deny()
                verify_bound_receipt(directory, pin, old, proof, receipt, now=historical)
                origin = verify_record(raw, pin, old, receipt, old_permit, proof, now=historical)
                matches.append((historical, raw, origin))
            if not matches:
                return None
            _, raw, origin = max(matches, key=lambda item: item[0])
            return raw, origin
        finally:
            os.close(fd)
    except Exception:
        raise _deny() from None
