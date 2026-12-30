"""Networkless public-only proof qualifier and immutable publication job.

The protected host owns the independent signing key and attempt ledger. This
process receives only a signed installation/attempt, the public proof and
optional independent signature. It never receives a provider or DB credential.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from scripts.devcontainer.issuer_receipt import install_credential_evidence_with_validator
from scripts.devcontainer.managed_ssh_evidence_job_packet import _verify_packet, verify_packet
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, verify_managed_install_permit
from scripts.devcontainer.managed_ssh_evidence_protocol import decode, frame, write
from scripts.devcontainer.managed_ssh_evidence_publication import qualify_public_payload
from scripts.devcontainer.managed_ssh_evidence_status_publisher import publish_controller_status
from scripts.ssh_evidence_delegation import validate_intake

STATUS = 'kaori.local.managed_ssh_public_status.v1'
SCHEMA = 'kaori.local.managed_ssh_public_job.v1'
VALIDATION_REQUEST = 'kaori.local.managed_ssh_public_validate.v1'
VALIDATION_RESPONSE = 'kaori.local.managed_ssh_public_validated.v1'
DESTINATION = Path('/issuer-install')
_FIELDS = {'schema', 'packet', 'payload', 'proof_observed_at', 'attempt_ref'}


def _deny():
    return ValueError('Managed SSH public job refused; preserve target.')


def verify_install_packet(raw, *, now):
    """Writer uses signed public metadata, not the UID-1000 enrollment receipt.

    The nonroot qualifier independently reads the actual protected receipt
    before the host attests. The writer revalidates the signed plan/attempt
    against this canonical projection and requires live database finalization.
    """
    value = json.loads(raw)
    bundle = json.loads(decode(value['bundle'], 16384))
    path = bundle['path']
    if type(path) is not str or not path.startswith('ssh-enrollment/'):
        raise _deny()
    receipt = EnrolledSSHVersion(
        value['cluster'],
        path.removeprefix('ssh-enrollment/'),
        datetime.fromisoformat(bundle['selector']['credential']['provider_created_time']),
    )
    return _verify_packet(raw, now=now, receipt_reader=lambda _: receipt)


def qualify_public_job(message, *, now, installed_writer=False):
    """Validate historical attempt at observed proof completion, current install now."""
    try:
        if type(message) is not dict or set(message) != _FIELDS or message['schema'] != SCHEMA:
            raise _deny()
        observed = datetime.fromisoformat(message['proof_observed_at'])
        if (
            now.utcoffset() != timedelta(0)
            or observed.utcoffset() != timedelta(0)
            or not timedelta(0) <= now - observed <= timedelta(seconds=60)
            or observed.isoformat() != message['proof_observed_at']
        ):
            raise _deny()
        verify = verify_install_packet if installed_writer else verify_packet
        packet = verify(decode(message['packet'], 65536), now=observed)
        if (
            packet.attempt.evidence_ref != message['attempt_ref']
            or not packet.attempt.issued_at <= observed < packet.attempt.expires_at
        ):
            raise _deny()
        selection = packet.selection
        plan = managed_evidence_plan(selection, project=packet.project, connection_id=packet.connection_id, now=now)
        install = verify_managed_install_permit(
            packet.raw_install,
            packet.pin,
            selection=selection,
            plan=plan,
            source=packet.source,
            image=packet.image,
            sign_identity_sha256=packet.identity_pins[0],
            inspect_identity_sha256=packet.identity_pins[1],
            now=now,
        )
        if install is None or install.evidence_ref != packet.attempt.install_ref:
            raise _deny()
        raw = decode(message['payload'], 16384)
        qualify_public_payload(selection, raw, now=now)
        return packet, raw
    except Exception:
        raise _deny() from None


def qualification_result(packet, raw):
    return {
        'schema': 'kaori.local.managed_ssh_public_qualified.v1',
        'attempt_ref': packet.attempt.evidence_ref,
        'payload_ref': sha256(raw).hexdigest(),
        'root_pin_ref': sha256(bytes.fromhex(packet.pin.decode('ascii').strip())).hexdigest(),
    }


def live_validator(reader, writer):
    try:
        nonce = secrets.token_hex(16)
        write(writer, {'schema': VALIDATION_REQUEST, 'nonce': nonce})
        result = frame(reader)
        if (
            result is None
            or set(result) != {'schema', 'nonce', 'name', 'artifact'}
            or result['schema'] != VALIDATION_RESPONSE
            or result['nonce'] != nonce
            or type(result['name']) is not str
            or re.fullmatch(r'credential-[A-Za-z0-9-]{1,100}\.json', result['name']) is None
        ):
            raise _deny()
        return result['name'], decode(result['artifact'], 16384)
    except Exception:
        raise _deny() from None


def publish_status(message, *, now):
    """Only the separately qualified installation can publish a UI heartbeat."""
    try:
        expected = {
            'schema',
            'bundle',
            'install',
            'project',
            'connection_id',
            'source',
            'image',
            'identity_pins',
            'cluster',
            'status',
        }
        if (
            type(message) is not dict
            or set(message) != expected
            or message['schema'] != STATUS
            or message['status'] not in ('idle', 'preparing', 'attention', 'ready')
            or type(message['identity_pins']) is not list
            or len(message['identity_pins']) != 2
        ):
            raise _deny()
        bundle = decode(message['bundle'], 16384)
        value = json.loads(bundle)
        receipt = EnrolledSSHVersion(
            message['cluster'],
            value['path'].removeprefix('ssh-enrollment/'),
            datetime.fromisoformat(value['selector']['credential']['provider_created_time']),
        )
        selection = validate_intake(bundle, receipt=receipt, cluster=message['cluster'], now=now, managed=True)
        if value['connection_id'] != message['connection_id']:
            raise _deny()
        digest = publish_controller_status(
            selection=selection,
            raw_install=decode(message['install'], 16384),
            project=message['project'],
            connection_id=message['connection_id'],
            source=message['source'],
            image=message['image'],
            identity_pins=tuple(message['identity_pins']),
            status=message['status'],
            directory=DESTINATION,
            now=now,
        )
        return {'schema': 'kaori.local.managed_ssh_public_status_written.v1', 'status_ref': digest}
    except Exception:
        raise _deny() from None


def run_job(mode, reader, writer):
    message = frame(reader)
    if mode == 'status':
        write(writer, publish_status(message, now=datetime.now(UTC)))
        return
    if mode == 'qualify':
        packet, raw = qualify_public_job(message, now=datetime.now(UTC))
        write(writer, qualification_result(packet, raw))
        return
    if mode != 'install' or type(message) is not dict or set(message) != _FIELDS | {'signature'}:
        raise _deny()
    signature = message.pop('signature')
    if type(signature) is not str or re.fullmatch(r'[a-f0-9]{128}', signature) is None:
        raise _deny()
    try:
        packet, raw = qualify_public_job(message, now=datetime.now(UTC), installed_writer=True)
    except Exception:
        print('MANAGED_SSH_PUBLIC_STAGE_REFUSED=packet-qualification', file=sys.stderr, flush=True)
        raise _deny() from None
    selection = packet.selection
    # The existing immutable installer validates both signatures, current
    # authority bytes and exact live cohort through the nonce-bound callback.
    try:
        digest = install_credential_evidence_with_validator(
            DESTINATION,
            selector=selection.native.selector,
            deployment=selection.native.deployment,
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(selection.verification_key_hex)),
            issuer_evidence_ref=selection.issuer_evidence_ref,
            payload=raw,
            independent_signature=bytes.fromhex(signature),
            issued_at=selection.issued_at,
            expires_at=selection.expires_at,
            clock=lambda: datetime.now(UTC),
            live_validator=lambda: live_validator(reader, writer),
        )
    except Exception:
        print('MANAGED_SSH_PUBLIC_STAGE_REFUSED=immutable-append', file=sys.stderr, flush=True)
        raise _deny() from None
    write(
        writer,
        {
            'schema': 'kaori.local.managed_ssh_public_installed.v1',
            'attempt_ref': packet.attempt.evidence_ref,
            'artifact_ref': digest,
        },
    )


def main():
    try:
        if (
            sys.argv[1:] not in (['qualify'], ['install'], ['status'])
            or os.getenv('KAORI_MANAGED_SSH_PUBLIC_JOB') != '1'
            or os.getenv('APP_ENV') != 'development'
            or os.getpid() != 1
            or os.geteuid() != (1000 if sys.argv[1] == 'qualify' else 0)
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
            if sys.argv[1] not in ('qualify', 'install'):
                raise _deny()
            # Imports complete; no proof, permit or signature is received yet.
            write(sys.stdout.buffer, {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': 'public-' + sys.argv[1]})
        run_job(sys.argv[1], sys.stdin.buffer, sys.stdout.buffer)
        return 0
    except Exception:
        print('MANAGED_SSH_PUBLIC_JOB=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
