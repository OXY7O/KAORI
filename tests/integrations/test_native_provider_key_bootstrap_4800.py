"""One exact independent source-key bootstrap; no signer or metadata grant."""

import base64
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_linux_provider_rows_4800 import binding_for
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _NOW, _TARGETS

from scripts.devcontainer import combined_linux_native_sources as sources
from scripts.devcontainer import native_provider_key_bootstrap as setup
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority


@pytest.fixture
def plan_fixture(prepared):
    scope = prepared['installation'].scope
    assets = tuple(t.asset_id for t in _TARGETS)
    network = NetworkPolicyAuthority(b'n' * 32, 'a' * 64, 'b' * 64)
    state = dict(scope=scope, assets=assets, now=_NOW, network=network, changed=False)

    def binding(purpose, asset):
        row = binding_for(purpose, asset)
        if state['changed'] and purpose == 'dns_resolution':
            return replace(row, resolver_fingerprint='f' * 64)
        return row

    ports = dict(
        scope=scope,
        assets=assets,
        read_scope=lambda: state['scope'],
        read_assets=lambda: state['assets'],
        read_owner_key=lambda: prepared['installation'].deployment_root,
        read_binding=binding,
        read_network_authority=lambda: state['network'],
        clock=lambda: state['now'],
        issued_at=_NOW,
        expires_at=_NOW + timedelta(minutes=10),
    )
    return setup.prepare_provider_key_batch(**ports), ports, state


class FixtureTransport:
    endpoint = 'https://secret-store:8200'
    namespace = ''

    def __init__(self, plan):
        self.plan = plan
        self.mounts = {}
        self.keys = {}
        self.writes = []
        self.on_write = lambda: None
        self.bad_key = False

    def _request(self, path, token=None, method='GET', payload=None):
        assert token == 'fixture-root'
        if method == 'POST':
            self.writes.append((path, payload))
            if path.startswith('/v1/sys/mounts/'):
                self.mounts[path.rsplit('/', 1)[1] + '/'] = {'type': 'transit'}
            elif '/keys/' in path:
                key = path.rsplit('/', 1)[1]
                raw = sha256(key.encode()).digest()
                self.keys[key] = dict(
                    name=key,
                    type='ed25519',
                    supports_signing=True,
                    derived=False,
                    exportable=self.bad_key,
                    allow_plaintext_backup=False,
                    deletion_allowed=False,
                    imported_key=False,
                    auto_rotate_period=0,
                    latest_version=1,
                    min_decryption_version=1,
                    min_encryption_version=0,
                    keys={'1': {'public_key': base64.b64encode(raw).decode('ascii')}},
                )
            else:
                pytest.fail('unexpected native mutation: ' + path)
            self.on_write()
            return 204, {}
        if path == '/v1/auth/token/lookup-self':
            return 200, {'data': {'policies': ['root']}}
        if path == '/v1/sys/mounts':
            return 200, {'data': self.mounts}
        if '/keys/' in path:
            data = self.keys.get(path.rsplit('/', 1)[1])
            return (200, {'data': data}) if data else (404, {})
        pytest.fail('unexpected native read: ' + path)


