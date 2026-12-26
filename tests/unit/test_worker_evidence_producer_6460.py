"""Independent live producer proof contract, no authority receipt."""

from dataclasses import replace
from datetime import timedelta

import pytest

from scripts.devcontainer import worker_evidence_producer as svc
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    VerifiedRegistryWorker,
    WorkerRelease,
)
from tests.unit.test_worker_authority_principals_6460 import NOW, fixture


def test_role_producer_binds_actual_typed_evidence_not_supplied_digest():
    p, keys = fixture()
    release = WorkerRelease(
        'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64, 'b' * 40, 'sha256:' + 'c' * 64, 'linux/amd64'
    )
    registry = VerifiedRegistryWorker(release, 'd' * 64, NOW, NOW + timedelta(minutes=15))
    observer = ObservedDeploymentWorker(
        release, p.project, 'automation@fixture', 'e' * 64, release.source_revision, NOW, [], {}
    )
    a = svc.prove_qualification(p, keys['observer'], role='observer', value=observer, nonce='1' * 64, now=NOW)
    b = svc.prove_qualification(p, keys['provenance'], role='provenance', value=registry, nonce='2' * 64, now=NOW)
    assert svc.verify_qualification(
        p,
        svc.encode_result(a, observer),
        svc.encode_result(b, registry),
        observer_nonce='1' * 64,
        registry_nonce='2' * 64,
        now=NOW,
    )
    assert not svc.verify_qualification(
        p,
        svc.encode_result(a, observer),
        svc.encode_result(b, replace(registry, evidence_ref='f' * 64)),
        observer_nonce='1' * 64,
        registry_nonce='2' * 64,
        now=NOW,
    )
    assert not svc.verify_qualification(
        p,
        svc.encode_result(a, observer),
        svc.encode_result(b, registry),
        observer_nonce='3' * 64,
        registry_nonce='2' * 64,
        now=NOW,
    )
    with pytest.raises(ValueError):
        svc.prove_qualification(p, keys['reviewer'], role='observer', value=observer, nonce='1' * 64, now=NOW)
    with pytest.raises(ValueError):
        svc.prove_qualification(p, keys['observer'], role='observer', value='a' * 64, nonce='1' * 64, now=NOW)
    with pytest.raises(ValueError):
        svc.prove_qualification(
            p, keys['provenance'], role='provenance', value=replace(registry, expires_at=NOW), nonce='2' * 64, now=NOW
        )


def test_observer_replay_requires_every_exact_command_in_order(monkeypatch):
    from tests.unit import test_worker_authority_observation_6460 as existing

    p, _ = fixture()
    # Existing observation fixture is the independently projected Docker metadata.
    existing.install_observer(monkeypatch)
    source = existing.release()
    # Qualification uses the fixture project, not a claimed project from the packet.
    packet = svc.capture_observer(existing.PROJECT, source, clock=lambda: existing.NOW)
    assert svc.replay_observer(existing.PROJECT, source, packet, now=existing.NOW) is not None
    bad = {**packet, 'commands': packet['commands'][1:]}
    assert svc.replay_observer(existing.PROJECT, source, bad, now=existing.NOW) is None
    assert svc.replay_observer(existing.PROJECT, source, packet, now=existing.NOW + timedelta(seconds=31)) is None


def test_producer_jobs_separate_keys_and_never_mount_docker_or_database():
    from scripts.devcontainer.worker_evidence_launcher import ProducerJobScope, producer_job

    common = ProducerJobScope(
        project='kaori-dev-fresh-vscode-' + 'a' * 16,
        cluster='12345678-1234-4321-8765-123456789abc',
        source='a' * 40,
        image='sha256:' + 'b' * 64,
        checkout='/workspace/source',
        connection_id=2,
        nonce='c' * 64,
    )
    observer = producer_job(**common, role='observer', tools=None)
    provenance = producer_job(**common, role='provenance', tools='/public-tools')
    verify = producer_job(**common, role='verify', tools=None)
    assert observer[observer.index('--network') + 1] == 'none'
    assert provenance[provenance.index('--network') + 1] == 'bridge'
    assert verify[verify.index('--network') + 1] == 'none'
    assert any('observer/identity.pem' in a for a in observer)
    assert any('provenance/identity.pem' in a for a in provenance)
    assert not any('identity.pem' in a for a in verify)
    for args in (observer, provenance, verify):
        assert '--read-only' in args and not any(
            'docker.sock' in a or 'postgresql-runtime.json' in a or 'worker-custody-provision/identities' in a
            for a in args
        )
    with pytest.raises(ValueError):
        producer_job(**common, role='observer', tools='/public-tools')


def test_private_producer_supervisor_accepts_only_scoped_non_tty_public_input():
    from tests.unit.test_devcontainer_portable_adapter import HOST

    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-producer-qualify', '2')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' not in args
    assert args[-2:] == ['worker-producer-qualify', '2']
    for invalid in (None, '0', '2;echo BAD'):
        with pytest.raises(RuntimeError):
            HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-producer-qualify', invalid)
