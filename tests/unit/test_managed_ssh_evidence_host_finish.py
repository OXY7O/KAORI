"""Host-side public publication protocol and fail-closed exact readback."""

import io
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


@pytest.mark.parametrize(
    'variant', ['valid', 'bad-qualification', 'bad-signature', 'bad-artifact', 'bad-readback', 'stale']
)
def test_public_finish_order_and_exact_readback(variant):
    from scripts.devcontainer import managed_ssh_evidence_host_finish as host

    packet = canonical_statement({'fixture': True})
    payload = canonical_statement({'fixture_public': True})
    ref = 'a' * 64
    pin = b'fixture-root-pin'
    now = datetime.now(UTC)
    calls = []

    def qualify(message):
        calls.append('qualify')
        return {
            'schema': host.QUALIFIED,
            'attempt_ref': ref,
            'payload_ref': sha256(payload).hexdigest(),
            'root_pin_ref': sha256(pin).hexdigest() if variant != 'bad-qualification' else '0' * 64,
        }

    def sign(raw):
        calls.append('sign')
        assert raw == payload
        return b'x' * 64 if variant != 'bad-signature' else b'x'

    artifact = canonical_statement({'payload': {'fixture_public': True}, 'signature': (b'x' * 64).hex()})
    digest = sha256(artifact).hexdigest()

    def install(message):
        calls.append('install')
        return {
            'schema': host.INSTALLED,
            'attempt_ref': ref,
            'artifact_ref': digest if variant != 'bad-artifact' else '0' * 64,
        }

    def readback(message):
        calls.append('readback')
        return {
            'schema': host.FINISHED,
            'attempt_ref': ref,
            'artifact_ref': digest,
            'readback': 6 if variant != 'bad-readback' else 5,
        }

    kwargs = dict(
        packet=packet,
        payload=payload,
        attempt_ref=ref,
        pin=pin,
        proof_observed_at=now,
        qualify=qualify,
        independent_sign=sign,
        install=install,
        readback=readback,
        current=lambda: variant != 'stale',
        record_proof=lambda digest: calls.append('record'),
    )
    if variant == 'valid':
        assert host.finish_publication(**kwargs) == digest
        assert calls == ['qualify', 'record', 'sign', 'install', 'readback']
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            host.finish_publication(**kwargs)
        if variant in ('bad-qualification', 'stale'):
            assert 'sign' not in calls
        if variant in ('bad-qualification', 'bad-signature', 'stale'):
            assert 'install' not in calls


@pytest.mark.parametrize('variant', ['valid', 'wrong-nonce', 'bad-result', 'extra', 'repeated'])
def test_installer_private_callback(variant):
    from scripts.devcontainer import managed_ssh_evidence_host_finish as host

    ref = 'a' * 64
    nonce = 'b' * 32
    digest = 'c' * 64
    v = {'schema': host.VALIDATE, 'nonce': nonce}
    done = {'schema': host.INSTALLED, 'attempt_ref': ref, 'artifact_ref': digest}
    if variant == 'wrong-nonce':
        v['nonce'] = 'BAD'
    elif variant == 'extra':
        v['token'] = 'not allowed'
    elif variant == 'bad-result':
        done['artifact_ref'] = 'bad'
    messages = [v, v, done] if variant == 'repeated' else [v, done]
    reader = io.BytesIO(b''.join(canonical_statement(m) + b'\n' for m in messages))
    writer = io.BytesIO()
    calls = []

    def finalize():
        calls.append('finalize')
        return {'name': 'credential-' + 'd' * 64 + '.json', 'artifact': host.encode(b'artifact')}

    if variant == 'valid':
        assert host.drive_installer(reader, writer, expected_ref=ref, finalize=finalize) == done
        assert calls == ['finalize']
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            host.drive_installer(reader, writer, expected_ref=ref, finalize=finalize)


def test_public_workspace_can_reuse_ready_idle_job_without_cold_start():
    """Public process imports before proof; authority packet is bound only after proof."""
    import sys
    from datetime import UTC, datetime

    from scripts.devcontainer.managed_ssh_evidence_host_finish import public_workspace_session
    from scripts.devcontainer.managed_ssh_evidence_warm_jobs import READY, warm_jobs

    code = """
import sys
from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write
write(sys.stdout.buffer, {'schema':'kaori.local.managed_ssh_job.ready.v1','job':'workspace'})
start=frame(sys.stdin.buffer)
assert start['schema']=='kaori.local.managed_ssh_workspace.public_session.v1'
write(sys.stdout.buffer, {'schema':'kaori.local.managed_ssh_workspace.public_ready.v1','attempt_ref':start['attempt_ref']})
req=frame(sys.stdin.buffer)
assert req['message']['operation']=='readback' and req['message']['attempt_ref']==start['attempt_ref']
write(sys.stdout.buffer, {'schema':'kaori.local.managed_ssh_workspace.public_finished.v1','attempt_ref':start['attempt_ref'],'readback':6})
"""
    ref = 'a' * 64
    with warm_jobs(
        {'workspace': ([sys.executable, '-c', code], {'schema': READY, 'job': 'workspace'}, lambda: None)}, timeout=15
    ) as pool:
        assert pool['workspace'].qualified and not pool['workspace'].used
        now = datetime.now(UTC)
        with public_workspace_session(
            None, packet=b'fixture', attempt_ref=ref, proof_observed_at=now, prepared_job=pool['workspace']
        ) as request:
            from scripts.devcontainer.managed_ssh_evidence_host_finish import encode

            result = request(
                dict(
                    schema='kaori.local.managed_ssh_workspace.public_finish.v1',
                    operation='readback',
                    packet=encode(b'fixture'),
                    attempt_ref=ref,
                    proof_observed_at=now.isoformat(),
                )
            )
            assert result['readback'] == 6
        assert pool['workspace'].complete


def test_public_deadline_preserves_original_proof_observation():
    import time
    from datetime import UTC, datetime, timedelta

    from scripts.devcontainer.managed_ssh_evidence_host_finish import public_deadline

    now = datetime.now(UTC)
    assert 0 < public_deadline(now - timedelta(seconds=59)) - time.monotonic() <= 1
    with pytest.raises(ValueError, match='Managed SSH'):
        public_deadline(now - timedelta(seconds=60))
    with pytest.raises(ValueError, match='Managed SSH'):
        public_deadline(now + timedelta(seconds=1))
