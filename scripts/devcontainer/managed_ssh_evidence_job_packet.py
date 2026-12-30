"""Strict private job packet, fixed independently mounted receipt and public pin.

The host controller must qualify source/image/runtime and current committed
workspace. This decoder cannot establish a live permit from caller-selected
endpoints, policies, pins, signing keys, or file paths.
"""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.commands.openbao import _read_local_enrollment_receipt
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.secrets_pki.issuer_authority import _read_authority_file
from scripts.devcontainer.credential_evidence_intake import PublicationSelection
from scripts.devcontainer.managed_ssh_evidence_attempt import VerifiedManagedAttempt, verify_managed_attempt
from scripts.devcontainer.managed_ssh_evidence_failure_context import mark_stage
from scripts.devcontainer.managed_ssh_evidence_plan import select_role_plan_from_install
from scripts.ssh_evidence_delegation import validate_intake

_RECEIPT_DIRECTORY = Path('/run/kaori/ssh-evidence')
_RECEIPT = re.compile(r'local-ssh-enrollment-([a-f0-9-]{36})-[a-f0-9]{64}\.verified')
_FIELDS = {
    'schema',
    'project',
    'connection_id',
    'source',
    'image',
    'identity_pins',
    'nonce',
    'cluster',
    'receipt_name',
    'bundle',
    'install',
    'attempt',
}


def _deny():
    return ValueError('Managed SSH evidence job input is unavailable or unqualified.')


def read_receipt(name: str) -> EnrolledSSHVersion:
    if not isinstance(name, str) or _RECEIPT.fullmatch(name) is None:
        raise _deny()
    path = _RECEIPT_DIRECTORY / name
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise _deny()
    return _read_local_enrollment_receipt(path)


def _decode(value):
    if type(value) is not str or len(value) > 32768:
        raise _deny()
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= 16384 or base64.b64encode(raw).decode('ascii') != value:
        raise _deny()
    return raw


@dataclass(frozen=True, slots=True, repr=False)
class JobPacket:
    selection: PublicationSelection
    attempt: VerifiedManagedAttempt
    project: str
    connection_id: int
    source: str
    image: str
    identity_pins: tuple[str, str]
    nonce: str
    raw_attempt: bytes
    raw_install: bytes
    pin: bytes
    bundle: bytes
    receipt_name: str


def verify_packet(raw: bytes, *, now: datetime) -> JobPacket:
    return _verify_packet(raw, now=now, receipt_reader=read_receipt)


def _verify_packet(raw: bytes, *, now: datetime, receipt_reader) -> JobPacket:
    try:
        mark_stage('packet-frame')
        if type(raw) is not bytes or not 0 < len(raw) <= 65536:
            raise _deny()
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != _FIELDS
            or canonical_statement(value) != raw
            or value['schema'] != 'kaori.local.managed_ssh_evidence_job.v1'
        ):
            raise _deny()
        mark_stage('packet-receipt')
        receipt_name = value['receipt_name']
        if type(receipt_name) is not str or _RECEIPT.fullmatch(receipt_name) is None:
            raise _deny()
        receipt = receipt_reader(receipt_name)
        if receipt.record_id != _RECEIPT.fullmatch(receipt_name).group(1):
            raise _deny()
        mark_stage('packet-intake')
        bundle = _decode(value['bundle'])
        selection = validate_intake(bundle, receipt=receipt, cluster=value['cluster'], now=now, managed=True)
        if type(value['connection_id']) is not int or json.loads(bundle)['connection_id'] != value['connection_id']:
            raise _deny()
        pins = value['identity_pins']
        if type(pins) is not list or len(pins) != 2:
            raise _deny()
        mark_stage('packet-pin')
        pin = _read_authority_file('root.pub')
        if pin is None:
            raise _deny()
        mark_stage('packet-permit')
        raw_install, raw_attempt = _decode(value['install']), _decode(value['attempt'])
        selection = select_role_plan_from_install(
            selection, raw_install, pin, project=value['project'], connection_id=value['connection_id'], now=now
        )
        attempt = verify_managed_attempt(
            raw_attempt,
            raw_install,
            pin,
            selection=selection,
            project=value['project'],
            connection_id=value['connection_id'],
            source=value['source'],
            image=value['image'],
            sign_identity_sha256=pins[0],
            inspect_identity_sha256=pins[1],
            nonce=value['nonce'],
            now=now,
        )
        if attempt is None:
            raise _deny()
        return JobPacket(
            selection,
            attempt,
            value['project'],
            value['connection_id'],
            value['source'],
            value['image'],
            (pins[0], pins[1]),
            value['nonce'],
            raw_attempt,
            raw_install,
            pin,
            bundle,
            receipt_name,
        )
    except Exception:
        raise _deny() from None
