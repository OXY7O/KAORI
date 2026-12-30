"""Persistent canonical workspace read-only verifier; no native token or private key.

The protected host controller uses this single process for each exact attempt,
avoiding repeated application startup in the 90-second proof window. Native
jobs independently read the actual protected enrollment receipt. The workspace
derives its reference from the locked committed DB, never from caller input.
"""

from __future__ import annotations

import base64
import json
import os
import re
import runpy
import sys
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.extensions.db import db
from app.infrastructure_automation.managed_ssh_evidence_request import current_managed_request
from app.integrations.secrets_management.secrets_pki.providers.openbao.ssh_inventory import EnrolledSSHVersion
from app.secrets_pki.credential_evidence_publication import finalize_openbao_credential_evidence
from scripts.devcontainer.credential_evidence_intake import qualify_current_publication_selection
from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage, mark_stage
from scripts.devcontainer.managed_ssh_evidence_installer_selection import qualify_installer_selection
from scripts.devcontainer.managed_ssh_evidence_job_packet import _verify_packet
from scripts.devcontainer.managed_ssh_evidence_observe import observe_installed
from scripts.devcontainer.managed_ssh_evidence_plan import (
    managed_evidence_plan,
    select_role_plan_from_install,
    verify_managed_install_permit,
)
from scripts.devcontainer.managed_ssh_evidence_protocol import decode, frame, write
from scripts.devcontainer.managed_ssh_evidence_publication import qualify_public_payload
from scripts.devcontainer.managed_ssh_evidence_readback import readback_managed_evidence
from scripts.devcontainer.managed_ssh_receipt_lineage import same_receipt_lineage
from scripts.ssh_evidence_delegation import serialize_intake

INSTALLER_OBSERVE = 'kaori.local.managed_ssh_workspace.installer_observe.v1'
PUBLIC_SESSION = 'kaori.local.managed_ssh_workspace.public_session.v1'
PUBLIC_REQUEST = 'kaori.local.managed_ssh_workspace.public_request.v1'
PUBLIC_FINISH = 'kaori.local.managed_ssh_workspace.public_finish.v1'
OBSERVE = 'kaori.local.managed_ssh_workspace.observe.v1'
START = 'kaori.local.managed_ssh_workspace.start.v1'
REQUEST = 'kaori.local.managed_ssh_workspace.request.v1'
RESPONSE = 'kaori.local.managed_ssh_workspace.response.v1'


def _deny():
    return ValueError('Managed SSH evidence workspace verification refused; preserve target.')


def verify_workspace_packet(raw: bytes, *, now: datetime, proof_observed_at: datetime | None = None):
    try:
        value = json.loads(raw)
        cid = value['connection_id']
        if type(cid) is not int or not 0 < cid <= 2147483647:
            raise _deny()
        mark_stage('selection')
        fresh = qualify_current_publication_selection(connection_id=cid, now=now, managed=True)
        path = fresh.native.path
        if not path.startswith('ssh-enrollment/'):
            raise _deny()
        receipt = EnrolledSSHVersion(
            fresh.native.deployment.transit.cluster_id,
            path.removeprefix('ssh-enrollment/'),
            datetime.fromisoformat(fresh.native.selector.credential.provider_created_time),
        )
        packet = _verify_packet(raw, now=proof_observed_at or now, receipt_reader=lambda _: receipt)
        if proof_observed_at is not None:
            if not timedelta(0) <= now - proof_observed_at <= timedelta(seconds=60):
                raise _deny()
            plan = managed_evidence_plan(packet.selection, project=packet.project, connection_id=cid, now=now)
            install = verify_managed_install_permit(
                packet.raw_install,
                packet.pin,
                selection=packet.selection,
                plan=plan,
                source=packet.source,
                image=packet.image,
                sign_identity_sha256=packet.identity_pins[0],
                inspect_identity_sha256=packet.identity_pins[1],
                now=now,
            )
            if install is None or install.evidence_ref != packet.attempt.install_ref:
                raise _deny()
        mark_stage('selection-match')
        original = packet.selection
        if (
            original.native != fresh.native
            or original.cohort_ref != fresh.cohort_ref
            or original.issuer_evidence_ref != fresh.issuer_evidence_ref
            or not same_receipt_lineage(original, fresh)
            or original.verification_key_hex != fresh.verification_key_hex
            or original.expires_at > fresh.expires_at
        ):
            raise _deny()
        # Release the first read transaction before locking the owner and
        # the committed request. That second canonical query rechecks the
        # same cohort, issuer and install binding independently.
        db.session.rollback()
        mark_stage('request-current')
        record = current_managed_request(
            connection_id=cid, plan_ref=packet.attempt.plan_ref, install_ref=packet.attempt.install_ref, now=now
        )
        if (
            record is None
            or record.get('nonce') != packet.nonce
            or record.get('cohort_ref') != original.cohort_ref
            or record.get('issuer_ref') != original.issuer_evidence_ref
        ):
            raise _deny()
        return packet
    except Exception:
        raise _deny() from None
    finally:
        db.session.rollback()