def provision(fixture, monkeypatch, *, alter=None):
    plan, ports, state = fixture
    transport = FixtureTransport(plan)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', plan.scope.project)
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    monkeypatch.setattr(setup, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(setup, 'require_native_audit', lambda *a, **kw: None)
    approval = {'value': plan.fingerprint}
    if alter:
        alter(transport, approval, state)

    def run():
        return setup.provision_provider_key_batch(
            transport=transport,
            root='fixture-root',
            plan=plan,
            read_current_plan=lambda: setup.prepare_provider_key_batch(**ports),
            read_approval=lambda: approval['value'],
            clock=ports['clock'],
        )

    return transport, run


def test_provider_key_bootstrap_exact_four_and_no_sign_or_overwrite(plan_fixture, monkeypatch):
    t, run = provision(plan_fixture, monkeypatch)
    rows = run()
    assert set(rows) == set(sources.PURPOSES)
    assert len({r['public_key'] for r in rows.values()}) == 4
    assert len(t.writes) == 5
    assert all('/sign/' not in path and '/auth/' not in path for path, _ in t.writes)
    with pytest.raises(ValueError):
        run()
    assert len(t.writes) == 5


@pytest.mark.parametrize('fault', ['approval', 'source', 'expired', 'mount', 'post-claim', 'unsafe-key'])
def test_provider_key_bootstrap_refuses_incomplete_or_changed_authority(plan_fixture, monkeypatch, fault):
    def alter(t, approval, state):
        if fault == 'approval':
            approval['value'] = None
        elif fault == 'source':
            state['changed'] = True
        elif fault == 'expired':
            state['now'] += timedelta(minutes=10)
        elif fault == 'mount':
            t.mounts[t.plan.mount + '/'] = {'type': 'transit'}
        elif fault == 'post-claim':
            t.on_write = lambda: approval.update(value=None)
        else:
            t.bad_key = True

    t, run = provision(plan_fixture, monkeypatch, alter=alter)
    with pytest.raises(ValueError):
        run()
    assert len(t.writes) == (1 if fault == 'post-claim' else 2 if fault == 'unsafe-key' else 0)


def test_signed_bootstrap_approval_binds_exact_source_plan(plan_fixture, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement

    _, ports, _ = plan_fixture
    key = Ed25519PrivateKey.generate()
    owner = key.public_key().public_bytes_raw()
    ports['read_owner_key'] = lambda: owner
    plan = setup.prepare_provider_key_batch(**ports)
    t = FixtureTransport(plan)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', plan.scope.project)
    monkeypatch.delenv('KAORI_SERVER_NATIVE_TARGET', raising=False)
    monkeypatch.setattr(setup, '_require_current_cluster', lambda *a, **kw: None)
    monkeypatch.setattr(setup, 'require_native_audit', lambda *a, **kw: None)
    payload = setup.provider_key_approval_payload(plan)
    wire = canonical_statement(dict(payload=payload, signature=key.sign(canonical_statement(payload)).hex()))
    kwargs = dict(
        transport=t,
        root='fixture-root',
        plan=plan,
        read_current_plan=lambda: setup.prepare_provider_key_batch(**ports),
        read_owner_pin=lambda: owner,
        clock=ports['clock'],
    )
    with pytest.raises(ValueError):
        setup.provision_approved_provider_key_batch(**kwargs, read_approval_wire=lambda: wire[:-1])
    assert t.writes == []
    assert len(setup.provision_approved_provider_key_batch(**kwargs, read_approval_wire=lambda: wire)) == 4


@pytest.mark.parametrize('fault', ['clock-on-target', 'network-authority-missing', 'inconsistent-host'])
def test_prepare_requires_real_distinct_source_cohort(plan_fixture, fault):
    _, ports, _ = plan_fixture
    original = ports['read_binding']
    if fault == 'network-authority-missing':
        ports['read_network_authority'] = lambda: None
    elif fault == 'clock-on-target':
        target = ports['assets'][0]
        ports['read_binding'] = lambda p, a: (
            replace(original(p, a), machine_fingerprint=original('dns_resolution', target).machine_fingerprint)
            if p == 'independent_clock_reference'
            else original(p, a)
        )
    else:
        ports['read_binding'] = lambda p, a: (
            replace(original(p, a), machine_fingerprint='e' * 64)
            if p == 'privileged_identity' and a == ports['assets'][0]
            else original(p, a)
        )
    with pytest.raises(ValueError):
        setup.prepare_provider_key_batch(**ports)


def test_source_drift_during_native_readback_refuses_before_mount(plan_fixture, monkeypatch):
    t, run = provision(plan_fixture, monkeypatch)
    _, _, state = plan_fixture
    original = t._request
    lookups = []

    def request(path, *a, **kw):
        result = original(path, *a, **kw)
        if path == '/v1/auth/token/lookup-self':
            lookups.append(True)
            if len(lookups) == 2:
                state['changed'] = True
        return result

    monkeypatch.setattr(t, '_request', request)
    with pytest.raises(ValueError):
        run()
    assert t.writes == []


@pytest.mark.parametrize('fault', ['namespace', 'server', 'environment', 'target'])
def test_key_bootstrap_refuses_noncanonical_development_target(plan_fixture, monkeypatch, fault):
    t, run = provision(plan_fixture, monkeypatch)
    if fault == 'namespace':
        t.namespace = 'foreign'
    elif fault == 'server':
        monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', 'kaori-app-staging')
    elif fault == 'environment':
        monkeypatch.setenv('APP_ENV', 'production')
    else:
        monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', 'wrong-project')
    with pytest.raises(ValueError):
        run()
    assert t.writes == []


def test_approval_drift_during_final_mount_read_refuses_before_write(plan_fixture, monkeypatch):
    approval_ref = {}

    def capture(t, approval, state):
        approval_ref.update(approval=approval)

    t, run = provision(plan_fixture, monkeypatch, alter=capture)
    original = t._request
    mounts = []

    def request(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == '/v1/sys/mounts':
            mounts.append(True)
            if len(mounts) == 2:
                approval_ref['approval']['value'] = None
        return result

    monkeypatch.setattr(t, '_request', request)
    with pytest.raises(ValueError):
        run()
    assert t.writes == []
