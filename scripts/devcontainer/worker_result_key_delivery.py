"""Exact worker-owned result public key, independent native receipt delivery.

The appointed reviewer consumes only a protected current paired-attempt
projection and an offer obtained on the independently observed worker pipe.
Existing measurement custody signs the narrow result-key schema; the isolated
writer holds no signer/database authority. No execution or credential access.
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.bootstrap.result_key_operator import ResultKeyContext, context_wire, valid_result_context
from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_attempt_authority import consumed_attempt_wire
from app.infrastructure_automation.remote_result_handoff import _binding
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
from scripts.devcontainer.issuer_receipt import _read_public_install_file
from scripts.devcontainer.worker_authority_delivery import _DESTINATION, _open_writer, _pin_readback, _writer_mount
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    role_statement,
    verify_role_proof,
)


def _deny() -> ValueError:
    return ValueError('Protected result-key authorization refused')


@dataclass(frozen=True, slots=True, repr=False)
class ResultKeyOffer:
    public_key: bytes
    proof: bytes


def offer_statement(context: ResultKeyContext, key: bytes) -> bytes:
    if type(key) is not bytes or len(key) != 32:
        raise _deny()
    return canonical_statement(
        {
            'schema': 'kaori.automation.result_key_possession.v1',
            'context_sha256': sha256(context_wire(context)).hexdigest(),
            'public_key': key.hex(),
        }
    )


@dataclass(frozen=True, slots=True, repr=False)
class ResultKeyCandidate:
    name: str
    statement: bytes
    expires_at: datetime


def result_key_candidate(
    p: PrincipalAppointment, context: ResultKeyContext, offer: ResultKeyOffer, *, issued_at: datetime, now: datetime
) -> ResultKeyCandidate | None:
    try:
        if (
            not valid_result_context(p, context, now=now)
            or context.started_at is not None
            or type(offer) is not ResultKeyOffer
            or offer.public_key in (p.runtime_root, p.review_root, p.reviewer_key, p.observer_key, p.provenance_key)
            or not context.measurement.measured_at <= issued_at <= now < context.expires_at
            or type(offer.proof) is not bytes
            or len(offer.proof) != 64
        ):
            return None
        Ed25519PublicKey.from_public_bytes(offer.public_key).verify(
            offer.proof, offer_statement(context, offer.public_key)
        )
        binding: dict[str, object] = {**_binding(context.binding)}
        body = {
            'schema': 'kaori.automation.remote_result_key.v1',
            'state': 'active',
            'binding': binding,
            'public_key': offer.public_key.hex(),
            'issued_at': issued_at.isoformat(),
            'expires_at': context.expires_at.isoformat(),
        }
        if context.attempt_authority is not None:
            body['schema'] = 'kaori.automation.remote_result_key.v2'
            body['attempt_authority_ref'] = sha256(consumed_attempt_wire(context.attempt_authority)).hexdigest()
        return ResultKeyCandidate(
            'result-key-' + sha256(canonical_statement(binding)).hexdigest() + '.json',
            canonical_statement(body),
            context.expires_at,
        )
    except Exception:
        return None


def _authorization_ref(context: ResultKeyContext, offer: ResultKeyOffer, candidate: ResultKeyCandidate) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.result_key_authorization.v1',
                'context': sha256(context_wire(context)).hexdigest(),
                'offer': offer.proof.hex(),
                'statement': sha256(candidate.statement).hexdigest(),
            }
        )
    ).hexdigest()


@dataclass(frozen=True, slots=True, repr=False)
class ResultKeyAuthorization:
    signing: RoleProof
    delivery: RoleProof


def authorize_result_key(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    context: ResultKeyContext,
    offer: ResultKeyOffer,
    candidate: ResultKeyCandidate,
    *,
    observed_launch_nonce: str,
    signing_nonce: str,
    delivery_nonce: str,
    now: datetime,
) -> ResultKeyAuthorization | None:
    """Only the isolated reviewer may supply its independently observed launch."""
    try:
        issued = _time(json.loads(candidate.statement)['issued_at'])
        if (
            issued is None
            or observed_launch_nonce != context.scope['launch_nonce']
            or signing_nonce == delivery_nonce
            or key.public_key().public_bytes_raw() != p.reviewer_key
            or result_key_candidate(p, context, offer, issued_at=issued, now=now) != candidate
        ):
            return None
        ref = _authorization_ref(context, offer, candidate)

        def prove(operation, nonce):
            statement = role_statement(
                p,
                role='reviewer',
                operation=operation,
                content_ref=ref,
                nonce=nonce,
                issued_at=now,
                expires_at=min(context.expires_at, now + timedelta(seconds=60)),
            )
            return RoleProof(statement, key.sign(statement), nonce)

        return ResultKeyAuthorization(
            prove('authorize-result-key', signing_nonce), prove('deliver-result-key', delivery_nonce)
        )
    except Exception:
        return None


def verify_result_authorization(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    offer: ResultKeyOffer,
    candidate: ResultKeyCandidate,
    authorization: ResultKeyAuthorization,
    *,
    signing_nonce: str,
    delivery_nonce: str,
    now: datetime,
) -> bool:
    try:
        issued = _time(json.loads(candidate.statement)['issued_at'])
        if (
            issued is None
            or type(authorization) is not ResultKeyAuthorization
            or signing_nonce == delivery_nonce
            or result_key_candidate(p, context, offer, issued_at=issued, now=now) != candidate
        ):
            return False
        ref = _authorization_ref(context, offer, candidate)
        return all(
            proof.nonce == nonce
            and verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation=operation,
                content_ref=ref,
                nonce=nonce,
                now=now,
            )
            for proof, operation, nonce in (
                (authorization.signing, 'authorize-result-key', signing_nonce),
                (authorization.delivery, 'deliver-result-key', delivery_nonce),
            )
        )
    except Exception:
        return False


def signed_result_key(candidate: ResultKeyCandidate, signature: bytes, pin: bytes, *, now: datetime) -> bytes:
    payload = json.loads(candidate.statement)
    issued, expires = _time(payload['issued_at']), _time(payload['expires_at'])
    v2 = payload.get('schema') == 'kaori.automation.remote_result_key.v2'
    if (
        issued is None
        or expires is None
        or expires != candidate.expires_at
        or candidate.name != 'result-key-' + sha256(canonical_statement(payload['binding'])).hexdigest() + '.json'
        or set(payload)
        != (
            {'schema', 'state', 'binding', 'public_key', 'issued_at', 'expires_at'}
            | ({'attempt_authority_ref'} if v2 else set())
        )
        or (not v2 and payload['schema'] != 'kaori.automation.remote_result_key.v1')
        or (
            v2
            and (
                not isinstance(payload['attempt_authority_ref'], str)
                or re.fullmatch(r'[a-f0-9]{64}', payload['attempt_authority_ref']) is None
            )
        )
        or payload['state'] != 'active'
        or payload['public_key'] == pin.hex()
        or canonical_statement(payload) != candidate.statement
        or not verify_statement(
            candidate.statement,
            issued_at=issued,
            expires_at=expires,
            signature=signature,
            verification_key=Ed25519PublicKey.from_public_bytes(pin),
            now=now,
        )
    ):
        raise _deny()
    return canonical_statement({'payload': payload, 'signature': signature.hex()})


def sign_result_key(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    offer: ResultKeyOffer,
    candidate: ResultKeyCandidate,
    authorization: ResultKeyAuthorization,
    *,
    signing_nonce: str,
    delivery_nonce: str,
    current: Callable[[], ResultKeyContext | None],
    clock: Callable[[], datetime],
) -> bytes:
    """Use the installed measurement purpose, not a generic native signing API."""
    try:

        def check():
            ts = clock()
            if current() != context or not verify_result_authorization(
                p,
                context,
                offer,
                candidate,
                authorization,
                signing_nonce=signing_nonce,
                delivery_nonce=delivery_nonce,
                now=ts,
            ):
                raise _deny()
            return ts

        check()
        transport, token = acquire_worker_custody_token(
            project=p.project,
            purpose='measurement',
            cluster_id=p.cluster,
            expected_public_sha256=p.measurement_identity_ref,
        )
        _, _, mount, key = worker_custody_contract(p.project, 'measurement')
        binding = TransitIssuerBinding(
            'openbao', 'https://secret-store:8200', p.cluster, '', mount, key, 1, sha256(p.runtime_root).hexdigest()
        )

        def verify_pin():
            _require_current_cluster(transport, cluster_id=p.cluster)
            status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
            if status != 200 or qualify_transit_public_key(response.get('data'), binding) != p.runtime_root:
                raise _deny()

        verify_pin()
        check()
        status, response = transport._request(
            f'/v1/{mount}/sign/{key}',
            method='POST',
            token=token,
            payload={'input': base64.b64encode(candidate.statement).decode('ascii'), 'key_version': 1},
        )
        signature = (
            decode_transit_signature(response.get('data', {}).get('signature'), key_version=1)
            if status == 200
            else None
        )
        verify_pin()
        if signature is None:
            raise _deny()
        signed_result_key(candidate, signature, p.runtime_root, now=check())
        return signature
    except Exception:
        raise _deny() from None


def install_result_key(
    p: PrincipalAppointment,
    context: ResultKeyContext,
    offer: ResultKeyOffer,
    candidate: ResultKeyCandidate,
    authorization: ResultKeyAuthorization,
    signature: bytes,
    *,
    signing_nonce: str,
    delivery_nonce: str,
    current: Callable[[], ResultKeyContext | None],
    clock: Callable[[], datetime],
) -> bool:
    fd = _open_writer(p.project)
    stage = None
    installed = False
    wire = None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)

        def check():
            now = clock()
            if (
                not _writer_mount(p.project)
                or current() != context
                or not verify_result_authorization(
                    p,
                    context,
                    offer,
                    candidate,
                    authorization,
                    signing_nonce=signing_nonce,
                    delivery_nonce=delivery_nonce,
                    now=now,
                )
            ):
                raise _deny()
            opened, actual = os.fstat(fd), os.stat(_DESTINATION, follow_symlinks=False)
            if (opened.st_dev, opened.st_ino) != (actual.st_dev, actual.st_ino):
                raise _deny()
            _pin_readback(fd, p.review_root, p.runtime_root)
            return signed_result_key(candidate, signature, p.runtime_root, now=now)

        wire = check()
        try:
            previous = _read_public_install_file(fd, candidate.name, 16384)
        except FileNotFoundError:
            previous = None
        if previous is not None:
            if previous != wire or check() != wire:
                raise _deny()
            return True
        stage = '.result-key-' + secrets.token_hex(16)
        out = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400, dir_fd=fd)
        with os.fdopen(out, 'wb') as stream:
            stream.write(wire)
            stream.flush()
            os.fchmod(stream.fileno(), 0o444)
            os.fsync(stream.fileno())
        if check() != wire:
            raise _deny()
        os.link(stage, candidate.name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        installed = True
        os.fsync(fd)
        if check() != wire or _read_public_install_file(fd, candidate.name, 16384) != wire:
            raise _deny()
        return True
    except Exception:
        if installed and _read_public_install_file(fd, candidate.name, 16384) == wire:
            os.unlink(candidate.name, dir_fd=fd)
        raise _deny() from None
    finally:
        if stage is not None:
            try:
                os.unlink(stage, dir_fd=fd)
            except FileNotFoundError:
                pass
        os.fsync(fd)
        os.close(fd)


def authorize_worker_start(
    p: PrincipalAppointment, key: Ed25519PrivateKey, context: ResultKeyContext, *, nonce: str, now: datetime
) -> RoleProof | None:
    try:
        if (
            not valid_result_context(p, context, now=now)
            or context.started_at is None
            or nonce != context.scope['launch_nonce']
            or key.public_key().public_bytes_raw() != p.reviewer_key
        ):
            return None
        statement = role_statement(
            p,
            role='reviewer',
            operation='confirm-result-start',
            content_ref=sha256(context_wire(context)).hexdigest(),
            nonce=nonce,
            issued_at=now,
            expires_at=min(context.expires_at, now + timedelta(seconds=60)),
        )
        return RoleProof(statement, key.sign(statement), nonce)
    except Exception:
        return None