def finalize_public(packet, payload, signature, *, now):
    original = packet.selection
    qualify_public_payload(original, payload, now=now)
    artifact = finalize_openbao_credential_evidence(
        original.native.selector,
        deployment=original.native.deployment,
        verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(original.verification_key_hex)),
        payload=payload,
        independent_signature=signature,
        issued_at=original.issued_at,
        expires_at=original.expires_at,
        now=now,
    )
    if artifact is None:
        raise _deny()
    return {'name': artifact[0], 'artifact': base64.b64encode(artifact[1]).decode('ascii')}


def public_finish(message, *, now):
    common = {'schema', 'operation', 'packet', 'attempt_ref', 'proof_observed_at'}
    mode = message.get('operation')
    if mode not in ('finalize', 'readback') or set(message) != common | (
        {'payload', 'signature'} if mode == 'finalize' else {'digest'}
    ):
        raise _deny()
    observed = datetime.fromisoformat(message['proof_observed_at'])
    if (
        observed.utcoffset() != timedelta(0)
        or observed.isoformat() != message['proof_observed_at']
        or not timedelta(0) <= now - observed <= timedelta(seconds=60)
    ):
        raise _deny()
    raw = decode(message['packet'], 65536)
    packet = verify_workspace_packet(raw, now=now, proof_observed_at=observed)
    if packet.attempt.evidence_ref != message['attempt_ref']:
        raise _deny()
    if mode == 'readback':
        digest = message['digest']
        if type(digest) is not str or re.fullmatch(r'[a-f0-9]{64}', digest) is None:
            raise _deny()
        result = {
            'artifact_ref': digest,
            'readback': readback_managed_evidence(
                packet.selection, connection_id=packet.connection_id, digest=digest, now=now
            ),
        }
        if result['readback'] != 6:
            raise _deny()
    else:
        signature = message['signature']
        if type(signature) is not str or re.fullmatch(r'[a-f0-9]{128}', signature) is None:
            raise _deny()
        result = finalize_public(packet, decode(message['payload'], 16384), bytes.fromhex(signature), now=now)
    # Check the committed request/cohort again after producing the response.
    db.session.rollback()
    if verify_workspace_packet(raw, now=datetime.now(UTC), proof_observed_at=observed) != packet:
        raise _deny()
    return {
        'schema': 'kaori.local.managed_ssh_workspace.public_finished.v1',
        'attempt_ref': packet.attempt.evidence_ref,
        **result,
    }


def public_session(start, reader, writer):
    """One public-only verification process; no provider credential, no native operation."""
    if set(start) != {'schema', 'attempt_ref', 'packet', 'proof_observed_at'}:
        raise _deny()
    write(writer, {'schema': 'kaori.local.managed_ssh_workspace.public_ready.v1', 'attempt_ref': start['attempt_ref']})
    count = 0
    for seq in range(1, 10):
        request = frame(reader)
        if (
            request is None
            or set(request) != {'schema', 'sequence', 'message'}
            or request['schema'] != PUBLIC_REQUEST
            or type(request['sequence']) is not int
            or request['sequence'] != seq
            or type(request['message']) is not dict
        ):
            raise _deny()
        message = request['message']
        if message.get('schema') != PUBLIC_FINISH or any(
            message.get(k) != start[k] for k in ('attempt_ref', 'packet', 'proof_observed_at')
        ):
            raise _deny()
        operation = message.get('operation')
        if operation == 'finalize' and count < 8:
            count += 1
        elif operation == 'readback' and count:
            write(writer, public_finish(message, now=datetime.now(UTC)))
            return
        else:
            raise _deny()
        write(writer, public_finish(message, now=datetime.now(UTC)))
    raise _deny()


