"""Metadata identity packet; protected independent pin and receipt only."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.secrets_pki.issuer_authority import _read_authority_file
from scripts.devcontainer.managed_issuer_host_controller import InstallPermit, verify_install_permit
from scripts.devcontainer.managed_ssh_evidence_protocol import decode
from scripts.devcontainer.managed_ssh_evidence_receipt_binding import Receipt, read_receipt
from scripts.devcontainer.managed_ssh_metadata_plan import MetadataPlan, metadata_plan

SCHEMA = 'kaori.local.managed_ssh_metadata_packet.v1'
_FIELDS = {
    'schema',
    'project',
    'source',
    'image',
    'cluster',
    'receipt_name',
    'receipt_ref',
    'issuer_install',
    'plan_ref',
}
_DIRECTORY = Path('/run/kaori/ssh-evidence')


def _deny():
    return ValueError('Managed SSH metadata packet refused; preserve target.')


def protected_receipt(name):
    if type(name) is not str or not re.fullmatch(r'local-ssh-enrollment-[a-f0-9-]{36}-[a-f0-9]{64}\.verified', name):
        raise _deny()
    path = _DIRECTORY / name
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise _deny()
    return read_receipt(path)


@dataclass(frozen=True, slots=True, repr=False)
class MetadataPacket:
    issuer: InstallPermit
    receipt: Receipt
    plan: MetadataPlan
    pin: bytes


def qualify_metadata_packet(message, *, now):
    try:
        if type(message) is not dict or set(message) != _FIELDS or message['schema'] != SCHEMA:
            raise _deny()
        if not isinstance(message['receipt_name'], str) or not re.fullmatch(
            r'local-ssh-enrollment-[a-f0-9-]{36}-[a-f0-9]{64}\.verified', message['receipt_name']
        ):
            raise _deny()
        pin = bytes.fromhex(_read_authority_file('root.pub').decode('ascii').strip())
        issuer = verify_install_permit(
            decode(message['issuer_install'], 16384), pin, project=message['project'], source=message['source'], now=now
        )
        if (issuer.job_image, issuer.cluster_id) != (message['image'], message['cluster']):
            raise _deny()
        receipt = protected_receipt(message['receipt_name'])
        if receipt.name != message['receipt_name'] or receipt.ref != message['receipt_ref']:
            raise _deny()
        plan = metadata_plan(issuer, receipt, now=now)
        if plan.fingerprint != message['plan_ref']:
            raise _deny()
        return MetadataPacket(issuer, receipt, plan, pin)
    except Exception:
        raise _deny() from None
