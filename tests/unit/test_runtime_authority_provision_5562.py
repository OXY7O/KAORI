import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    worker_custody_contract,
)
from scripts.devcontainer import provision_native_startup as native
from tests.unit.test_worker_custody_provision_6460 import CLUSTER, PROJECT


@pytest.fixture(scope='module')
def workload_keys():
    return tuple(rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in range(2))


def test_runtime_pair_is_separate_from_existing_worker_keys(workload_keys):
    old = native.plan_worker_custody_enrollment(
        project=PROJECT, cluster_id=CLUSTER, review_key=workload_keys[0], measurement_key=workload_keys[1]
    )
    new = native.plan_runtime_authority_enrollment(
        project=PROJECT, cluster_id=CLUSTER, admission_key=workload_keys[0], transition_key=workload_keys[1]
    )
    assert new.transit_mount != old.transit_mount
    assert [p.purpose for p in new.purposes] == ['admission', 'transition']
    assert len({p.enrollment.mount for p in (*old.purposes, *new.purposes)}) == 4
    assert len({p.policy for p in (*old.purposes, *new.purposes)}) == 4
    for p in new.purposes:
        assert '*' not in p.acl and f'{new.transit_mount}/sign/{p.key}' in p.acl
        assert old.transit_mount not in p.acl
        assert all(other.key not in p.acl for other in new.purposes if other != p)
    assert new.fingerprint != old.fingerprint
    with pytest.raises((ValueError, RuntimeError)):
        native.plan_runtime_authority_enrollment(
            project=PROJECT, cluster_id=CLUSTER, admission_key=workload_keys[0], transition_key=workload_keys[0]
        )
    with pytest.raises(ValueError):
        worker_custody_contract(PROJECT, 'arbitrary')


def test_runtime_recovery_job_mounts_only_new_pair():
    from scripts.devcontainer.portable_worker_custody_setup import plan_command, recovery_command

    common = dict(
        project=PROJECT, cluster=CLUSTER, source='a' * 40, image='sha256:' + 'b' * 64, checkout='/workspace/source'
    )
    plan = plan_command(**common, runtime=True)
    recovery = recovery_command(**common, runtime=True)
    assert any('runtime-authority-provision/admission.pub' in x for x in plan)
    assert any('runtime-authority-provision/transition.pub' in x for x in plan)
    assert any('runtime-authority-provision/intake.json' in x for x in recovery)
    assert not any(
        ('/worker-custody-provision/' in x.split(',target=')[0]) or 'identities/' in x for x in recovery + plan
    )
    assert '--runtime-plan' in plan and '--runtime-provision' in recovery


def test_runtime_deployment_route_is_private_and_scoped():
    from tests.unit.test_devcontainer_portable_adapter import HOST

    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'runtime-authority-prepare')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' in args
    assert args[-1] == 'runtime-authority-prepare'


def test_runtime_metadata_and_writer_never_co_mount_private_custody():
    from scripts.devcontainer.portable_runtime_authority_install import runtime_job

    common = dict(
        project=PROJECT,
        cluster=CLUSTER,
        source='a' * 40,
        old_source='c' * 40,
        image='sha256:' + 'b' * 64,
        checkout='/workspace/source',
    )
    a = runtime_job(**common, action='admission')
    t = runtime_job(**common, action='transition')
    w = runtime_job(**common, action='install-roots')
    assert any('runtime-authority-provision/identities/admission.pem' in x for x in a)
    assert any('runtime-authority-provision/identities/transition.pem' in x for x in t)
    assert not any('transition.pem' in x for x in a)
    assert not any('admission.pem' in x for x in t)
    assert not any('.pem' in x for x in w)
    assert w[w.index('--network') + 1] == 'none' and w[w.index('--user') + 1] == '0:0'
    assert all(
        '--read-only' in job and not any('docker.sock' in v or 'postgresql-runtime.json' in v for v in job)
        for job in (a, t, w)
    )
    assert any('worker-custody-provision/intake.json' in x for x in w)
    assert not any('worker-custody-provision/intake.json' in x for x in a + t)


