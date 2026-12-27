"""Independent reviewer and separate native decision signing/guarded publication.

Evidence only. No grant transition, operation admission, dispatch or host access.
The protected supervisor invokes isolated DB reader, reviewer, custodians and
root writer; no role has both provider signing identity and writer access.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.bootstrap.runtime_decision_operator import DecisionProjection, decode_projection
from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_attempt_authority import attempt_intent_wire
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
from app.infrastructure_automation.remote_runtime_measurement import _time
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
from scripts.devcontainer.worker_authority_delivery import (
    _open_writer,
    _pin_readback,
    _read_public_install_file,
    _writer_mount,
)
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    _principal_id,
    appointment_fingerprint,
    authority_policy,
    role_statement,
    verify_role_proof,
)

_PURPOSES = ('admission', 'transition')
_HEX = re.compile(r'[a-f0-9]{64}')
_DEST = Path('/run/kaori/automation-worker-authority')


def _deny():
    return ValueError('Independent runtime decision evidence refused; preserve target.')


@dataclass(frozen=True, slots=True, repr=False)
class DecisionCandidate:
    purpose: str
    name: str
    statement: bytes
    expires_at: datetime


def decision_candidates(
    p: PrincipalAppointment,
    pins: RuntimeAuthorityPins,
    projection: DecisionProjection,
    source: RemoteSourceReview,
    *,
    issued: datetime,
    now: datetime,
) -> tuple[DecisionCandidate, DecisionCandidate] | None:
    try:
        if (
            type(pins) is not RuntimeAuthorityPins
            or pins.project != p.project
            or pins.cluster != p.cluster
            or projection.appointment != appointment_fingerprint(p)
            or projection.project != p.project
        ):
            return None
        if (
            type(source) is not RemoteSourceReview
            or source.revision != REMOTE_CANDIDATE_SHA
            or source.execution_authorized is not False
            or _HEX.fullmatch(source.fingerprint) is None
        ):
            return None
        if (
            len(
                {
                    pins.admission_root,
                    pins.transition_root,
                    p.review_root,
                    p.runtime_root,
                    p.reviewer_key,
                    p.observer_key,
                    p.provenance_key,
                }
            )
            != 7
            or len(
                {pins.admission_identity, pins.transition_identity, p.review_identity_ref, p.measurement_identity_ref}
            )
            != 4
        ):
            return None
        if (
            not projection.measured_at
            <= issued
            <= now
            < projection.expires_at
            <= projection.measured_at + timedelta(seconds=60)
        ):
            return None
        auth = authority_policy(p)
        source_ref = hashlib.sha256(
            canonical_statement(
                {
                    'schema': 'kaori.automation.independent_read_only_source_acceptance.v1',
                    'reviewer': auth.reviewer_id,
                    'source_revision': source.revision,
                    'source_review': source.fingerprint,
                    'operation': projection.admission_selector['operation'],
                    'preparation': projection.admission_selector['preparation_fingerprint'],
                }
            )
        ).hexdigest()
        results = []
        for purpose, selector, key in (
            ('admission', projection.admission_selector, pins.admission_identity),
            ('transition', projection.transition_selector, pins.transition_identity),
        ):
            actor = _principal_id(p.project, 'runtime-' + purpose, bytes.fromhex(key))
            if actor in (
                selector['maker_id'],
                selector['checker_id'],
                auth.reviewer_id,
                auth.observer_id,
                auth.provenance_verifier_id,
                auth.custodian_id,
            ):
                return None
            schema, state, prefix = (
                ('kaori.automation.remote_runtime_admission.v2', 'read_only_activation_approved', 'runtime-admission-')
                if purpose == 'admission'
                else (
                    'kaori.automation.remote_credential_transition_admission.v2',
                    'replacement_approved',
                    'transition-',
                )
            )
            payload = {
                'schema': schema,
                'state': state,
                'selector': selector,
                'issuer_id': actor,
                'source_acceptance_ref': source_ref,
                'target_authority_ref': projection.target_authority_ref,
                'issued_at': issued.isoformat(),
                'expires_at': projection.expires_at.isoformat(),
                'attempt_intent': json.loads(attempt_intent_wire(projection.attempt_intent)),
            }
            name = prefix + hashlib.sha256(canonical_statement(selector)).hexdigest() + '.json'
            results.append(DecisionCandidate(purpose, name, canonical_statement(payload), projection.expires_at))
        return results[0], results[1]
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def authorize_decision(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    candidate: DecisionCandidate,
    *,
    statement_nonce: str,
    delivery_nonce: str,
    now: datetime,
) -> dict:
    if (
        key.public_key().public_bytes_raw() != p.reviewer_key
        or statement_nonce == delivery_nonce
        or not now < candidate.expires_at
    ):
        raise _deny()
    ref = hashlib.sha256(candidate.statement).hexdigest()
    out = {}
    for kind, nonce in (('authorize-statement', statement_nonce), ('authorize-delivery', delivery_nonce)):
        statement = role_statement(
            p,
            role='reviewer',
            operation=kind,
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=min(candidate.expires_at, now + timedelta(seconds=60)),
        )
        out[kind] = {'statement': statement.hex(), 'signature': key.sign(statement).hex(), 'nonce': nonce}
    return out


def verify_decision_authorization(
    p: PrincipalAppointment,
    candidate: DecisionCandidate,
    proofs: dict,
    *,
    statement_nonce: str,
    delivery_nonce: str,
    now: datetime,
) -> bool:
    try:
        if (
            statement_nonce == delivery_nonce
            or not now < candidate.expires_at
            or set(proofs) != {'authorize-statement', 'authorize-delivery'}
        ):
            return False
        ref = hashlib.sha256(candidate.statement).hexdigest()
        for kind, nonce in (('authorize-statement', statement_nonce), ('authorize-delivery', delivery_nonce)):
            proof = proofs[kind]
            if (
                set(proof) != {'statement', 'signature', 'nonce'}
                or proof['nonce'] != nonce
                or not verify_role_proof(
                    p,
                    bytes.fromhex(proof['statement']),
                    bytes.fromhex(proof['signature']),
                    role='reviewer',
                    operation=kind,
                    content_ref=ref,
                    nonce=nonce,
                    now=now,
                )
            ):
                return False
        return True
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def sign_decision(
    p: PrincipalAppointment,
    pins: RuntimeAuthorityPins,
    candidate: DecisionCandidate,
    *,
    current: Callable[[], bool],
    clock: Callable[[], datetime],
) -> bytes:
    """Purpose-specific native custody after exact independently reviewed statement."""
    if candidate.purpose not in _PURPOSES or not current() or not clock() < candidate.expires_at:
        raise _deny()
    purpose = candidate.purpose
    identity = pins.admission_identity if purpose == 'admission' else pins.transition_identity
    pin = pins.admission_root if purpose == 'admission' else pins.transition_root
    transport, token = acquire_worker_custody_token(
        project=p.project, purpose=purpose, cluster_id=p.cluster, expected_public_sha256=identity
    )
    _, _, mount, key = worker_custody_contract(p.project, purpose)
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', p.cluster, '', mount, key, 1, hashlib.sha256(pin).hexdigest()
    )

    def verify_pin():
        _require_current_cluster(transport, cluster_id=p.cluster)
        status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
        if status != 200 or qualify_transit_public_key(response.get('data'), binding) != pin:
            raise _deny()

    verify_pin()
    if not current():
        raise _deny()
    status, response = transport._request(
        f'/v1/{mount}/sign/{key}',
        method='POST',
        token=token,
        payload={'input': base64.b64encode(candidate.statement).decode('ascii'), 'key_version': 1},
    )
    signature = (
        decode_transit_signature(response.get('data', {}).get('signature'), key_version=1) if status == 200 else None
    )
    verify_pin()
    if signature is None or not current() or not verify_candidate_signature(candidate, pin, signature, now=clock()):
        raise _deny()
    return signature


def verify_candidate_signature(candidate: DecisionCandidate, pin: bytes, signature: bytes, *, now: datetime) -> bool:
    try:
        obj = json.loads(candidate.statement)
        issued, expires = _time(obj['issued_at']), _time(obj['expires_at'])
        return bool(
            issued
            and expires
            and expires == candidate.expires_at
            and canonical_statement(obj) == candidate.statement
            and verify_statement(
                candidate.statement,
                issued_at=issued,
                expires_at=expires,
                signature=signature,
                verification_key=Ed25519PublicKey.from_public_bytes(pin),
                now=now,
            )
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def install_decision_pair(
    p: PrincipalAppointment,
    pins: RuntimeAuthorityPins,
    candidates: tuple[DecisionCandidate, DecisionCandidate],
    signatures: tuple[bytes, bytes],
    *,
    verify_current: Callable[[], datetime],
) -> bool:
    """Write the exact pair create-only, rollback only newly installed exact bytes on failure."""
    fd = _open_writer(p.project)
    installed = {}
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if tuple(c.purpose for c in candidates) != _PURPOSES or len(set(c.name for c in candidates)) != 2:
            raise _deny()
        pub = (pins.admission_root, pins.transition_root)

        def current():
            if not _writer_mount(p.project):
                raise _deny()
            opened = os.fstat(fd)
            actual = os.stat(_DEST, follow_symlinks=False)
            if (opened.st_dev, opened.st_ino) != (actual.st_dev, actual.st_ino):
                raise _deny()
            _pin_readback(fd, p.review_root, p.runtime_root)
            for name, pin in zip(('runtime-admission-root.pub', 'transition-root.pub'), pub, strict=True):
                if _read_public_install_file(fd, name, 65) != pin.hex().encode('ascii') + bytes([10]):
                    raise _deny()
            timestamp = verify_current()
            if not all(
                verify_candidate_signature(c, k, s, now=timestamp)
                for c, k, s in zip(candidates, pub, signatures, strict=True)
            ):
                raise _deny()
            return timestamp

        current()
        records = {}
        staging = {}
        for candidate, signature in zip(candidates, signatures, strict=True):
            payload = json.loads(candidate.statement)
            prefix = 'runtime-admission-' if candidate.purpose == 'admission' else 'transition-'
            if (
                candidate.name
                != prefix + hashlib.sha256(canonical_statement(payload['selector'])).hexdigest() + '.json'
            ):
                raise _deny()
            raw = canonical_statement({'payload': payload, 'signature': signature.hex()})
            try:
                previous = _read_public_install_file(fd, candidate.name, 16384)
            except FileNotFoundError:
                previous = None
            if previous is not None and previous != raw:
                raise _deny()
            records[candidate.name] = (raw, previous)
        try:
            for name, (raw, previous) in records.items():
                if previous is None:
                    stage = '.runtime-decision-' + secrets.token_hex(16)
                    out = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=fd)
                    staging[name] = stage
                    with os.fdopen(out, 'wb') as f:
                        f.write(raw)
                        f.flush()
                        os.fchmod(f.fileno(), 0o444)
                        os.fsync(f.fileno())
            # Both files are durably staged; publish only with current exact
            # native pins, signatures and live predecessor before final readback.
            # Two independent reads (initial and final) bound the short window.
            for name, stage in staging.items():
                if datetime.now(UTC) >= min(c.expires_at for c in candidates):
                    raise _deny()
                os.link(stage, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                installed[name] = records[name][0]
            os.fsync(fd)
            current()
            if any(_read_public_install_file(fd, name, 16384) != raw for name, (raw, _) in records.items()):
                raise _deny()
        finally:
            for stage in staging.values():
                try:
                    os.unlink(stage, dir_fd=fd)
                except FileNotFoundError:
                    pass
            os.fsync(fd)
        return True
    except Exception:
        for name, raw in installed.items():
            if _read_public_install_file(fd, name, 16384) == raw:
                os.unlink(name, dir_fd=fd)
        os.fsync(fd)
        raise
    finally:
        os.close(fd)


def _role_main():
    from app.infrastructure_automation.remote_preflight_source import review_remote_source_candidate
    from app.security.authority_files import read_authority_file
    from scripts.devcontainer.runtime_authority_install import _read, runtime_context
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_ledger_transport import _context, _role_key

    if len(sys.argv) not in (4, 6):
        raise _deny()
    role, project, connection = sys.argv[1:4]
    launch = None
    if len(sys.argv) == 6:
        launch = sys.argv[5]
        if sys.argv[4] != '--prewarm' or _HEX.fullmatch(launch) is None:
            raise _deny()
        import signal

        signal.alarm(180)
    if role not in ('reviewer', 'admission', 'transition', 'writer') or os.geteuid() != (
        0 if role == 'writer' else 1000
    ):
        raise _deny()
    old = json.loads(_read_public('intake.json'))
    new = json.loads(_read('intake.json'))
    if (
        old['project'] != project
        or new['project'] != project
        or old['cluster'] != new['cluster']
        or old['image'] != new['image']
    ):
        raise _deny()
    p, _ = _context(project, old['cluster'], old['source'], old['image'], int(connection), writer=role == 'writer')
    pins = runtime_context(project, new['cluster'], new['source'], new['image'])
    if launch is not None:
        sys.stdout.buffer.write(
            canonical_statement(
                {
                    'schema': 'kaori.automation.producer_ready.v1',
                    'role': 'decision-' + role,
                    'project': project,
                    'connection': int(connection),
                    'nonce': None,
                    'launch': launch,
                }
            )
            + b'\n'
        )
        sys.stdout.buffer.flush()
    raw = sys.stdin.buffer.readline(262145) if role == 'writer' else sys.stdin.buffer.read(262145)
    if not 0 < len(raw) <= 262144:
        raise _deny()
    body = json.loads(raw)
    wire = bytes.fromhex(body['wire'])
    scope = body['scope']
    nonce = body['nonce']
    projection = decode_projection(wire, p, scope, nonce=nonce, now=datetime.now(UTC))
    if projection is None:
        raise _deny()
    source_path = '/run/kaori/remote-preflight-source'
    if not os.statvfs(source_path).f_flag & os.ST_RDONLY:
        raise _deny()
    source = review_remote_source_candidate(source_path)
    issued = datetime.now(UTC) if role == 'reviewer' else datetime.fromisoformat(body['issued_at'])

    def current_candidates():
        if runtime_context(project, new['cluster'], new['source'], new['image']) != pins:
            raise _deny()
        if review_remote_source_candidate(source_path) != source:
            raise _deny()
        return decision_candidates(p, pins, projection, source, issued=issued, now=datetime.now(UTC))

    candidates = current_candidates()
    if candidates is None:
        raise _deny()
    # Current measurement file is validated independently by the locked
    # database reader; reviewer/custodian also compare its exact public bytes.
    selector = body['measurement_selector']
    if (
        selector.get('worker_identity') != scope['worker_identity']
        or selector.get('runtime_identity') != scope['runtime_identity']
        or selector.get('request_fingerprint') != scope['request_fingerprint']
        or selector.get('connection_id') != p.connection_id
    ):
        raise _deny()
    measurement_name = 'measurement-' + hashlib.sha256(canonical_statement(selector)).hexdigest() + '.json'
    if role != 'writer':
        raw_receipt = read_authority_file(_DEST, measurement_name)
        if raw_receipt is None or hashlib.sha256(raw_receipt.strip()).hexdigest() != scope['measurement_fingerprint']:
            raise _deny()
    nonces = body['authorization_nonces']
    if set(nonces) != set(_PURPOSES) or any(set(nonces[k]) != {'statement_nonce', 'delivery_nonce'} for k in _PURPOSES):
        raise _deny()
    values = [nonces[k][n] for k in _PURPOSES for n in ('statement_nonce', 'delivery_nonce')]
    if len(set([nonce, *values])) != 5 or not all(type(v) is str and _HEX.fullmatch(v) for v in values):
        raise _deny()
    if role == 'reviewer':
        key = _role_key()
        result = {
            c.purpose: {
                'statement': c.statement.hex(),
                'proofs': authorize_decision(p, key, c, **nonces[c.purpose], now=datetime.now(UTC)),
            }
            for c in candidates
        }
        sys.stdout.buffer.write(canonical_statement({'issued_at': issued.isoformat(), 'approvals': result}))
        return
    approvals = body['approvals']

    def authorized():
        return current_candidates() == candidates and all(
            bytes.fromhex(approvals[c.purpose]['statement']) == c.statement
            and verify_decision_authorization(
                p, c, approvals[c.purpose]['proofs'], **nonces[c.purpose], now=datetime.now(UTC)
            )
            for c in candidates
        )

    if not authorized():
        raise _deny()
    if role in _PURPOSES:
        c = next(c for c in candidates if c.purpose == role)
        sig = sign_decision(p, pins, c, current=authorized, clock=lambda: datetime.now(UTC))
        sys.stdout.buffer.write(canonical_statement({'purpose': role, 'signature': sig.hex()}))
        return
    signatures = tuple(bytes.fromhex(body['signatures'][purpose]) for purpose in _PURPOSES)

    def verify_current():
        if not authorized():
            raise _deny()
        challenge = secrets.token_hex(32)
        print(json.dumps({'kind': 'verify-current', 'challenge': challenge}), flush=True)
        line = sys.stdin.buffer.readline(262145)
        if not 0 < len(line) <= 262144:
            raise _deny()
        fresh = json.loads(line)
        if fresh.get('challenge') != challenge:
            raise _deny()
        timestamp = datetime.now(UTC)
        renewed = decode_projection(bytes.fromhex(fresh['wire']), p, scope, nonce=fresh['nonce'], now=timestamp)
        if (
            renewed is None
            or (
                renewed.appointment,
                renewed.project,
                renewed.scope,
                renewed.admission_selector,
                renewed.transition_selector,
                renewed.target_authority_ref,
                renewed.measured_at,
                renewed.expires_at,
            )
            != (
                projection.appointment,
                projection.project,
                projection.scope,
                projection.admission_selector,
                projection.transition_selector,
                projection.target_authority_ref,
                projection.measured_at,
                projection.expires_at,
            )
            or not authorized()
        ):
            raise _deny()
        return timestamp

    if not install_decision_pair(p, pins, candidates, (signatures[0], signatures[1]), verify_current=verify_current):
        raise _deny()
    print('CURRENT_RUNTIME_DECISION_DELIVERY=PASS; signed evidence only; no runtime or execution authority', flush=True)


if __name__ == '__main__':
    try:
        _role_main()
    except Exception:
        raise SystemExit('Protected runtime decision delivery refused; preserve target.') from None
