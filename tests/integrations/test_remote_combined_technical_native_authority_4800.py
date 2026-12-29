"""Existing native pin roles, distinct v4 receipt wire; no actual signer/provider."""

import json
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_remote_combined_technical_admission_4800 import _fixture
from test_remote_combined_technical_result_4800 import _binding
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    _record,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
from app.infrastructure_automation.remote_combined_technical_source import (
    TECHNICAL_CANDIDATE_SHA,
    CombinedTechnicalSourceReview,
    combined_technical_source_fingerprint,
    combined_technical_source_policy_blobs,
)
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer import worker_combined_technical_authority as service
from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment


def _pub(key):
    return key.public_key().public_bytes_raw()


@pytest.fixture
def prepared_with_reviewer():
    keys = [Ed25519PrivateKey.generate() for _ in range(7)]
    reviewer, observer, provenance, review, runtime, maker, checker = keys
    binding = _binding()
    p = PrincipalAppointment(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        str(uuid4()),
        binding.connection_id,
        'a' * 40,
        _pub(reviewer),
        _pub(observer),
        _pub(provenance),
        '1' * 64,
        '2' * 64,
        _pub(review),
        _pub(runtime),
    )
    pins = RuntimeAuthorityPins(
        p.project,
        p.cluster,
        p.source_revision,
        'sha256:' + 'b' * 64,
        '3' * 64,
        '4' * 64,
        _pub(maker),
        _pub(checker),
        '5' * 64,
        '6' * 64,
    )
    roots = (pins.admission_root, pins.transition_root, p.runtime_root)
    pinset = service.qualify_combined_native_pins(p, pins, roots)
    assert pinset is not None
    binding, evidence, *_ = _fixture(
        binding,
        observer=observer,
        observer_ref=pinset.observer_ref,
        maker=maker,
        checker=checker,
        maker_ref=pinset.maker_ref,
        checker_ref=pinset.checker_ref,
    )
    profile, policy = combined_technical_source_policy_blobs()
    source = CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
    )
    authority = CombinedControllerAuthority(
        source, evidence, pinset.result_root_key, pinset.result_root_ref, pinset.reviewer_key, pinset.reviewer_ref
    )
    consumed = verify_combined_attempt_admission(
        binding=binding, targets=_TARGETS, evidence=evidence, consumed_at=_NOW + timedelta(seconds=1)
    )
    attempt = CombinedStagedAttempt(
        binding.job_public_id, payload_fingerprint(_record(binding, consumed, authority)), consumed
    )
    reservation = CombinedLaunchReservation(str(uuid4()), '7' * 64)
    value = service.MountedCombinedAuthority(authority, binding, _TARGETS, attempt, reservation)
    return value, p, pins, roots, reviewer


@pytest.fixture
def prepared(prepared_with_reviewer):
    return prepared_with_reviewer[:4]


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'foreign-root',
        'role-collision',
        'source-drift',
        'wrong-reservation',
        'extra-key',
        'signed-intent-drift',
        'wrong-maker-signature',
        'expired',
    ],
)
def test_combined_native_authority_requires_distinct_installed_roots_and_signed_intent(prepared, fault):
    value, p, pins, roots = prepared
    raw, measurement, intent = service.combined_authority_files(value)
    reservation = value.reservation
    now = _NOW + timedelta(seconds=2)
    if fault == 'foreign-root':
        roots = (b'x' * 32, *roots[1:])
    elif fault == 'role-collision':
        pins = replace(pins, transition_root=p.reviewer_key)
        roots = (roots[0], p.reviewer_key, roots[2])
    elif fault == 'source-drift':
        pins = replace(pins, source='b' * 40)
    elif fault == 'wrong-reservation':
        reservation = replace(reservation, nonce='0' * 64)
    elif fault == 'extra-key':
        row = json.loads(raw)
        row['observer_key'] = p.observer_key.hex()
        raw = canonical_statement(row)
    elif fault == 'signed-intent-drift':
        row = json.loads(intent)
        row['use_limit'] = 2
        intent = canonical_statement(row)
    elif fault == 'wrong-maker-signature':
        row = json.loads(raw)
        row['maker_signature'] = 'a' * 128
        raw = canonical_statement(row)
    elif fault == 'expired':
        now = value.attempt.consumed.expires_at
    actual = service.decode_mounted_combined_authority(
        raw, measurement, intent, p=p, runtime_pins=pins, roots=roots, reservation=reservation, now=now
    )
    assert (actual == value) if fault is None else actual is None


def test_mounted_public_authority_requires_exact_stable_readback(prepared, monkeypatch):
    value, p, pins, roots = prepared
    files = dict(zip(service._INPUTS, service.combined_authority_files(value), strict=True))
    files.update({name: key.hex().encode() for name, key in zip(service._ROOTS, roots, strict=True)})
    monkeypatch.setattr(service, 'read_authority_file', lambda directory, name: files[name])
    assert (
        service.read_mounted_combined_authority(p, pins, reservation=value.reservation, now=_NOW + timedelta(seconds=2))
        == value
    )
    count = 0

    def drift(directory, name):
        nonlocal count
        count += 1
        return b'changed' if count > 6 and name == 'authority.json' else files[name]

    monkeypatch.setattr(service, 'read_authority_file', drift)
    assert (
        service.read_mounted_combined_authority(p, pins, reservation=value.reservation, now=_NOW + timedelta(seconds=2))
        is None
    )


def test_v4_namespace_watchdog_uses_original_mounted_deadline_and_fixed_source(prepared, monkeypatch):
    from io import BytesIO

    from app.infrastructure_automation import remote_execution_watchdog as watchdog
    from scripts.devcontainer import worker_combined_technical_runtime as runtime

    value, _p, _pins, _roots = prepared
    now = [_NOW + timedelta(seconds=2)]
    calls = []

    class TestExit(Exception):
        pass

    monkeypatch.setattr(watchdog, '_require_namespace_init', lambda: calls.append('pid1-qualified'))

    def invoke(run, *, active):
        calls.append('watchdog')
        assert active()
        now[0] = value.attempt.consumed.expires_at
        assert not active()
        raise TestExit()

    monkeypatch.setattr(watchdog, '_run_namespace_child', invoke)
    args = dict(
        reader=BytesIO(),
        writer=BytesIO(),
        project='kaori-dev-fresh-vscode-' + 'a' * 16,
        broker_public_sha256='9' * 64,
        read_current_mount=lambda: value,
        clock=lambda: now[0],
    )
    with pytest.raises(TestExit):
        runtime.run_combined_namespace(value, **args)
    assert calls == ['pid1-qualified', 'watchdog']
    with pytest.raises(ValueError):
        runtime.run_combined_namespace(value, **args)
    now[0] = _NOW + timedelta(seconds=2)
    with pytest.raises(ValueError):
        runtime.run_combined_namespace(value, **{**args, 'read_current_mount': lambda: None})
    assert calls.count('watchdog') == 1
