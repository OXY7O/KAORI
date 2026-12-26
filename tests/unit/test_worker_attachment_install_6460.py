import hashlib
import json
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer import worker_attachment_install as install
from scripts.devcontainer.provision_native_startup import plan_worker_custody_enrollment

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
CLUSTER = '11111111-1111-4111-8111-111111111111'
SOURCE = 'b' * 40
IMAGE = 'sha256:' + 'c' * 64


@pytest.fixture(scope='module')
def completed():
    keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key() for _ in range(2)]
    plan = plan_worker_custody_enrollment(
        project=PROJECT, cluster_id=CLUSTER, review_key=keys[0], measurement_key=keys[1]
    )
    moment = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)
    intake = install.canonical(
        {
            'schema': 'kaori.worker_custody.local_provision.v1',
            'project': PROJECT,
            'cluster': CLUSTER,
            'source': SOURCE,
            'image': IMAGE,
            'issued_at': moment.isoformat(),
            'expires_at': (moment + timedelta(minutes=15)).isoformat(),
            'review_public_key': keys[0]
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode(),
            'measurement_public_key': keys[1]
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode(),
            'plan_fingerprint': plan.fingerprint,
        }
    )
    handoff = install.canonical(
        {
            'schema': 'kaori.worker_custody.local_provision.readback.v1',
            'project': PROJECT,
            'cluster': CLUSTER,
            'source': SOURCE,
            'image': IMAGE,
            'plan_fingerprint': plan.fingerprint,
            'intake_sha256': hashlib.sha256(intake).hexdigest(),
            'pins': {'review': '11' * 32, 'measurement': '22' * 32},
        }
    )
    return intake, handoff


def test_completed_historical_handoff_qualifies_public_pins_not_execution(completed):
    i, h = completed
    p = install.qualify_completed_handoff(i, h, project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)
    assert p.review_root == bytes.fromhex('11' * 32) and p.measurement_root == bytes.fromhex('22' * 32)
    assert p.plan_fingerprint == json.loads(i)['plan_fingerprint']
    assert p.execution_authorized is False


@pytest.mark.parametrize(
    'field,value',
    [
        ('project', 'foreign'),
        ('source', 'a' * 40),
        ('image', 'sha256:' + 'a' * 64),
        ('cluster', 'bad'),
        ('intake_sha256', '0' * 64),
        ('plan_fingerprint', '0' * 64),
        ('pins', {'review': '11' * 32, 'measurement': '11' * 32}),
        ('extra', 'x'),
    ],
)
def test_completed_handoff_refuses_scope_or_pin_drift(completed, field, value):
    i, h = completed
    bad = install.canonical(dict(json.loads(h), **{field: value}))
    with pytest.raises(ValueError):
        install.qualify_completed_handoff(i, bad, project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)


def test_writer_never_overwrites_a_partial_mount(completed, monkeypatch, tmp_path):
    import os

    p = install.qualify_completed_handoff(*completed, project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)
    monkeypatch.setattr(install, '_open_writer', lambda _: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    (tmp_path / 'root.pub').write_text('bad')
    with pytest.raises(ValueError):
        install.install_public_roots(p, context_current=lambda: True)
    assert (tmp_path / 'root.pub').read_text() == 'bad'
    assert not (tmp_path / 'runtime-root.pub').exists()


def test_writer_refuses_context_change_before_publication(completed, monkeypatch, tmp_path):
    import os

    p = install.qualify_completed_handoff(*completed, project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE)
    monkeypatch.setattr(install, '_open_writer', lambda _: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    with pytest.raises(ValueError):
        install.install_public_roots(p, context_current=lambda: False)
    assert not list(tmp_path.iterdir())


def test_operator_attachment_commands_are_purpose_isolated():
    from scripts.devcontainer import portable_worker_attachment_setup as setup

    common = dict(project=PROJECT, cluster=CLUSTER, source=SOURCE, image=IMAGE, checkout='/home/example/KAORI')
    for purpose in ('review', 'measurement'):
        args = setup.native_command(**common, action=purpose)
        mounts = [args[i + 1] for i, x in enumerate(args) if x == '--mount']
        assert sum('/identities/' in m for m in mounts) == 1
        assert any('/identities/' + purpose + '.pem' in m and m.endswith('readonly') for m in mounts)
        assert '--network' in args and args[args.index('--network') + 1] == PROJECT + '_default'
    for action in ('install-roots', 'readback'):
        args = setup.native_command(**common, action=action)
        mounts = [args[i + 1] for i, x in enumerate(args) if x == '--mount']
        assert not any('/identities/' in m or 'docker.sock' in m for m in mounts)
        assert args[args.index('--network') + 1] == 'none'
        assert any(
            PROJECT + '-automation-worker-authority' in m and ('readonly' in m) == (action == 'readback')
            for m in mounts
        )
    assert (
        setup.source_clone_command(project=PROJECT, worker='ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'd' * 64)[
            -1
        ].find('db4986b20a0049c1b735669fa672c91e264b5376')
        >= 0
    )
    with pytest.raises(ValueError):
        setup.source_clone_command(project='foreign', worker='ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'd' * 64)
