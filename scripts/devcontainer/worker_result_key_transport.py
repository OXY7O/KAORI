"""Fixed result-key role transport (#5557), with fresh independent readback.

The private parent obtains the worker offer from its observed pipe and supplies
a fresh, authenticated DB projection for each custody/writer challenge. Each
role job has only its own material; none has database and signer together.
No native enrollment, execution, or live deployment registration.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import BinaryIO, cast

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.remote_ssh_material_operator import MaterialUseReceipt, decode_material_plan
from app.bootstrap.result_key_operator import (
    ResultKeyContext,
    context_wire,
    decode_result_context,
    valid_result_context,
)
from app.bootstrap.result_transaction_operator import LaunchIdentity, _valid_launch
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_attempt_authority import MAX_READ_ONLY_ATTEMPT_SECONDS
from app.infrastructure_automation.remote_runtime_measurement import _digest, _time
from scripts.devcontainer.portable_worker_custody_setup import RELATIVE, _binding, _job, _mount, require
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)
from scripts.devcontainer.worker_ledger_transport import decode_read_proof, encode_read_proof
from scripts.devcontainer.worker_result_key_delivery import (
    ResultKeyAuthorization,
    ResultKeyCandidate,
    ResultKeyOffer,
    authorize_result_key,
    authorize_worker_start,
    install_result_key,
    result_key_candidate,
    sign_result_key,
    signed_result_key,
    verify_result_authorization,
)
from scripts.devcontainer.worker_ssh_material import authorize_material_read

_MAX = 131072
_ROLES = ('reviewer-key', 'reviewer-current', 'reviewer-start', 'reviewer-material', 'custody', 'writer')


def _deny() -> ValueError:
    return ValueError('Protected result-key transport refused')


def _parse(raw: bytes) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX:
        raise _deny()
    obj = json.loads(raw)
    if type(obj) is not dict or canonical_statement(obj) != raw:
        raise _deny()
    return obj


def _context_from(packet: dict, p: PrincipalAppointment, now: datetime) -> ResultKeyContext:
    context = decode_result_context(bytes.fromhex(packet['context']), p, packet['scope'], now=now)
    if context is None:
        raise _deny()
    return context


@dataclass(frozen=True, slots=True, repr=False)
class DeliveryRequest:
    context: ResultKeyContext
    offer: ResultKeyOffer
    signing_nonce: str
    delivery_nonce: str


@dataclass(frozen=True, slots=True, repr=False)
class AuthorizedDelivery:
    request: DeliveryRequest
    candidate: ResultKeyCandidate
    authorization: ResultKeyAuthorization


def delivery_request_wire(req: DeliveryRequest) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_key_delivery_intent.v1',
            'scope': req.context.scope,
            'context': context_wire(req.context).hex(),
            'public_key': req.offer.public_key.hex(),
            'possession_proof': req.offer.proof.hex(),
            'signing_nonce': req.signing_nonce,
            'delivery_nonce': req.delivery_nonce,
        }
    )


def decode_delivery_request(raw: bytes, p: PrincipalAppointment, *, now: datetime) -> DeliveryRequest | None:
    try:
        obj = _parse(raw)
        context = _context_from(obj, p, now)
        req = DeliveryRequest(
            context,
            ResultKeyOffer(bytes.fromhex(obj['public_key']), bytes.fromhex(obj['possession_proof'])),
            obj['signing_nonce'],
            obj['delivery_nonce'],
        )
        if (
            not all(_digest(n) for n in (req.signing_nonce, req.delivery_nonce))
            or len({req.signing_nonce, req.delivery_nonce, context.scope['launch_nonce']}) != 3
            or result_key_candidate(p, context, req.offer, issued_at=now, now=now) is None
            or delivery_request_wire(req) != raw
        ):
            return None
        return req
    except Exception:
        return None


def authorized_wire(value: AuthorizedDelivery) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_key_delivery_authorized.v1',
            'request': delivery_request_wire(value.request).hex(),
            'statement': value.candidate.statement.hex(),
            'signing': encode_read_proof(value.authorization.signing).hex(),
            'delivery': encode_read_proof(value.authorization.delivery).hex(),
        }
    )


def authorize_delivery(p: PrincipalAppointment, key: Ed25519PrivateKey, raw: bytes, *, now: datetime) -> bytes | None:
    try:
        req = decode_delivery_request(raw, p, now=now)
        if req is None:
            return None
        candidate = result_key_candidate(p, req.context, req.offer, issued_at=now, now=now)
        if candidate is None:
            return None
        authorization = authorize_result_key(
            p,
            key,
            req.context,
            req.offer,
            candidate,
            observed_launch_nonce=req.context.scope['launch_nonce'],
            signing_nonce=req.signing_nonce,
            delivery_nonce=req.delivery_nonce,
            now=now,
        )
        return authorized_wire(AuthorizedDelivery(req, candidate, authorization)) if authorization else None
    except Exception:
        return None


def decode_authorized_delivery(raw: bytes, p: PrincipalAppointment, *, now: datetime) -> AuthorizedDelivery | None:
    try:
        obj = _parse(raw)
        req = decode_delivery_request(bytes.fromhex(obj['request']), p, now=now)
        if req is None:
            return None
        statement = bytes.fromhex(obj['statement'])
        issued = _time(_parse(statement)['issued_at'])
        if issued is None:
            return None
        candidate = result_key_candidate(p, req.context, req.offer, issued_at=issued, now=now)
        signing = decode_read_proof(bytes.fromhex(obj['signing']), expected_nonce=req.signing_nonce)
        delivery = decode_read_proof(bytes.fromhex(obj['delivery']), expected_nonce=req.delivery_nonce)
        if candidate is None or candidate.statement != statement or signing is None or delivery is None:
            return None
        auth = ResultKeyAuthorization(signing, delivery)
        value = AuthorizedDelivery(req, candidate, auth)
        if (
            not verify_result_authorization(
                p,
                req.context,
                req.offer,
                candidate,
                auth,
                signing_nonce=req.signing_nonce,
                delivery_nonce=req.delivery_nonce,
                now=now,
            )
            or authorized_wire(value) != raw
        ):
            return None
        return value
    except Exception:
        return None


def confirm_current_context(
    p: PrincipalAppointment, key: Ed25519PrivateKey, context: ResultKeyContext, *, nonce: str, now: datetime
) -> RoleProof | None:
    try:
        if (
            key.public_key().public_bytes_raw() != p.reviewer_key
            or not valid_result_context(p, context, now=now)
            or context.started_at is not None
            or nonce == context.scope['launch_nonce']
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='confirm-result-context',
            content_ref=sha256(context_wire(context)).hexdigest(),
            nonce=nonce,
            issued_at=now,
            expires_at=min(context.expires_at, now + timedelta(seconds=60)),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None


def current_response(context: ResultKeyContext, proof: RoleProof) -> bytes:
    return canonical_statement(
        {
            'kind': 'result-context-current',
            'context': context_wire(context).hex(),
            'scope': context.scope,
            'proof': encode_read_proof(proof).hex(),
        }
    )


def verify_current_response(
    raw: bytes, p: PrincipalAppointment, expected: ResultKeyContext, *, nonce: str, now: datetime
) -> ResultKeyContext | None:
    try:
        obj = _parse(raw)
        context = _context_from(obj, p, now)
        proof = decode_read_proof(bytes.fromhex(obj['proof']), expected_nonce=nonce)
        if (
            proof is None
            or context != expected
            or context.started_at is not None
            or current_response(context, proof) != raw
            or not verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='confirm-result-context',
                content_ref=sha256(context_wire(context)).hexdigest(),
                nonce=nonce,
                now=now,
            )
        ):
            return None
        return context
    except Exception:
        return None


def authorize_committed_material(
    p: PrincipalAppointment, key: Ed25519PrivateKey, context: ResultKeyContext, raw: bytes, *, nonce: str, now: datetime
) -> RoleProof | None:
    try:
        obj = _parse(raw)
        plan = decode_material_plan(bytes.fromhex(obj['plan']), context, now=now)
        item = obj['receipt']
        expires = _time(item['expires_at'])
        if plan is None or expires is None or not _digest(item['fingerprint']) or not _digest(item['plan_fingerprint']):
            return None
        receipt = MaterialUseReceipt(item['fingerprint'], item['plan_fingerprint'], item['job_public_id'], expires)
        if (
            canonical_statement(
                {
                    'schema': 'kaori.automation.committed_material_use.v1',
                    'plan': obj['plan'],
                    'receipt': {**asdict(receipt), 'expires_at': expires.isoformat()},
                }
            )
            != raw
        ):
            return None
        return authorize_material_read(p, key, context, plan, receipt, nonce=nonce, now=now)
    except Exception:
        return None


def reviewer_context_wire(context: ResultKeyContext, nonce: str, *, material: bytes | None = None) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_context_review.v1',
            'scope': context.scope,
            'context': context_wire(context).hex(),
            'nonce': nonce,
            'material': material.hex() if material is not None else None,
        }
    )


def _review_context(p: PrincipalAppointment, key: Ed25519PrivateKey, raw: bytes, role: str, now: datetime) -> bytes:
    obj = _parse(raw)
    context = _context_from(obj, p, now)
    nonce = obj['nonce']
    material = bytes.fromhex(obj['material']) if obj['material'] is not None else None
    if reviewer_context_wire(context, nonce, material=material) != raw:
        raise _deny()
    if role == 'reviewer-current' and material is None:
        proof = confirm_current_context(p, key, context, nonce=nonce, now=now)
        if proof is None:
            raise _deny()
        return current_response(context, proof)
    if role == 'reviewer-start' and material is None:
        proof = authorize_worker_start(p, key, context, nonce=nonce, now=now)
    elif role == 'reviewer-material' and material is not None:
        proof = authorize_committed_material(p, key, context, material, nonce=nonce, now=now)
    else:
        raise _deny()
    if proof is None:
        raise _deny()
    return encode_read_proof(proof)


def custody_packet(approved: bytes, signature: bytes | None = None) -> bytes:
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_key_custody_intake.v1',
            'approved': approved.hex(),
            'signature': signature.hex() if signature is not None else None,
        }
    )


def _line(reader: BinaryIO) -> bytes:
    raw = reader.readline(_MAX + 1)
    if not 0 < len(raw) <= _MAX or not raw.endswith(b'\n'):
        raise _deny()
    return raw[:-1]


def _send(writer: BinaryIO, raw: bytes) -> None:
    if not 0 < len(raw) < _MAX:
        raise _deny()
    data = memoryview(raw + b'\n')
    while data:
        n = writer.write(data)
        if type(n) is not int or n <= 0:
            raise _deny()
        data = data[n:]
    writer.flush()


def serve_guarded(
    p: PrincipalAppointment,
    role: str,
    reader: BinaryIO,
    writer: BinaryIO,
    *,
    clock=lambda: datetime.now(UTC),
    expected_launch: LaunchIdentity | None = None,
    binding_current: Callable[[], bool] = lambda: True,
) -> None:
    raw = _line(reader)
    obj = _parse(raw)
    approved = bytes.fromhex(obj['approved'])
    signature = bytes.fromhex(obj['signature']) if obj['signature'] is not None else None
    value = decode_authorized_delivery(approved, p, now=clock())
    if value is None or custody_packet(approved, signature) != raw or not binding_current():
        raise _deny()
    req = value.request
    if expected_launch is not None and (req.context.scope['task_id'], req.context.scope['launch_nonce']) != (
        expected_launch.task_id,
        expected_launch.launch_nonce,
    ):
        raise _deny()

    def current():
        if not binding_current():
            return None
        nonce = secrets.token_hex(32)
        _send(writer, canonical_statement({'kind': 'verify-current', 'challenge': nonce}))
        result = verify_current_response(_line(reader), p, req.context, nonce=nonce, now=clock())
        return result if binding_current() else None

    if role == 'custody' and signature is None:
        sig = sign_result_key(
            p,
            req.context,
            req.offer,
            value.candidate,
            value.authorization,
            signing_nonce=req.signing_nonce,
            delivery_nonce=req.delivery_nonce,
            current=current,
            clock=clock,
        )
        _send(writer, canonical_statement({'kind': 'signed-result-key', 'signature': sig.hex()}))
    elif role == 'writer' and signature is not None and len(signature) == 64:
        if not install_result_key(
            p,
            req.context,
            req.offer,
            value.candidate,
            value.authorization,
            signature,
            signing_nonce=req.signing_nonce,
            delivery_nonce=req.delivery_nonce,
            current=current,
            clock=clock,
        ):
            raise _deny()
        _send(writer, canonical_statement({'kind': 'result-key-installed'}))
    else:
        raise _deny()


def guarded_ready(role: str, launch: LaunchIdentity) -> dict:
    if role not in ('custody', 'writer') or not _valid_launch(launch):
        raise _deny()
    return {'schema': 'kaori.automation.result_key_role_ready.v1', 'role': role, 'launch': asdict(launch)}


def serve_prewarmed_guarded(
    p: PrincipalAppointment,
    role: str,
    launch: LaunchIdentity,
    reader: BinaryIO,
    writer: BinaryIO,
    *,
    current: Callable[[], bool],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    # No role operation, token issuance or writer access before exact queued
    # context and fresh reviewer proofs arrive. This role has one request only.
    if not current():
        raise _deny()
    _send(writer, canonical_statement(guarded_ready(role, launch)))
    serve_guarded(p, role, reader, writer, clock=clock, expected_launch=launch, binding_current=current)


def result_key_job(
    *, project: str, cluster: str, source: str, image: str, checkout: str, connection_id: int, role: str
) -> list[str]:
    _binding(project, cluster, source, image)
    require(role in _ROLES and type(connection_id) is int and connection_id > 0, 'Exact result-key role required')
    args = _job(project, checkout, network=project + '_default' if role == 'custody' else 'none')
    args += ['--interactive', '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m']
    for name in ('intake.json', 'output/public-pins.json'):
        args += [
            '--mount',
            _mount(project, RELATIVE + '/' + name, '/run/kaori/worker-attachment-input/' + name.rsplit('/', 1)[-1]),
        ]
    args += [
        '--mount',
        _mount(project, 'worker-deployment-principals/registration', '/run/kaori/worker-deployment-principals'),
        '--mount',
        f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy'
        + ('' if role == 'writer' else ',readonly'),
    ]
    if role.startswith('reviewer-'):
        args += [
            '--mount',
            _mount(
                project, 'worker-deployment-principals/reviewer/identity.pem', '/run/kaori/principal-role/identity.pem'
            ),
        ]
        if role == 'reviewer-material':
            args += [
                '--mount',
                f'type=volume,source={project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            ]
    elif role == 'custody':
        args += [
            '--mount',
            _mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
            '--mount',
            _mount(
                project, RELATIVE + '/identities/measurement.pem', '/run/kaori/worker-authority-custody/measurement.pem'
            ),
            '-e',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
            '-e',
            'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        ]
    else:
        args[args.index('--user') + 1] = '0:0'
        args += ['--cap-add', 'DAC_OVERRIDE']
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_result_key_transport',
        role,
        project,
        str(connection_id),
    ]


def main() -> None:
    from scripts.devcontainer.worker_attachment_install import _read_public
    from scripts.devcontainer.worker_ledger_transport import _context, _role_key

    if len(sys.argv) not in (4, 8):
        raise _deny()
    role, project, connection = sys.argv[1:4]
    launch = None
    if len(sys.argv) == 8:
        if sys.argv[4] != '--prewarm' or role not in ('custody', 'writer'):
            raise _deny()
        launch = LaunchIdentity(*sys.argv[5:8])
        if not _valid_launch(launch):
            raise _deny()
        import signal

        signal.alarm(180)  # prewarm lifetime only; queued context deadline is unchanged
    if role not in _ROLES or os.geteuid() != (0 if role == 'writer' else 1000):
        raise _deny()
    intake = json.loads(_read_public('intake.json'))
    if intake['project'] != project:
        raise _deny()

    def binding():
        return _context(
            project, intake['cluster'], intake['source'], intake['image'], int(connection), writer=role == 'writer'
        )

    p, native = binding()
    if role in ('custody', 'writer'):
        if launch is None:
            serve_guarded(p, role, sys.stdin.buffer, sys.stdout.buffer)
        else:
            serve_prewarmed_guarded(
                p, role, launch, sys.stdin.buffer, sys.stdout.buffer, current=lambda: binding() == (p, native)
            )
        return
    raw = sys.stdin.buffer.read(_MAX + 1)
    if role == 'reviewer-key':
        result = authorize_delivery(p, _role_key(), raw, now=datetime.now(UTC))
        if result is None:
            raise _deny()
    else:
        result = _review_context(p, _role_key(), raw, role, datetime.now(UTC))
    sys.stdout.buffer.write(result)


def _remaining(context: ResultKeyContext) -> float:
    seconds = (context.expires_at - datetime.now(UTC)).total_seconds()
    if not 0 < seconds <= (MAX_READ_ONLY_ATTEMPT_SECONDS if context.attempt_authority is not None else 60):
        raise _deny()
    return seconds


def _role_call(args: list[str], raw: bytes, context: ResultKeyContext) -> bytes:
    try:
        result = subprocess.run(
            ['docker', *args],
            input=raw,
            capture_output=True,
            check=True,
            timeout=_remaining(context),
        )
        if not 0 < len(result.stdout) <= _MAX:
            raise _deny()
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        raise _deny() from None


def _guarded_call(
    args: list[str],
    raw: bytes,
    context: ResultKeyContext,
    refresh: Callable[[str], bytes],
    *,
    terminal: str,
) -> dict:
    """Bounded role pipe, not a user-selected command or reusable provider port."""
    import select

    deadline = time.monotonic() + _remaining(context)
    seen = set()
    data = bytearray()
    with subprocess.Popen(
        ['docker', *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as process:
        reader, writer = process.stdout, process.stdin
        assert reader is not None and writer is not None
        try:
            _send(cast(BinaryIO, writer), raw)
            while time.monotonic() < deadline:
                if b'\n' not in data:
                    wait = deadline - time.monotonic()
                    if wait <= 0 or not select.select([reader], [], [], wait)[0]:
                        raise _deny()
                    block = os.read(reader.fileno(), 65536)
                    if not block or len(data) + len(block) > _MAX:
                        raise _deny()
                    data.extend(block)
                    continue
                line, _, tail = data.partition(b'\n')
                data = bytearray(tail)
                obj = _parse(bytes(line))
                if obj.get('kind') == terminal:
                    if not seen or data:
                        raise _deny()
                    writer.close()
                    if process.wait(timeout=max(0.1, deadline - time.monotonic())) != 0 or reader.read(1):
                        raise _deny()
                    return obj
                nonce = obj.get('challenge')
                if (
                    set(obj) != {'kind', 'challenge'}
                    or obj['kind'] != 'verify-current'
                    or type(nonce) is not str
                    or not _digest(nonce)
                    or nonce in seen
                    or len(seen) >= 8
                ):
                    raise _deny()
                seen.add(nonce)
                reply = refresh(nonce)
                if time.monotonic() >= deadline:
                    raise _deny()
                _send(cast(BinaryIO, writer), reply)
            raise _deny()
        finally:
            if process.poll() is None:
                if not writer.closed:
                    writer.close()  # EOF lets the exact candidate writer revoke on failure.
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


def deliver_result_key(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    offer: ResultKeyOffer,
    *,
    source: str,
    image: str,
    checkout: str,
    current_context: Callable[[], ResultKeyContext | None],
    reviewer_exchange: Callable[[str, str, bytes, datetime], bytes] | None = None,
    guarded_exchange: Callable[[str, bytes, ResultKeyContext, Callable[[str], bytes], str], dict] | None = None,
) -> bool:
    """Connect isolated roles; caller supplies fresh authenticated DB readback.

    The caller may only provide its actual observed worker offer. This function
    has no command dispatch, native enrollment, worker process, or DB write.
    All role challenges share the original context deadline; no retry.
    """

    def current():
        if current_context() != context or not valid_result_context(p, context, now=datetime.now(UTC)):
            raise _deny()
        return context

    def args(role: str):
        return result_key_job(
            project=p.project,
            cluster=p.cluster,
            source=source,
            image=image,
            checkout=checkout,
            connection_id=p.connection_id,
            role=role,
        )

    def refresh(nonce: str):
        fresh = current()
        wire = reviewer_context_wire(fresh, nonce)
        raw = (
            reviewer_exchange('reviewer-current', nonce, wire, fresh.expires_at)
            if reviewer_exchange is not None
            else _role_call(args('reviewer-current'), wire, fresh)
        )
        if verify_current_response(raw, p, fresh, nonce=nonce, now=datetime.now(UTC)) != fresh:
            raise _deny()
        return raw

    try:
        current()
        req = DeliveryRequest(context, offer, secrets.token_hex(32), secrets.token_hex(32))
        raw = delivery_request_wire(req)
        approved = (
            reviewer_exchange('reviewer-key', secrets.token_hex(32), raw, context.expires_at)
            if reviewer_exchange is not None
            else _role_call(args('reviewer-key'), raw, context)
        )
        value = decode_authorized_delivery(approved, p, now=datetime.now(UTC))
        if value is None or value.request != req:
            raise _deny()
        current()
        signed = (
            guarded_exchange('custody', custody_packet(approved), context, refresh, 'signed-result-key')
            if guarded_exchange is not None
            else _guarded_call(
                args('custody'), custody_packet(approved), context, refresh, terminal='signed-result-key'
            )
        )
        if set(signed) != {'kind', 'signature'}:
            raise _deny()
        signature = bytes.fromhex(signed['signature'])
        signed_result_key(value.candidate, signature, p.runtime_root, now=datetime.now(UTC))
        current()
        installed = (
            guarded_exchange('writer', custody_packet(approved, signature), context, refresh, 'result-key-installed')
            if guarded_exchange is not None
            else _guarded_call(
                args('writer'), custody_packet(approved, signature), context, refresh, terminal='result-key-installed'
            )
        )
        if installed != {'kind': 'result-key-installed'}:
            raise _deny()
        current()
        return True
    except Exception:
        return False


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected result-key role refused; preserve target.') from None
