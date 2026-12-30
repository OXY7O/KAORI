"""Independent installer packet qualification, no runtime proof authority."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.secrets_pki.issuer_authority import _read_authority_file
from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit
from scripts.devcontainer.managed_ssh_evidence_job_packet import read_receipt
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan, select_role_plan_from_install
from scripts.devcontainer.managed_ssh_evidence_protocol import decode
from scripts.ssh_evidence_delegation import validate_intake

SCHEMA = 'kaori.local.managed_ssh_installer_packet.v1'
_FIELDS = {'schema', 'project', 'source', 'image', 'cluster', 'receipt_name', 'issuer_install', 'bundle', 'plan_ref'}


def _deny():
    return ValueError('Managed SSH installer packet refused; preserve target.')


@dataclass(frozen=True, slots=True, repr=False)
class InstallerPacket:
    selection: object
    issuer: object
    plan: object
    pin: bytes
    receipt: object


def qualify_installer_packet(message, *, now: datetime):
    """Read actual protected enrollment receipt and independent issuer permit."""
    try:
        if (
            type(message) is not dict
            or set(message) not in (_FIELDS, _FIELDS | {'role_origin'})
            or message['schema'] != SCHEMA
        ):
            raise _deny()
        pin = _read_authority_file('root.pub')
        issuer = verify_install_permit(
            decode(message['issuer_install'], 16384),
            bytes.fromhex(pin.decode('ascii').strip()),
            project=message['project'],
            source=message['source'],
            now=now,
        )
        if (issuer.job_image, issuer.cluster_id) != (message['image'], message['cluster']):
            raise _deny()
        receipt = read_receipt(message['receipt_name'])
        bundle = decode(message['bundle'], 16384)
        selection = validate_intake(bundle, receipt=receipt, cluster=issuer.cluster_id, now=now, managed=True)
        deployment = selection.native.deployment
        if (
            json.loads(bundle)['connection_id'] != issuer.connection_id
            or deployment.scope.instance_id != issuer.issuer_instance_id
            or deployment.scope.deployment_ref != issuer.deployment_ref
            or deployment.transit.key_sha256 != issuer.key_sha256
            or deployment.source_owner_id != issuer.source_owner_id
            or deployment.checker_id != issuer.checker_id
            or deployment.transit.key_version != issuer.key_version
        ):
            raise _deny()
        expected = sha256(
            canonical_statement(
                {
                    'schema': 'kaori.local.managed_ssh_installer_scope.v1',
                    'issuer_install_ref': issuer.evidence_ref,
                    'connection_id': issuer.connection_id,
                    'record': receipt.record_id,
                    'representation_id': selection.native.selector.representation_id,
                    'version': 1,
                    'created_at': receipt.created_at.isoformat(),
                }
            )
        ).hexdigest()
        if selection.cohort_ref != expected:
            raise _deny()
        if 'role_origin' in message:
            selection = select_role_plan_from_install(
                selection,
                decode(message['role_origin'], 16384),
                pin,
                project=issuer.project,
                connection_id=issuer.connection_id,
                now=now,
                historical=True,
            )
        plan = managed_evidence_plan(selection, project=issuer.project, connection_id=issuer.connection_id, now=now)
        if plan.fingerprint != message['plan_ref']:
            raise _deny()
        return InstallerPacket(selection, issuer, plan, pin, receipt)
    except Exception:
        raise _deny() from None