def test_runtime_handoff_rejects_wrong_pair_and_preserves_existing_pins(workload_keys):
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256

    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer.runtime_authority_install import qualify_runtime_handoff
    from scripts.worker_custody_recovery import canonical

    now = datetime.now(UTC)
    plan = native.plan_runtime_authority_enrollment(
        project=PROJECT, cluster_id=CLUSTER, admission_key=workload_keys[0], transition_key=workload_keys[1]
    )
    source = 'a' * 40
    image = 'sha256:' + 'b' * 64
    public = [
        k.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode('ascii')
        for k in workload_keys
    ]
    intake = canonical(
        {
            'schema': 'kaori.runtime_authority.local_provision.v1',
            'project': PROJECT,
            'cluster': CLUSTER,
            'source': source,
            'image': image,
            'issued_at': now.isoformat(),
            'expires_at': (now + timedelta(minutes=15)).isoformat(),
            'admission_public_key': public[0],
            'transition_public_key': public[1],
            'plan_fingerprint': plan.fingerprint,
        }
    )
    packet = {
        'schema': 'kaori.runtime_authority.local_provision.readback.v1',
        'project': PROJECT,
        'cluster': CLUSTER,
        'source': source,
        'image': image,
        'plan_fingerprint': plan.fingerprint,
        'intake_sha256': sha256(intake).hexdigest(),
        'pins': {'admission': '1' * 64, 'transition': '2' * 64},
    }
    common = dict(project=PROJECT, cluster=CLUSTER, source=source, image=image)
    pins = qualify_runtime_handoff(intake, canonical(packet), **common)
    assert pins.admission_identity != pins.transition_identity and pins.admission_root != pins.transition_root
    with pytest.raises(ValueError):
        qualify_runtime_handoff(
            intake, canonical({**packet, 'pins': {'admission': '1' * 64, 'transition': '1' * 64}}), **common
        )
    with pytest.raises(ValueError):
        qualify_runtime_handoff(
            intake, canonical({**packet, 'pins': {'review': '1' * 64, 'measurement': '2' * 64}}), **common
        )


def test_root_pair_append_only_preserves_existing_pins_and_receipts(tmp_path, monkeypatch):
    import os
    from dataclasses import replace

    from scripts.devcontainer import runtime_authority_install as svc
    from scripts.devcontainer.worker_attachment_install import CompletedCustody

    source = 'a' * 40
    image = 'sha256:' + 'b' * 64
    old = CompletedCustody(PROJECT, CLUSTER, source, image, '1' * 64, '2' * 64, '3' * 64, b'1' * 32, b'2' * 32)
    pins = svc.RuntimeAuthorityPins(
        PROJECT, CLUSTER, source, image, '3' * 64, '4' * 64, b'3' * 32, b'4' * 32, '5' * 64, '6' * 64
    )
    originals = {
        'root.pub': old.review_root.hex().encode() + b'\n',
        'runtime-root.pub': old.measurement_root.hex().encode() + b'\n',
        'existing-evidence.json': b'prior immutable evidence',
    }
    for name, content in originals.items():
        path = tmp_path / name
        path.write_bytes(content)
        path.chmod(0o444)
    monkeypatch.setattr(svc, '_open_writer', lambda project: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    with pytest.raises(ValueError):
        svc.install_runtime_roots(replace(pins, admission_root=old.review_root), old, context_current=lambda: True)
    assert set(p.name for p in tmp_path.iterdir()) == set(originals)
    with pytest.raises(ValueError):
        svc.install_runtime_roots(pins, old, context_current=lambda: False)
    svc.install_runtime_roots(pins, old, context_current=lambda: True)
    for name, content in originals.items():
        assert (tmp_path / name).read_bytes() == content
    assert (tmp_path / 'runtime-admission-root.pub').read_bytes() == pins.admission_root.hex().encode() + b'\n'
    assert (tmp_path / 'transition-root.pub').read_bytes() == pins.transition_root.hex().encode() + b'\n'
    with pytest.raises(ValueError):
        svc.install_runtime_roots(pins, old, context_current=lambda: True)


def test_consumer_readback_python_command_compiles_and_exact_match():
    from scripts.devcontainer.portable_runtime_authority_install import consumer_root_readback_command

    command = consumer_root_readback_command('a' * 64)
    assert command[:6] == ['docker', 'exec', '-i', '-u', '1000:1000', 'a' * 64]
    probe = command[-1]
    # Regression: the deployed subprocess argument contained a literal newline
    # inside a Python string. Compile the exact argv, not an escaped representation.
    compile(probe, 'consumer-readback', 'exec')
    assert 'bytes([10])' in probe


def test_recovery_readback_job_is_networkless_and_non_mutating():
    from scripts.devcontainer.portable_runtime_authority_install import runtime_job

    job = runtime_job(
        project=PROJECT,
        cluster=CLUSTER,
        source='a' * 40,
        old_source='c' * 40,
        image='sha256:' + 'b' * 64,
        checkout='/workspace/source',
        action='readback',
    )
    assert job[job.index('--user') + 1] == '1000:1000' and job[job.index('--network') + 1] == 'none'
    assert not any('.pem' in x or 'docker.sock' in x or 'postgresql-runtime.json' in x for x in job)
    assert any('automation-worker-authority,target=' in x and x.endswith(',readonly') for x in job)


def test_observe_runtime_authority_route_cannot_enter_private_recovery():
    from tests.unit.test_devcontainer_portable_adapter import HOST

    args = HOST['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'runtime-authority-observe')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' not in args and '--tty' not in args
    assert args[-1] == 'runtime-authority-observe'