def installer_observe(message, *, now):
    """Metadata-only installer probe; never emits an operational draft request."""
    if (
        set(message)
        not in (
            {'schema', 'project', 'source', 'issuer_install', 'cluster', 'record', 'created_at'},
            {'schema', 'project', 'source', 'issuer_install', 'cluster', 'record', 'created_at', 'role_origin'},
        )
        or message['schema'] != INSTALLER_OBSERVE
    ):
        raise _deny()
    receipt = EnrolledSSHVersion(message['cluster'], message['record'], datetime.fromisoformat(message['created_at']))
    raw = decode(message['issuer_install'], 16384)
    selection = qualify_installer_selection(
        raw_issuer_install=raw, project=message['project'], source=message['source'], receipt=receipt, now=now
    )
    from hashlib import sha256

    from app.secrets_pki.issuer_authority import _read_authority_file
    from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit

    pin = _read_authority_file('root.pub')
    issuer = verify_install_permit(
        raw, bytes.fromhex(pin.decode('ascii').strip()), project=message['project'], source=message['source'], now=now
    )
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
    return {
        'schema': 'kaori.local.managed_ssh_workspace.installer_observed.v1',
        'issuer_install_ref': sha256(raw).hexdigest(),
        'plan_ref': plan.fingerprint,
        'bundle': base64.b64encode(serialize_intake(issuer.connection_id, selection)).decode('ascii'),
    }


def workspace_job(reader, writer) -> None:
    try:
        mark_stage('packet-frame')
        start = frame(reader)
        if start is not None and start.get('schema') == INSTALLER_OBSERVE:
            if os.getenv('KAORI_MANAGED_SSH_INSTALLER_JOB') != '1':
                raise _deny()
            write(writer, installer_observe(start, now=datetime.now(UTC)))
            return
        if start is not None and start.get('schema') == PUBLIC_SESSION:
            public_session(start, reader, writer)
            return
        if start is not None and start.get('schema') == PUBLIC_FINISH:
            write(writer, public_finish(start, now=datetime.now(UTC)))
            return
        if start is not None and start.get('schema') == OBSERVE:
            if set(start) != {'schema', 'packet'}:
                raise _deny()
            raw = decode(start['packet'], 65536)
            write(writer, observe_installed(raw, now=datetime.now(UTC)))
            return
        if start is None or set(start) != {'schema', 'attempt_ref', 'packet'} or start['schema'] != START:
            raise _deny()
        raw = decode(start['packet'], 65536)
        packet = verify_workspace_packet(raw, now=datetime.now(UTC))
        ref = packet.attempt.evidence_ref
        mark_stage('packet-binding')
        if start['attempt_ref'] != ref:
            raise _deny()
        for seq in range(1, 129):
            mark_stage('request-frame')
            request = frame(reader)
            if (
                request is None
                or set(request) != {'schema', 'attempt_ref', 'sequence', 'operation'}
                or request['schema'] != REQUEST
                or request['attempt_ref'] != ref
                or type(request['sequence']) is not int
                or request['sequence'] != seq
            ):
                raise _deny()
            operation = request['operation']
            if operation == 'close':
                write(writer, {'schema': RESPONSE, 'attempt_ref': ref, 'sequence': seq, 'status': 'closed'})
                return
            if operation != 'current':
                raise _deny()
            current = verify_workspace_packet(raw, now=datetime.now(UTC))
            mark_stage('current-match')
            if current != packet:
                raise _deny()
            write(writer, {'schema': RESPONSE, 'attempt_ref': ref, 'sequence': seq, 'status': 'qualified'})
        raise _deny()
    except Exception:
        raise _deny() from None


def main() -> int:
    try:
        if (
            len(sys.argv) != 1
            or os.getenv('APP_ENV') != 'development'
            or os.getenv('KAORI_MANAGED_SSH_WORKSPACE_JOB') != '1'
            or os.getenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW') != '1'
            or os.geteuid() != 1000
            or sys.stdin.isatty()
            or sys.stdout.isatty()
        ):
            raise _deny()
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        # Existing workspace app already owns DB metadata and read-only
        # authority mount; no root- or provider-token input.
        from contextlib import redirect_stdout

        with redirect_stdout(sys.stderr):
            from run import app
        with app.app_context():
            if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
                write(sys.stdout.buffer, {'schema': 'kaori.local.managed_ssh_job.ready.v1', 'job': 'workspace'})
            with FailureStage('workspace') as diagnostic:
                try:
                    workspace_job(sys.stdin.buffer, sys.stdout.buffer)
                except Exception:
                    if os.getenv('KAORI_MANAGED_SSH_PREWARM') == '1':
                        diagnostic.emit(sys.stdout.buffer)
                    raise
        return 0
    except Exception:
        print('MANAGED_SSH_WORKSPACE_JOB=REFUSED; preserve target.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
