"""Exact-version SSH material broker, synthetic provider and worker identities only."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from time import sleep
from uuid import uuid4

import pytest

from app.secrets_pki.issuer_authority import deployment_identity_ref
from tests.integrations.test_native_credential_reader_5204 import _selection as fixture_selection


def _selection():
    selected, _ = fixture_selection('openbao')
    deployment = selected.deployment
    transit = replace(deployment.transit, endpoint='https://secret-store:8200', cluster_id=str(uuid4()))
    scope = replace(deployment.scope, mount='kaori-automation')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    deployment = replace(deployment, scope=scope, transit=transit)
    path = 'ssh-enrollment/' + str(uuid4())
    selector = replace(
        selected.selector,
        deployment_ref=scope.deployment_ref,
        credential=replace(
            selected.selector.credential, mount=scope.mount, path_sha256=sha256(path.encode()).hexdigest()
        ),
    )
    return replace(selected, selector=selector, deployment=deployment, path=path)


def test_exact_native_policy_is_version_parameter_bounded():
    from app.bootstrap.ssh_material_broker import material_broker_plan

    selection = _selection()
    plan = material_broker_plan(selection, project='kaori-dev-fresh-vscode-' + 'a' * 16)
    assert plan.child_policy.startswith('kaori-ssh-read-')
    assert 'required_parameters = ["version"]' in plan.child_acl
    assert 'allowed_parameters = {"version" = ["' + str(selection.selector.credential.version) + '"]}' in plan.child_acl
    assert 'auth/token/create/' + plan.child_policy in plan.parent_acl
    assert '/data/' not in plan.parent_acl
    assert 'auth/token/create"' not in plan.parent_acl
    assert 'orphan' in plan.child_role and plan.child_role['orphan'] is False
    assert plan.child_role['token_explicit_max_ttl'] == 60


def test_native_broker_authentication_is_separate_and_service_scoped():
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.bootstrap.ssh_material_broker import material_broker_enrollment, material_broker_plan

    selection = _selection()
    plan = material_broker_plan(selection, project='kaori-dev-fresh-vscode-' + 'a' * 16)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    enrolled = material_broker_enrollment(
        plan, cluster_id=selection.deployment.transit.cluster_id, public_key=key.public_key()
    )
    assert enrolled.role_config['token_policies'] == [plan.parent_policy]
    assert enrolled.role_config['token_type'] == 'service'
    assert enrolled.role_config['token_no_default_policy'] is True
    assert enrolled.role_config['token_explicit_max_ttl'] == 120
    assert enrolled.role_config['token_ttl'] == 120


@pytest.fixture
def material_plan(monkeypatch):
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.bootstrap import remote_ssh_material_operator as operator
    from app.bootstrap.result_key_operator import context_wire
    from tests.integrations.test_result_worker_delivery_5557 import context

    p, keys, ctx, now = getattr(context, '__wrapped__')()
    ctx = replace(ctx, started_at=now, start_fingerprint='b' * 64)
    selected = _selection()
    p = replace(p, cluster=selected.deployment.transit.cluster_id)
    from scripts.devcontainer.worker_authority_principals import appointment_fingerprint

    ctx = replace(ctx, appointment=appointment_fingerprint(p))
    hosts = []
    for i, target in enumerate(ctx.targets, 1):
        public = (
            Ed25519PrivateKey.generate()
            .public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode()
        )
        digest = 'sha256:' + sha256(base64.b64decode(public.split(' ')[1])).hexdigest()
        hosts.append(
            operator.MaterialHost(
                target.alias,
                target.asset_id,
                f'192.168.1.{i}',
                22,
                public,
                digest,
                f'policy-{i}',
                2,
                'c' * 64,
                'sha256:' + 'd' * 64,
                ctx.expires_at,
            )
        )
    plan = operator.MaterialReadPlan(sha256(context_wire(ctx)).hexdigest(), selected, tuple(hosts), ctx.expires_at)
    receipt = operator.MaterialUseReceipt(
        'e' * 64, sha256(operator._encoded(plan)).hexdigest(), ctx.binding.job_public_id, ctx.expires_at
    )
    monkeypatch.setattr(operator, 'resolve_deployment_authority', lambda *_, **__: selected.deployment)
    return p, keys, ctx, plan, receipt, now


@pytest.mark.parametrize(
    'drift', ['none', 'wrong_host', 'wrong_key', 'wrong_trust_format', 'duplicate_endpoint', 'expired', 'wrong_context']
)
def test_material_plan_is_exact_and_private(material_plan, drift):
    from app.bootstrap import remote_ssh_material_operator as operator

    p, keys, ctx, plan, receipt, now = material_plan
    if drift == 'wrong_host':
        plan = replace(plan, hosts=(replace(plan.hosts[0], asset_id=str(uuid4())), *plan.hosts[1:]))
    elif drift == 'wrong_key':
        plan = replace(plan, hosts=(replace(plan.hosts[0], host_key_digest='sha256:' + 'f' * 64), *plan.hosts[1:]))
    elif drift == 'wrong_trust_format':
        plan = replace(plan, hosts=(replace(plan.hosts[0], trust_evidence_ref='d' * 64), *plan.hosts[1:]))
    elif drift == 'duplicate_endpoint':
        plan = replace(plan, hosts=(replace(plan.hosts[0], address=plan.hosts[1].address), *plan.hosts[1:]))
    elif drift == 'expired':
        now = plan.expires_at
    elif drift == 'wrong_context':
        plan = replace(plan, context_sha256='0' * 64)
    decoded = operator.decode_material_plan(operator._encoded(plan), ctx, now=now)
    assert (decoded is not None) == (drift == 'none')
    if decoded:
        assert decoded == plan
        assert 'ssh-enrollment/' not in str(operator._use_scope(plan, ctx))
        assert '192.168.1.' not in str(operator._use_scope(plan, ctx))


@pytest.mark.parametrize(
    'failure',
    [
        'none',
        'delayed',
        'real_clock',
        'wrong_proof',
        'wrong_namespace',
        'stale',
        'expired_during_response',
        'future_proof',
        'clock_rollback',
    ],
)
def test_worker_material_is_only_after_current_signed_use_marker(material_plan, monkeypatch, failure):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.secret_provider_contracts import SSHCredentialMaterial
    from scripts.devcontainer import worker_ssh_material as worker

    p, keys, ctx, plan, receipt, now = material_plan
    auth = worker.authorize_material_read(
        p, keys['reviewer'], ctx, plan, receipt, nonce=ctx.scope['launch_nonce'], now=now
    )
    assert auth is not None
    if failure == 'wrong_proof':
        auth = replace(auth, signature=keys['observer'].sign(auth.statement))
    monkeypatch.setattr(__import__('os'), 'geteuid', lambda: 1000)
    monkeypatch.setattr(__import__('os'), 'getppid', lambda: 2 if failure == 'wrong_namespace' else 1)
    monkeypatch.setattr(__import__('os'), 'getpid', lambda: 20)
    calls = []
    marker = SSHCredentialMaterial('fixture', Ed25519PrivateKey.generate())

    def acquire(*_, **__):
        calls.append('token')
        return object(), 'fixture-token'

    def read(*_, **kw):
        calls.append('read')
        # The native read asks for currentness eight times, in addition to
        # the initial and final worker checks. Exercise every nonce exchange.
        for _ in range(8):
            assert kw['authority_current']()
        return marker

    monkeypatch.setattr(worker, 'acquire_material_broker_issuer', acquire)
    monkeypatch.setattr(worker, 'read_material_with_issuer', read)
    count = 0
    observed = now

    def current(nonce):
        nonlocal count, observed
        count += 1
        if failure == 'real_clock':
            sleep(0.05)
            observed = datetime.now(UTC)
        if failure in ('delayed', 'expired_during_response'):
            observed += timedelta(milliseconds=350)
        issued = observed + timedelta(seconds=1) if failure == 'future_proof' else observed
        if failure == 'stale' and count > 1:
            return None
        challenge = worker.authorize_material_read(p, keys['reviewer'], ctx, plan, receipt, nonce=nonce, now=issued)
        if failure == 'expired_during_response':
            observed = plan.expires_at
        if failure == 'clock_rollback':
            observed -= timedelta(milliseconds=350)
        if failure == 'wrong_proof':
            assert challenge is not None
            challenge = replace(challenge, signature=keys['observer'].sign(challenge.statement))
        return challenge

    out = worker.collect_worker_material(
        p,
        ctx,
        plan,
        receipt,
        expected_broker_public_sha256='f' * 64,
        current_authorization=current,
        clock=(lambda: datetime.now(UTC)) if failure == 'real_clock' else (lambda: observed),
    )
    if failure in ('none', 'delayed', 'real_clock'):
        assert out is not None and len(out) == 3
        assert all(h.credential is marker for h in out) and calls == ['token', 'read']
        assert count == 10
    else:
        assert out is None
        if failure in ('wrong_proof', 'wrong_namespace', 'expired_during_response', 'future_proof', 'clock_rollback'):
            assert calls == []


def test_install_intent_binds_exact_key_cluster_project_and_version():
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.bootstrap.ssh_material_broker import material_broker_install_fingerprint
    from app.secrets_pki.issuer_authority import deployment_identity_ref

    selected = _selection()
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    other = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    expected = material_broker_install_fingerprint(selected, project=project, public_key=key)
    assert len(expected) == 64
    assert expected == material_broker_install_fingerprint(selected, project=project, public_key=key)
    assert expected != material_broker_install_fingerprint(selected, project=project, public_key=other)
    assert expected != material_broker_install_fingerprint(
        selected, project='kaori-dev-fresh-vscode-' + 'b' * 16, public_key=key
    )
    next_version = replace(
        selected, selector=replace(selected.selector, credential=replace(selected.selector.credential, version=99))
    )
    assert expected != material_broker_install_fingerprint(next_version, project=project, public_key=key)
    transit = replace(selected.deployment.transit, cluster_id=str(uuid4()))
    scope = replace(
        selected.deployment.scope, deployment_ref=deployment_identity_ref(selected.deployment.scope, transit)
    )
    moved = replace(
        selected,
        deployment=replace(selected.deployment, scope=scope, transit=transit),
        selector=replace(selected.selector, deployment_ref=scope.deployment_ref),
    )
    assert expected != material_broker_install_fingerprint(moved, project=project, public_key=key)
    from app.common.secret_provider_contracts import SecretProviderError

    with pytest.raises(SecretProviderError):
        material_broker_install_fingerprint(
            selected,
            project=project,
            public_key=rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key(),
        )


@pytest.mark.parametrize('mode', ['delayed', 'expired_before_create', 'overlong_provider_token'])
def test_broker_child_ttl_is_bounded_after_current_proof(monkeypatch, mode):
    """Reproduce the actual 2.5s owner/reviewer wait at the issuance boundary."""
    from app.bootstrap import ssh_material_broker as broker
    from app.common.secret_provider_contracts import SecretProviderError
    from app.secrets_pki import native_credential_reader as reader
    from tests.integrations.test_native_credential_reader_5204 import _metadata, _response

    selection = _selection()
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    plan = broker.material_broker_plan(selection, project=project)
    metadata, data, policy = reader._paths(selection)
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=45)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is not None else now.replace(tzinfo=None)

    now = Clock.fromtimestamp(now.timestamp(), UTC)
    deadline = now + timedelta(seconds=45)
    monkeypatch.setattr(broker, 'datetime', Clock)
    monkeypatch.setattr(reader, 'datetime', Clock)
    parent, child = 'fixture-parent', 'fixture-child'
    requested = []
    retired = False
    material_reads = 0
    checks = 0
    child_expiry = None

    class Transport:
        endpoint = 'https://secret-store:8200'
        namespace = ''

        def _request(self, path, *, method='GET', token=None, payload=None, kv2_version=None):
            nonlocal retired, material_reads, child_expiry
            if path == '/v1/sys/health':
                return 200, {
                    'initialized': True,
                    'sealed': False,
                    'standby': False,
                    'version': '2.7.3',
                    'cluster_id': selection.deployment.transit.cluster_id,
                }
            if path == '/v1/auth/token/lookup-self':
                if retired:
                    return 403, {}
                if token == parent:
                    return 200, {
                        'data': {
                            'policies': [plan.parent_policy],
                            'type': 'service',
                            'renewable': True,
                            'explicit_max_ttl': 120,
                            'ttl': 100,
                        }
                    }
                assert token == child and child_expiry is not None
                return 200, {
                    'data': {
                        'policies': [policy],
                        'type': 'service',
                        'orphan': False,
                        'renewable': False,
                        'ttl': int((child_expiry - now).total_seconds()),
                    }
                }
            if path == '/v1/sys/policies/acl/' + plan.parent_policy:
                return 200, {'data': {'policy': plan.parent_acl}}
            if path == '/v1/sys/policies/acl/' + plan.child_policy:
                return 200, {'data': {'policy': plan.child_acl}}
            if path == '/v1/auth/token/roles/' + plan.child_policy:
                return 200, {'data': {'name': plan.child_policy, **plan.child_role}}
            if path == '/v1/auth/token/create/' + plan.child_policy:
                assert method == 'POST' and token == parent and payload['renewable'] is False
                ttl = int(payload['ttl'].removesuffix('s'))
                requested.append(ttl)
                child_expiry = now + timedelta(seconds=ttl + (3 if mode == 'overlong_provider_token' else 0))
                return 200, {
                    'auth': {
                        'token_policies': [policy],
                        'renewable': False,
                        'lease_duration': ttl,
                        'client_token': child,
                    }
                }
            if path == '/v1/sys/capabilities-self':
                assert token == child
                return 200, {metadata: ['read'], data: ['read']}
            if path == '/v1/' + metadata:
                return 200, _metadata()
            if path == '/v1/' + data:
                assert kv2_version == selection.selector.credential.version
                material_reads += 1
                return 200, _response()
            if path == '/v1/auth/token/revoke-self':
                assert token == parent and method == 'POST'
                retired = True
                return 204, {}
            raise AssertionError('Unexpected fixture operation')

    transport = Transport()
    monkeypatch.setattr(reader, '_transport', lambda *_a, **_kw: transport)
    monkeypatch.setattr(reader, 'resolve_deployment_authority', lambda *_a, **_kw: selection.deployment)

    def current():
        nonlocal now, checks
        checks += 1
        now += timedelta(seconds=2.5)
        if mode == 'expired_before_create' and checks == 2:
            now = deadline
        return True

    if mode == 'delayed':
        result = broker.read_material_with_issuer(
            selection,
            project=project,
            transport=transport,
            issuer_token=parent,
            deadline=deadline,
            authority_current=current,
        )
        assert result.username == 'fixture'
        assert requested == [39]
        assert material_reads == 1 and checks == 8
    else:
        with pytest.raises(SecretProviderError):
            broker.read_material_with_issuer(
                selection,
                project=project,
                transport=transport,
                issuer_token=parent,
                deadline=deadline,
                authority_current=current,
            )
        assert material_reads == 0
        if mode == 'expired_before_create':
            assert requested == []
    assert retired
