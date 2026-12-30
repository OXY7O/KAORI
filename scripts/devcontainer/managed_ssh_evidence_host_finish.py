"""Protected host's public-only qualification, attestation and install boundary.

Standard library only. No provider access or private material input. The
caller owns a checked runtime, a consumed one-time lease and the independent
host signer. Every result must match exact canonical public bytes.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter, canonical_statement
from scripts.devcontainer.managed_ssh_evidence_protocol import decode, frame, write

QUALIFIED = 'kaori.local.managed_ssh_public_qualified.v1'
INSTALLED = 'kaori.local.managed_ssh_public_installed.v1'
FINISHED = 'kaori.local.managed_ssh_workspace.public_finished.v1'
VALIDATE = 'kaori.local.managed_ssh_public_validate.v1'
VALIDATED = 'kaori.local.managed_ssh_public_validated.v1'
PUBLIC = 'kaori.local.managed_ssh_public_job.v1'
WORKSPACE = 'kaori.local.managed_ssh_workspace.public_finish.v1'


def _deny():
    return ValueError('Managed SSH public host finish refused; preserve target.')


def encode(raw):
    return base64.b64encode(raw).decode('ascii')


def _hex(value, size):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def finish_publication(
    *,
    packet,
    payload,
    attempt_ref,
    pin,
    proof_observed_at,
    qualify,
    independent_sign,
    install,
    readback,
    current,
    record_proof,
    clock=lambda: datetime.now(UTC),
):
    """Qualify before attesting, then install and prove all six current drafts."""

    def check():
        now = clock()
        if not timedelta(0) <= now - proof_observed_at <= timedelta(seconds=60) or current() is not True:
            raise _deny()

    stage = 'input'
    try:
        if (
            not _hex(attempt_ref, 64)
            or type(packet) is not bytes
            or not 0 < len(packet) <= 65536
            or type(payload) is not bytes
            or not 0 < len(payload) <= 16384
            or canonical_statement(json.loads(payload)) != payload
            or type(pin) is not bytes
        ):
            raise _deny()
        check()
        message = {
            'schema': PUBLIC,
            'packet': encode(packet),
            'payload': encode(payload),
            'proof_observed_at': proof_observed_at.isoformat(),
            'attempt_ref': attempt_ref,
        }
        expected = {
            'schema': QUALIFIED,
            'attempt_ref': attempt_ref,
            'payload_ref': sha256(payload).hexdigest(),
            'root_pin_ref': sha256(pin).hexdigest(),
        }
        stage = 'qualification'
        if qualify(message) != expected:
            raise _deny()
        check()
        stage = 'ledger-proof'
        record_proof(expected['payload_ref'])
        check()
        stage = 'independent-attestation'
        signature = independent_sign(payload)
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        artifact = canonical_statement({'payload': json.loads(payload), 'signature': signature.hex()})
        artifact_ref = sha256(artifact).hexdigest()
        check()
        stage = 'immutable-install'
        if install({**message, 'signature': signature.hex()}) != {
            'schema': INSTALLED,
            'attempt_ref': attempt_ref,
            'artifact_ref': artifact_ref,
        }:
            raise _deny()
        check()
        read = {
            'schema': WORKSPACE,
            'operation': 'readback',
            'packet': message['packet'],
            'attempt_ref': attempt_ref,
            'proof_observed_at': message['proof_observed_at'],
            'digest': artifact_ref,
        }
        stage = 'six-record-readback'
        if readback(read) != {
            'schema': FINISHED,
            'attempt_ref': attempt_ref,
            'artifact_ref': artifact_ref,
            'readback': 6,
        }:
            raise _deny()
        check()
        return artifact_ref
    except Exception:
        raise ValueError('Managed SSH public host finish refused at ' + stage) from None


def drive_installer(reader, writer, *, expected_ref, finalize):
    """Bounded fresh nonce callbacks; never forward arbitrary request fields."""
    seen = set()
    try:
        if not _hex(expected_ref, 64):
            raise _deny()
        for _ in range(9):
            result = frame(reader)
            if result is None:
                raise _deny()
            if result.get('schema') == INSTALLED:
                if (
                    not seen
                    or set(result) != {'schema', 'attempt_ref', 'artifact_ref'}
                    or result['attempt_ref'] != expected_ref
                    or not _hex(result['artifact_ref'], 64)
                ):
                    raise _deny()
                return result
            if (
                set(result) != {'schema', 'nonce'}
                or result['schema'] != VALIDATE
                or not _hex(result['nonce'], 32)
                or result['nonce'] in seen
                or len(seen) >= 8
            ):
                raise _deny()
            seen.add(result['nonce'])
            value = finalize()
            if (
                type(value) is not dict
                or set(value) != {'name', 'artifact'}
                or type(value['name']) is not str
                or re.fullmatch(r'credential-[a-f0-9]{64}(?:-[0-9]{4})?\.json', value['name']) is None
            ):
                raise _deny()
            decode(value['artifact'], 16384)
            write(writer, {'schema': VALIDATED, 'nonce': result['nonce'], **value})
        raise _deny()
    except Exception:
        raise _deny() from None


PUBLIC_SESSION = 'kaori.local.managed_ssh_workspace.public_session.v1'
PUBLIC_REQUEST = 'kaori.local.managed_ssh_workspace.public_request.v1'


def public_deadline(proof_observed_at, *, cap=45):
    """The original proof clock is never reset by prewarming or opening a job."""
    remaining = 60 - (datetime.now(UTC) - proof_observed_at).total_seconds()
    if not 0 < remaining <= 60 or not 0 < cap <= 60:
        raise _deny()
    return time.monotonic() + min(cap, remaining)


@contextmanager
def public_workspace_session(command, *, packet, attempt_ref, proof_observed_at, prepared_job=None):
    """Bind an idle ready public workspace only to the observed current proof."""
    remaining = 60 - (datetime.now(UTC) - proof_observed_at).total_seconds()
    if not 0 < remaining <= 60 or not _hex(attempt_ref, 64) or (bool(command) == (prepared_job is not None)):
        raise _deny()
    deadline = time.monotonic() + remaining
    fields = {'attempt_ref': attempt_ref, 'packet': encode(packet), 'proof_observed_at': proof_observed_at.isoformat()}
    child = None
    writer = reader = None
    seq = 0
    done = False
    started = False

    def prewarm():
        nonlocal child, writer, reader, started
        if started:
            return
        if time.monotonic() >= deadline:
            raise _deny()
        if prepared_job is None:
            child = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
            )
            writer = _DeadlineWriter(child.stdin.fileno(), deadline)
            reader = _DeadlineReader(child.stdout.fileno(), deadline)
        else:
            reader, writer = prepared_job.streams(deadline=deadline)
        started = True
        write(writer, {'schema': PUBLIC_SESSION, **fields})
        if frame(reader) != {'schema': 'kaori.local.managed_ssh_workspace.public_ready.v1', 'attempt_ref': attempt_ref}:
            raise _deny()

    def request(message):
        nonlocal seq, done
        prewarm()
        if (
            done
            or seq >= 9
            or message.get('schema') != WORKSPACE
            or any(message.get(k) != v for k, v in fields.items())
        ):
            raise _deny()
        seq += 1
        write(writer, {'schema': PUBLIC_REQUEST, 'sequence': seq, 'message': message})
        response = frame(reader)
        if response is None or response.get('schema') != FINISHED or response.get('attempt_ref') != attempt_ref:
            raise _deny()
        if message.get('operation') == 'readback':
            done = True
            if prepared_job is not None:
                prepared_job.finish(deadline=deadline)
            elif child.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
                raise _deny()
        return response

    request.prewarm = prewarm
    try:
        yield request
        if not done:
            raise _deny()
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()
