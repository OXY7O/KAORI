"""Read-only qualification of the installed scope and committed owner request."""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.extensions.db import db
from app.infrastructure_automation.managed_ssh_evidence_request import current_managed_request
from app.secrets_pki.issuer_authority import (
    _read_authority_file,
    credential_evidence_history,
    credential_publication_name,
)
from scripts.devcontainer.credential_evidence_intake import qualify_current_publication_selection
from scripts.devcontainer.managed_ssh_evidence_failure_context import mark_stage
from scripts.devcontainer.managed_ssh_evidence_job_packet import _decode
from scripts.devcontainer.managed_ssh_evidence_plan import (
    managed_evidence_plan,
    select_role_plan_from_install,
    verify_managed_install_permit,
)
from scripts.ssh_evidence_delegation import serialize_intake


def _deny():
    return ValueError('Managed SSH installed observation refused.')


def observe_installed(raw: bytes, *, now: datetime) -> dict:
    """Return private public-metadata intake only; no provider operation or attempt."""
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 65536:
            raise _deny()
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != {'schema', 'project', 'connection_id', 'source', 'image', 'identity_pins', 'install'}
            or canonical_statement(value) != raw
            or value['schema'] != 'kaori.local.managed_ssh_observe.v1'
            or type(value['connection_id']) is not int
            or not 0 < value['connection_id'] <= 2147483647
            or type(value['identity_pins']) is not list
            or len(value['identity_pins']) != 2
        ):
            raise _deny()
        cid = value['connection_id']
        selection = qualify_current_publication_selection(connection_id=cid, now=now, managed=True)
        pin = _read_authority_file('root.pub')
        selection = select_role_plan_from_install(
            selection, _decode(value['install']), pin, project=value['project'], connection_id=cid, now=now
        )
        plan = managed_evidence_plan(selection, project=value['project'], connection_id=cid, now=now)
        install = verify_managed_install_permit(
            _decode(value['install']),
            pin,
            selection=selection,
            plan=plan,
            source=value['source'],
            image=value['image'],
            sign_identity_sha256=value['identity_pins'][0],
            inspect_identity_sha256=value['identity_pins'][1],
            now=now,
        )
        if install is None:
            raise _deny()
        history = credential_evidence_history(
            selection.native.selector,
            deployment=selection.native.deployment,
            issuer_evidence_ref=selection.issuer_evidence_ref,
            verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(selection.verification_key_hex)),
            now=now,
        )
        if history is None:
            raise _deny()
        ready = (
            credential_publication_name(
                selection.native.selector, history, issued_at=selection.issued_at, evidence_ref=''
            )
            is not None
        )
        db.session.rollback()
        mark_stage('request-read')
        request = current_managed_request(
            connection_id=cid, plan_ref=plan.fingerprint, install_ref=install.evidence_ref, now=now, strict_read=True
        )
        if request is not None and (
            request.get('cohort_ref') != selection.cohort_ref
            or request.get('issuer_ref') != selection.issuer_evidence_ref
            or type(request.get('nonce')) is not str
            or re.fullmatch(r'[a-f0-9]{64}', request['nonce']) is None
        ):
            raise _deny()
        return {
            'schema': 'kaori.local.managed_ssh_observation.v1',
            'plan_ref': plan.fingerprint,
            'install_ref': install.evidence_ref,
            'bundle': base64.b64encode(serialize_intake(cid, selection)).decode('ascii'),
            'publication_ready': ready,
            'request': request if ready else None,
        }
    except Exception:
        raise _deny() from None
    finally:
        db.session.rollback()
