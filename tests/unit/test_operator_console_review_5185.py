"""Development console operator attestation is only an evidence request."""

import base64
import json
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.operator_console_review import build_attestation, qualify_attestation
from app.infrastructure_automation.ssh_trust_authority import ConsoleTarget


def fixture():
    now = datetime.now(UTC)
    digest = sha256(b'known-host-fixture').hexdigest()
    target = ConsoleTarget(
        2, 3, '00000000-0000-4000-8000-000000000001', 'a' * 64, 'b' * 64, '192.0.2.3', 22, 'sha256:' + digest, 3, 10, 11
    )
    raw = canonical_statement(
        dict(
            connection_id=2,
            targets=[
                dict(
                    host='fixture', binding_recorded_at=(now - timedelta(minutes=5)).isoformat(), target=asdict(target)
                )
            ],
        )
    )
    observed = {'3': 'SHA256:' + base64.b64encode(bytes.fromhex(digest)).decode().rstrip('=')}
    return now, target, raw, observed


def test_independent_operator_request_exact_current_non_authorizing():
    now, target, raw, observed = fixture()
    body = build_attestation(raw, observed, actor_id=11, expected_ref=sha256(raw).hexdigest(), now=now, nonce='c' * 64)
    assert body['trust_authorized'] is body['execution_authorized'] is False
    assert qualify_attestation(raw, body, actor_id=11, now=now) == body
    assert qualify_attestation(raw, body, actor_id=11, now=now + timedelta(minutes=10)) is None
    assert qualify_attestation(raw, body, actor_id=10, now=now) is None
    packet = json.loads(raw)
    packet['targets'][0]['target'] = asdict(replace(target, revision_number=4))
    assert qualify_attestation(canonical_statement(packet), body, actor_id=11, now=now) is None


@pytest.mark.parametrize('fault', ['missing', 'foreign', 'wrong', 'stale-ref', 'maker', 'extra'])
def test_operator_request_refuses_wrong_scope_or_observation(fault):
    now, target, raw, observed = fixture()
    ref = sha256(raw).hexdigest()
    actor = 11
    if fault == 'missing':
        observed = {}
    if fault == 'foreign':
        observed = {'4': observed['3']}
    if fault == 'wrong':
        observed = {'3': 'SHA256:' + 'A' * 43}
    if fault == 'stale-ref':
        ref = '0' * 64
    if fault == 'maker':
        actor = 10
    if fault == 'extra':
        observed['4'] = observed['3']
    with pytest.raises(ValueError):
        build_attestation(raw, observed, actor_id=actor, expected_ref=ref, now=now, nonce='c' * 64)


def test_host_publisher_only_exact_packet_and_once_claim(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/devcontainer'))
    import portable_operator_console_publish as publisher

    now, target, raw, observed = fixture()
    body = build_attestation(raw, observed, actor_id=11, expected_ref=sha256(raw).hexdigest(), now=now, nonce='c' * 64)
    ref = sha256(canonical_statement(body)).hexdigest()
    packet = canonical_statement(
        dict(targets=json.loads(raw), attestation=body, request_ref=ref, console_pin='1' * 64, issuer_pin='2' * 64)
    )
    assert publisher.qualify_packet(packet, raw, connection=2, checker=11, ref=ref, now=now)[0] == body
    with pytest.raises(RuntimeError):
        publisher.qualify_packet(packet, raw, connection=2, checker=10, ref=ref, now=now)
    with pytest.raises(RuntimeError):
        publisher.qualify_packet(packet, raw, connection=2, checker=11, ref=ref, now=now + timedelta(minutes=11))
    tmp_path.chmod(0o700)
    publisher.claim_once(tmp_path, body, ref)
    with pytest.raises(FileExistsError):
        publisher.claim_once(tmp_path, body, 'd' * 64)


def test_renewal_claim_is_one_per_predecessor_not_per_nonce(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/devcontainer'))
    import portable_operator_console_publish as publisher

    now, _, raw, observed = fixture()
    previous_refs = {'3': 'sha256:' + 'd' * 64}
    body = build_attestation(
        raw,
        observed,
        actor_id=11,
        expected_ref=sha256(raw).hexdigest(),
        now=now,
        nonce='c' * 64,
        previous_refs=previous_refs,
    )
    ref = sha256(canonical_statement(body)).hexdigest()
    packet = canonical_statement(
        dict(targets=json.loads(raw), attestation=body, request_ref=ref, console_pin='1' * 64, issuer_pin='2' * 64)
    )
    assert publisher.qualify_packet(packet, raw, connection=2, checker=11, ref=ref, now=now)[0] == body
    tmp_path.chmod(0o700)
    initial = build_attestation(
        raw, observed, actor_id=11, expected_ref=sha256(raw).hexdigest(), now=now, nonce='a' * 64
    )
    publisher.claim_once(tmp_path, initial, sha256(canonical_statement(initial)).hexdigest())
    publisher.claim_once(tmp_path, body, ref)
    second = dict(body, nonce='e' * 64)
    with pytest.raises(FileExistsError):
        publisher.claim_once(tmp_path, second, sha256(canonical_statement(second)).hexdigest())


def test_renewal_publisher_builds_exact_generation_names():
    import sys
    from pathlib import Path

    from app.infrastructure_automation.ssh_trust_authority import console_renewal_name

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/devcontainer'))
    import portable_operator_console_publish as publisher

    now, target, raw, observed = fixture()
    prior = {'3': 'sha256:' + 'd' * 64}
    body = build_attestation(
        raw, observed, actor_id=11, expected_ref=sha256(raw).hexdigest(), now=now, nonce='c' * 64, previous_refs=prior
    )
    ref = sha256(canonical_statement(body)).hexdigest()
    payload = {'target': asdict(target), 'schema': 'kaori.automation.ssh_console_evidence.v1'}
    result = publisher.renewal_payloads([payload], body, ref)
    assert result == [
        dict(
            payload,
            schema='kaori.automation.ssh_console_evidence.v2',
            previous_ref=prior['3'],
            request_ref=ref,
            batch_ref=body['batch_ref'],
            members=[console_renewal_name(target, prior['3'])],
        )
    ]
    assert payload['schema'].endswith('.v1')
    for invalid in ({}, {'4': prior['3']}, {'3': 'not-a-digest'}):
        with pytest.raises(ValueError):
            build_attestation(
                raw,
                observed,
                actor_id=11,
                expected_ref=sha256(raw).hexdigest(),
                now=now,
                nonce='c' * 64,
                previous_refs=invalid,
            )
