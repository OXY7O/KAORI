"""Qualified deployment-owner package composition; synthetic sources only."""

from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import combined_native_witness_custody as custody
from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody
from scripts.devcontainer.provision_native_startup import plan_technical_witness_enrollment

P = 'dns_resolution'


@pytest.fixture
def package_fixture(prepared):
    from scripts.devcontainer import combined_native_installation_package as package

    f = prepared
    s = f['scope']
    keys = {
        p: rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
        for p in custody._ROLE_PURPOSES.values()
    }
    plan = plan_technical_witness_enrollment(project=s.project, cluster_id=s.cluster, keys=keys)
    common = dict(
        project=s.project, cluster=s.cluster, source=s.source, image=s.image, plan_fingerprint=plan.fingerprint
    )
    raw = recovery.canonical(
        dict(
            schema='kaori.technical_witness.local_provision.v1',
            **common,
            issued_at=_NOW.isoformat(),
            expires_at=(_NOW + timedelta(minutes=15)).isoformat(),
            **{
                p + '_public_key': k.public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                ).decode()
                for p, k in keys.items()
            },
        )
    )
    proof = recovery.canonical(
        dict(
            schema=recovery.readback_schema(technical=True),
            **common,
            intake_sha256=sha256(raw).hexdigest(),
            pins={p: f['pins'][r].public_key.hex() for r, p in custody._ROLE_PURPOSES.items()},
        )
    )
    pin_rows = dict(package.custody_pins(s, raw, proof))
    f.update(
        raw=raw,
        proof=proof,
        native=pin_rows,
        provider_sources={},
        decisions=[],
        signed=[],
        approved=None,
        current_scope=s,
        now=_NOW + timedelta(seconds=1),
        dns=None,
    )
    f['keys'] = dict(f['keys'])
    prior = PriorCustody(
        tuple(sha256(('prior-workload:' + str(i)).encode()).hexdigest() for i in range(4)),
        tuple(sha256(('prior-root:' + str(i)).encode()).hexdigest() for i in range(4)),
    )
    f['excluded'] += tuple(bytes.fromhex(k) for k in prior.roots)

    def snapshot():
        return CompletedTechnicalCustody(
            f['ports']['read_custody_origin'](),
            f['raw'],
            f['proof'],
            prior,
            tuple(
                (p, f['native'][r].public_key.hex(), f['native'][r].authority_ref)
                for r, p in custody._ROLE_PURPOSES.items()
            ),
        )

    def sign(kind, statement):
        f['signed'].append(kind)
        return f['deployment'].sign(statement)

    f['ports'] = dict(
        read_scope=lambda: f['current_scope'],
        read_custody=snapshot,
        read_custody_origin=lambda: s.source,
        qualify_custody_origin=lambda origin, current: origin == current.source,
        read_owner_authorities=lambda: (f['deployment'].public_key().public_bytes_raw(), f['excluded']),
        read_native_pin=lambda role: f['native'].get(role),
        read_provider_source=lambda purpose: f['provider_sources'].get(purpose),
        read_policy_generation=lambda: f['dns'],
        clock=lambda: f['now'],
        read_approval=lambda: f['approved'],
        sign_installation=lambda statement: sign('installation', statement),
        sign_registry=lambda statement: sign('registry', statement),
    )
    return f


def draft(f):
    from scripts.devcontainer import combined_native_installation_package as package

    args = {
        k: v
        for k, v in f['ports'].items()
        if k.startswith('read_') and k != 'read_approval' or k in ('clock', 'qualify_custody_origin')
    }
    return package.prepare_installation_intent(
        scope=f['scope'],
        issued_at=_NOW,
        expires_at=_END,
        deployment_root=f['deployment'].public_key().public_bytes_raw(),
        excluded_keys=f['excluded'],
        **args,
    )


def compose(f, intent):
    from scripts.devcontainer import combined_native_installation_package as package

    return package.compose_installation_package(intent, **f['ports'])


def register(f, purpose):
    from scripts.devcontainer import combined_native_installation_package as package

    pin = f['pins']['provider:' + purpose]
    f['native']['provider:' + purpose] = pin
    f['provider_sources'][purpose] = package.NativeProviderSource(
        purpose, pin, sha256(('source:' + purpose).encode()).hexdigest()
    )


def test_exact_custody_without_provider_remains_unavailable(package_fixture):
    f = package_fixture
    intent = draft(f)
    assert f['signed'] == []
    f['approved'] = intent.fingerprint
    result = compose(f, intent)
    assert f['signed'] == ['installation', 'registry']
    assert len(result.installation.pins) == 6
    assert result.registry.registrations == ()
    assert set(result.registry.unavailable) == PURPOSES
    assert not any(role.startswith('provider-writer:') for role, _ in result.topology.roles)
    assert dict(result.topology.roles)['passive-worker'] == ()
    assert sha256(result.installation_wire).hexdigest() == result.installation.fingerprint


def test_registered_source_requires_exact_independent_dns_generation(package_fixture):
    f = package_fixture
    register(f, P)
    with pytest.raises(AutomationPilotDenied):
        draft(f)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    result = compose(f, intent)
    assert result.registry.registrations[0].source_fingerprint == f['provider_sources'][P].source_fingerprint
    assert dict(result.topology.roles)['provider-writer:' + P]
    assert result.topology.policy_generation == f['dns']


@pytest.mark.parametrize('fault', ['approval', 'scope', 'custody', 'native', 'provider', 'policy', 'expired', 'intent'])
def test_refusal_before_signing_on_changed_scope_or_approval(package_fixture, fault):
    f = package_fixture
    register(f, P)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    if fault == 'approval':
        f['approved'] = None
    elif fault == 'scope':
        f['current_scope'] = replace(f['scope'], connection_id=10000)
    elif fault == 'custody':
        f['proof'] = b'{}'
    elif fault == 'native':
        f['native']['appointment'] = f['native']['dns-policy']
    elif fault == 'provider':
        f['provider_sources'][P] = replace(f['provider_sources'][P], source_fingerprint='9' * 64)
    elif fault == 'policy':
        f['dns'] = 'e' * 64
    elif fault == 'expired':
        f['now'] = _END
    elif fault == 'intent':
        intent = replace(intent, fingerprint='2' * 64)
    with pytest.raises(AutomationPilotDenied):
        compose(f, intent)
    assert f['signed'] == []


@pytest.mark.parametrize('fault', ['scope', 'approval', 'bad-signature', 'provider'])
def test_drift_during_first_signature_never_signs_registry(package_fixture, fault):
    f = package_fixture
    register(f, P)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    sign = f['ports']['sign_installation']

    def changed(statement):
        signature = sign(statement)
        if fault == 'scope':
            f['current_scope'] = replace(f['scope'], source='9' * 40)
        elif fault == 'approval':
            f['approved'] = '0' * 64
        elif fault == 'bad-signature':
            signature = b'0' * 64
        elif fault == 'provider':
            f['provider_sources'].clear()
        return signature

    f['ports']['sign_installation'] = changed
    with pytest.raises(AutomationPilotDenied):
        compose(f, intent)
    assert f['signed'] == ['installation']


def test_no_orphan_provider_pin_and_no_reused_excluded_key(package_fixture):
    f = package_fixture
    f['native']['provider:' + P] = f['pins']['provider:' + P]
    with pytest.raises(AutomationPilotDenied):
        draft(f)
    f['native'].pop('provider:' + P)
    f['excluded'] += (f['native']['appointment'].public_key,)
    with pytest.raises(AutomationPilotDenied):
        draft(f)
    assert f['signed'] == []


def test_approved_older_custody_origin_can_rebind_without_new_key(package_fixture):
    f = package_fixture
    old_scope = f['scope']
    old_pins = dict(f['native'])
    f['scope'] = f['current_scope'] = replace(old_scope, source='c' * 40)
    f['ports']['read_custody_origin'] = lambda: old_scope.source
    f['ports']['qualify_custody_origin'] = lambda origin, current: origin == old_scope.source and current == f['scope']
    intent = draft(f)
    f['approved'] = intent.fingerprint
    result = compose(f, intent)
    assert result.installation.scope.source == 'c' * 40
    assert dict(result.installation.pins) == old_pins
    assert intent.custody_origin == old_scope.source
    assert f['signed'] == ['installation', 'registry']


def test_unqualified_historical_origin_refuses_before_signing(package_fixture):
    f = package_fixture
    old_scope = f['scope']
    f['scope'] = f['current_scope'] = replace(old_scope, source='c' * 40)
    f['ports']['read_custody_origin'] = lambda: old_scope.source
    f['ports']['qualify_custody_origin'] = lambda *args: False
    with pytest.raises(AutomationPilotDenied):
        draft(f)
    assert f['signed'] == []


def test_owner_authority_drift_cannot_be_hidden_by_approved_intent(package_fixture):
    f = package_fixture
    intent = draft(f)
    f['approved'] = intent.fingerprint
    f['ports']['read_owner_authorities'] = lambda: (
        f['deployment'].public_key().public_bytes_raw(),
        f['excluded'] + (b'a' * 32,),
    )
    with pytest.raises(AutomationPilotDenied):
        compose(f, intent)
    assert f['signed'] == []


def test_public_package_readback_without_signing(package_fixture):
    from scripts.devcontainer import combined_native_installation_package as package

    f = package_fixture
    register(f, P)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    issued = compose(f, intent)
    wire = package.public_package_wire(issued)
    read_ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    assert (
        package.qualify_public_package(
            wire,
            expected_fingerprint=sha256(wire).hexdigest(),
            intent=intent,
            **read_ports,
        )
        == issued
    )
    assert f['signed'] == ['installation', 'registry']


@pytest.mark.parametrize('fault', ['wire', 'fingerprint', 'approval', 'policy', 'custody', 'registry'])
def test_public_package_readback_refuses_tampered_or_changed_owner(package_fixture, fault):
    import json

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import combined_native_installation_package as package

    f = package_fixture
    register(f, P)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    issued = compose(f, intent)
    wire = package.public_package_wire(issued)
    expected = sha256(wire).hexdigest()
    if fault == 'wire':
        wire = b' ' + wire
        expected = sha256(wire).hexdigest()
    elif fault == 'fingerprint':
        expected = '0' * 64
    elif fault == 'approval':
        f['approved'] = '0' * 64
    elif fault == 'policy':
        f['dns'] = 'e' * 64
    elif fault == 'custody':
        f['proof'] = b'{}'
    elif fault == 'registry':
        obj = json.loads(wire)
        obj['registry'] = obj['installation']
        wire = canonical_statement(obj)
        expected = sha256(wire).hexdigest()
    read_ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    with pytest.raises(AutomationPilotDenied):
        package.qualify_public_package(wire, expected_fingerprint=expected, intent=intent, **read_ports)
    assert f['signed'] == ['installation', 'registry']


@pytest.fixture
def publication(package_fixture, tmp_path, monkeypatch):
    import os

    from scripts.devcontainer import combined_native_installation_delivery as delivery
    from scripts.devcontainer import combined_native_installation_package as package

    f = package_fixture
    intent = draft(f)
    f['approved'] = intent.fingerprint
    wire = package.public_package_wire(compose(f, intent))
    path = tmp_path / 'protected'
    path.mkdir()
    monkeypatch.setattr(delivery, '_open_directory', lambda *a, **kw: os.open(path, os.O_RDONLY | os.O_DIRECTORY))
    ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    args = dict(intent=intent, expected_fingerprint=sha256(wire).hexdigest(), **ports)
    return f, wire, path, args


def test_public_delivery_exact_create_once_and_independent_readback(publication):
    from scripts.devcontainer import combined_native_installation_delivery as delivery

    f, wire, path, args = publication
    assert delivery.install_public_package(wire, **args) == 'published'
    stored = path / 'package.json'
    before = stored.stat().st_mtime_ns
    assert stored.read_bytes() == wire
    assert delivery.read_public_package(**args).intent == args['intent']
    assert delivery.install_public_package(wire, **args) == 'already-recorded'
    assert stored.stat().st_mtime_ns == before
    assert f['signed'] == ['installation', 'registry']


@pytest.mark.parametrize('fault', ['existing-drift', 'partial', 'symlink', 'missing-approval', 'writable-file'])
def test_public_delivery_refuses_uncertain_contents_without_replacement(publication, fault):
    from scripts.devcontainer import combined_native_installation_delivery as delivery

    f, wire, path, args = publication
    file = path / 'package.json'
    if fault == 'existing-drift':
        file.write_bytes(b'other')
        file.chmod(0o444)
    elif fault == 'partial':
        (path / '.uncommitted').write_bytes(wire)
    elif fault == 'symlink':
        (path.parent / 'foreign').write_bytes(wire)
        file.symlink_to(path.parent / 'foreign')
    elif fault == 'missing-approval':
        f['approved'] = None
    elif fault == 'writable-file':
        file.write_bytes(wire)
        file.chmod(0o644)
    before = sorted((p.name, p.read_bytes()) for p in path.iterdir())
    with pytest.raises(AutomationPilotDenied):
        delivery.install_public_package(wire, **args)
    with pytest.raises(AutomationPilotDenied):
        delivery.read_public_package(**args)
    assert before == sorted((p.name, p.read_bytes()) for p in path.iterdir())


def test_delivery_mounts_are_exact_and_worker_has_no_package_mount(package_fixture):
    from scripts.devcontainer import combined_native_installation_delivery as delivery

    f = package_fixture
    intent = draft(f)
    read = delivery.package_mount(intent, 'reader')
    write = delivery.package_mount(intent, 'writer')
    assert intent.scope.project in read and intent.fingerprint in read and read.endswith(',readonly')
    assert intent.scope.project in write and intent.fingerprint in write and 'readonly' not in write
    with pytest.raises(AutomationPilotDenied):
        delivery.package_mount(intent, 'passive-worker')
    # The test container has no such protected fixture mount; fail closed.
    with pytest.raises(AutomationPilotDenied):
        delivery._open_directory(intent, 'reader')


def test_package_reader_does_not_confuse_access_time_with_content_drift(publication):
    import os

    from scripts.devcontainer import combined_native_installation_delivery as delivery

    _, wire, path, args = publication
    assert delivery.install_public_package(wire, **args) == 'published'
    stored = path / 'package.json'
    mtime = stored.stat().st_mtime_ns
    os.utime(stored, ns=(0, mtime))
    assert delivery.read_public_package(**args).intent == args['intent']


@pytest.mark.parametrize('fault', ['', 'pin', 'ref', 'old-root', 'old-workload', 'origin', 'missing-role'])
def test_owner_custody_projection_requires_verified_native_role_readback(package_fixture, fault):
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer.technical_witness_authority_install import qualify_technical_handoff

    f = package_fixture
    scope = f['scope']
    raw, proof = f['raw'], f['proof']
    _, record = qualify_technical_handoff(
        raw, proof, project=scope.project, cluster=scope.cluster, source=scope.source, image=scope.image
    )
    prior = PriorCustody(
        tuple(sha256(('prior-workload:' + str(i)).encode()).hexdigest() for i in range(4)),
        tuple(sha256(('prior-root:' + str(i)).encode()).hexdigest() for i in range(4)),
    )
    native = tuple(
        (p, f['native'][r].public_key.hex(), f['native'][r].authority_ref) for r, p in custody._ROLE_PURPOSES.items()
    )
    result = CompletedTechnicalCustody(scope.source, raw, proof, prior, native)
    if fault == 'pin':
        result = replace(result, pins=((native[0][0], '0' * 64, native[0][2]), *native[1:]))
    elif fault == 'ref':
        result = replace(result, pins=((native[0][0], native[0][1], '0' * 64), *native[1:]))
    elif fault == 'old-root':
        result = replace(result, prior=replace(prior, roots=(native[0][1], *prior.roots[1:])))
    elif fault == 'old-workload':
        result = replace(result, prior=replace(prior, workloads=(record.workloads[0], *prior.workloads[1:])))
    elif fault == 'origin':
        result = replace(result, origin='f' * 40)
    elif fault == 'missing-role':
        result = replace(result, pins=native[:-1])
    if fault:
        with pytest.raises(AutomationPilotDenied):
            package.qualify_completed_custody(
                scope, result, qualify_origin=lambda origin, current: origin == current.source
            )
    else:
        ready = package.qualify_completed_custody(
            scope, result, qualify_origin=lambda origin, current: origin == current.source
        )
        assert dict(ready.pins) == f['native'] and ready.custody_fingerprint == sha256(proof).hexdigest()
        assert set(ready.prior_roots) == {bytes.fromhex(k) for k in prior.roots}


@pytest.fixture
def full_preparation(package_fixture, monkeypatch, tmp_path, request):
    """Exact signed synthetic install, qualified request and mounted public files."""
    import os
    from uuid import uuid4

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from test_remote_technical_signed_handoff_4800 import _TARGETS, _envelope

    from app.bootstrap.combined_technical_request_operator import CombinedRequestProjection
    from app.infrastructure_automation import remote_combined_dns_policy as dns
    from app.infrastructure_automation.remote_combined_technical_context import (
        CombinedTechnicalContextSnapshot,
        combined_target_authority_ref,
    )
    from app.infrastructure_automation.remote_combined_technical_request import (
        CombinedRequest,
        CombinedRequestDecision,
        _decision_record,
        _request_record,
    )
    from app.infrastructure_automation.remote_combined_technical_source import (
        TECHNICAL_CANDIDATE_SHA,
        CombinedTechnicalSourceReview,
        combined_technical_source_fingerprint,
        combined_technical_source_policy_blobs,
    )
    from scripts.devcontainer import combined_native_installation_delivery as delivery
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
    from scripts.devcontainer.result_live_launcher import LiveResultDeployment
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
    from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, _encode, appointment_fingerprint

    f = package_fixture
    profile, policy = combined_technical_source_policy_blobs()
    source = CombinedTechnicalSourceReview(
        TECHNICAL_CANDIDATE_SHA, combined_technical_source_fingerprint(), policy, profile
    )
    s = f['scope'] = f['current_scope'] = replace(f['scope'], source_review_fingerprint=source.fingerprint)
    keys = tuple(Ed25519PrivateKey.generate().public_key().public_bytes_raw() for _ in range(5))
    p = PrincipalAppointment(s.project, s.cluster, s.connection_id, s.source, *keys[:3], '1' * 64, '2' * 64, *keys[3:])
    f['excluded'] += keys
    context = replace(f['context'], dns_policy_ref=None, dns_requirements=())
    context = replace(
        context,
        target_authority_ref=combined_target_authority_ref(
            actor_id=12,
            connection_id=s.connection_id,
            source_review_fingerprint=source.fingerprint,
            inventory_source_revision='f' * 40,
            inventory_store_binding=context.inventory_store_binding,
            host_registry_fingerprint=context.host_registry_fingerprint,
            access_prerequisite_fingerprint=context.host_access_fingerprint,
            targets=_TARGETS,
            execution_environment_digest=s.ee_digest,
        ),
    )
    import json

    from test_remote_combined_dns_policy_4800 import fixture_policy

    other_wire, _, _ = fixture_policy(context, _TARGETS, issued=_NOW, expires=_END)
    dns_key = f['keys']['dns-policy']
    # The native custody fixture uses the exact public pin independently read back.
    wire = _envelope(json.loads(other_wire)['payload'], dns_key)
    f['dns'] = sha256(wire).hexdigest()
    mode = getattr(request, 'param', None)
    if mode == 'catalog-bound':
        f['ports']['read_source_catalog_fingerprint'] = lambda: 'c' * 64
    for purpose in sorted(PURPOSES):
        if mode != 'signed-partial' or purpose != 'network_path_policy':
            register(f, purpose)
    if mode == 'duplicate-source':
        f['provider_sources']['network_path_policy'] = replace(
            f['provider_sources']['network_path_policy'],
            source_fingerprint=f['provider_sources'][P].source_fingerprint,
        )
    intent = draft(f)
    f['approved'] = intent.fingerprint
    result = compose(f, intent)
    package_wire = package.public_package_wire(result)
    path = tmp_path / 'protected-full'
    path.mkdir()
    monkeypatch.setattr(delivery, '_open_directory', lambda *a, **kw: os.open(path, os.O_RDONLY | os.O_DIRECTORY))
    ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    stored = dict(intent=intent, expected_fingerprint=sha256(package_wire).hexdigest(), **ports)
    assert delivery.install_public_package(package_wire, **stored) == 'published'
    prefix = f'connection-{s.connection_id}-'
    data = {
        'policy-root.pub': dns_key.public_key().public_bytes_raw(),
        prefix + 'pin': f['dns'].encode(),
        prefix + 'policy.json': wire,
    }
    f['dns_data'] = data
    monkeypatch.setattr(dns, '_mount_present', lambda: not f.get('dns_missing', False))
    monkeypatch.setattr(
        dns,
        'list_authority_files',
        lambda path, name, max_matches: tuple(sorted(n for n in data if n.startswith(name))),
    )
    monkeypatch.setattr(dns, 'read_authority_file', lambda path, name, **kw: data.get(name))
    qualified = dns.read_protected_combined_dns_policy(
        base_context=context, targets=_TARGETS, scope_expires_at=_END, now=f['now']
    )
    target = CombinedTechnicalContextSnapshot(
        qualified.context,
        _TARGETS,
        qualified.context.fingerprint(_TARGETS),
        source.revision,
        'f' * 40,
        s.ee_digest,
        _END,
    )
    issue = dict(
        actor_id=12,
        job_public_id=str(uuid4()),
        attempt_nonce='3' * 64,
        issued_at=_NOW,
        expires_at=_END - timedelta(seconds=1),
    )
    request = CombinedRequest(
        s.connection_id,
        context_fingerprint=target.context_fingerprint,
        request_fingerprint=_request_record(source, target, **issue)['request_fingerprint'],
        **issue,
    )
    ack = _decision_record(request, 13, f['now'])
    decision = CombinedRequestDecision(request, 13, ack['acknowledgement_fingerprint'], f['now'], request.expires_at)
    projection = CombinedRequestProjection(appointment_fingerprint(p), s.project, '4' * 64, source, target, decision)
    plan = CombinedDeploymentPlan(
        LiveResultDeployment(s.project, s.connection_id, s.source, 'sha256:' + 'c' * 64, 'd' * 64, 'sha256:' + 'e' * 64)
    )

    def current_binding():
        if f.get('binding_drift'):
            raise ValueError('binding changed')

    bound = BoundLedger(
        s.project,
        s.cluster,
        s.source,
        s.source,
        s.image,
        '/workspace/kaori',
        s.connection_id,
        1,
        {},
        _encode(p),
        b'',
        b'',
        current_binding,
    )
    f.update(
        plan=plan,
        projection=projection,
        roles=dict(result.topology.roles),
        package_args=stored,
        bound=bound,
        approval_request=request.request_fingerprint,
        prequal_signed=tuple(f['signed']),
    )
    return f


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'missing-package',
        'approval',
        'request',
        'source',
        'mount',
        'dns-root',
        'dns-missing',
        'binding',
        'deployment',
        'provider',
        'expired',
        'ack',
        'readback-drift',
    ],
)
def test_full_preparation_read_only_exact_package_and_request(full_preparation, fault):
    from scripts.devcontainer import combined_native_full_preparation as full

    f = full_preparation
    args = f['package_args']
    if fault == 'approval':
        f['approved'] = None
    elif fault == 'request':
        f['approval_request'] = '0' * 64
    elif fault == 'source':
        f['projection'] = replace(f['projection'], source=replace(f['projection'].source, fingerprint='0' * 64))
    elif fault == 'mount':
        f['roles']['passive-worker'] = f['roles']['result-owner']
    elif fault == 'dns-root':
        f['dns_data']['policy-root.pub'] = b'x' * 32
    elif fault == 'dns-missing':
        f['dns_missing'] = True
    elif fault == 'binding':
        f['binding_drift'] = True
    elif fault == 'provider':
        f['provider_sources'].pop(P)
    elif fault == 'expired':
        f['now'] = _END
    elif fault == 'ack':
        f['projection'] = replace(f['projection'], decision=replace(f['projection'].decision, checker_id=12))
    elif fault == 'missing-package':
        args = {**args, 'expected_fingerprint': '0' * 64}
    reads = 0

    def projection():
        nonlocal reads
        reads += 1
        value = f['projection']
        if fault == 'readback-drift' and reads > 1:
            return replace(value, decision=replace(value.decision, acknowledgement_fingerprint='0' * 64))
        # Different nonces on each independent read are expected.
        return replace(value, nonce=sha256(str(reads).encode()).hexdigest())

    call = dict(
        bound=f['bound'],
        expected_deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        read_deployment=lambda: (
            replace(f['plan'], artifact=replace(f['plan'].artifact, controller_image='sha256:' + '0' * 64))
            if fault == 'deployment'
            else f['plan']
        ),
        read_projection=projection,
        read_role_mounts=lambda: dict(f['roles']),
        package_read_ports=args,
    )
    if fault is None:
        result = full.qualify_full_native_preparation(**call)
        assert result.request_fingerprint == f['approval_request']
        assert result.execution_authorized is False and result.mutation_authorized is False
        assert result.full_preflight_verified is False
        assert result.provider_purposes == tuple(sorted(PURPOSES))
        assert reads >= 2
    else:
        with pytest.raises(AutomationPilotDenied):
            full.qualify_full_native_preparation(**call)
    assert tuple(f['signed']) == f['prequal_signed']


def test_prequalified_coordinator_refuses_missing_installation_before_appointment(full_preparation, monkeypatch):
    from scripts.devcontainer import combined_native_full_preparation as full
    from scripts.devcontainer import combined_native_witness_coordinator as coordinator
    from scripts.devcontainer.combined_native_installation_delivery import read_public_package
    from scripts.devcontainer.combined_native_provider_session import (
        NativeProviderObservationGroup,
        NativeProviderPorts,
    )
    from scripts.devcontainer.combined_native_witness_coordinator import NativeWitnessCoordinator

    monkeypatch.setattr(coordinator, 'require_native_provider_mounts', lambda project: None)

    f = full_preparation
    snapshot = full.qualify_full_native_preparation(
        bound=f['bound'],
        expected_deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        read_deployment=lambda: f['plan'],
        read_projection=lambda: f['projection'],
        read_role_mounts=lambda: f['roles'],
        package_read_ports=f['package_args'],
    )
    installed = read_public_package(**f['package_args'])
    calls = []

    def disallowed(*a, **kw):
        calls.append('unexpected')
        raise AssertionError('no observation/signing/publication during preparation')

    group = NativeProviderObservationGroup(
        ports={p: NativeProviderPorts(*([disallowed] * 7)) for p in PURPOSES},
        read_registrations=lambda: installed.registry,
        read_installation=lambda: installed.installation,
        clock=lambda: f['now'],
        clock_boundary=disallowed,
    )
    state = {'installation': installed.installation}
    c = NativeWitnessCoordinator(
        read_installation=lambda: state['installation'],
        read_context=disallowed,
        sign_appointment=disallowed,
        sign_witness=disallowed,
        publish_evidence=disallowed,
        publish_authority=disallowed,
        clock=lambda: f['now'],
        provider_group=group,
        read_topology=lambda: installed.topology,
        read_role_mounts=lambda: f['roles'],
        full_preparation=snapshot,
    )
    assert c.require_full_preparation(f['bound'], f['approval_request'], f['projection']) == snapshot
    group._clock_boundary = None
    with pytest.raises(AutomationPilotDenied):
        c.require_full_preparation(f['bound'], f['approval_request'], f['projection'])
    group._clock_boundary = disallowed
    # Old request may not be silently substituted.
    for altered in (
        replace(f['projection'], decision=replace(f['projection'].decision, checker_id=12)),
        replace(f['projection'], target=replace(f['projection'].target, context_fingerprint='0' * 64)),
    ):
        with pytest.raises(AutomationPilotDenied):
            c.require_full_preparation(f['bound'], f['approval_request'], altered)
    original = group.ports[P]
    group.ports[P] = replace(original, start=None)
    with pytest.raises(AutomationPilotDenied):
        c.require_full_preparation(f['bound'], f['approval_request'], f['projection'])
    group.ports[P] = group.ports['network_path_policy']
    with pytest.raises(AutomationPilotDenied):
        c.require_full_preparation(f['bound'], f['approval_request'], f['projection'])
    group.ports[P] = original
    state['installation'] = None
    with pytest.raises(AutomationPilotDenied):
        c.require_full_preparation(f['bound'], f['approval_request'], f['projection'])
    with pytest.raises(AutomationPilotDenied):
        c.prepare(None, (), None, None, disallowed)
    assert c.abort() is True and calls == []


@pytest.mark.parametrize('full_preparation', ['signed-partial', 'duplicate-source'], indirect=True)
def test_valid_signed_partial_and_reused_source_never_qualify_full(full_preparation):
    from scripts.devcontainer import combined_native_full_preparation as full

    f = full_preparation
    with pytest.raises(AutomationPilotDenied):
        full.qualify_full_native_preparation(
            bound=f['bound'],
            expected_deployment=f['plan'],
            request_fingerprint=f['approval_request'],
            read_deployment=lambda: f['plan'],
            read_projection=lambda: f['projection'],
            read_role_mounts=lambda: f['roles'],
            package_read_ports=f['package_args'],
        )
    assert tuple(f['signed']) == f['prequal_signed']


def test_prequalified_binding_is_immutable_after_request_consumption(full_preparation):
    from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
    from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
    from scripts.devcontainer import combined_native_full_preparation as full

    f = full_preparation
    snapshot = full.qualify_full_native_preparation(
        bound=f['bound'],
        expected_deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        read_deployment=lambda: f['plan'],
        read_projection=lambda: f['projection'],
        read_role_mounts=lambda: f['roles'],
        package_read_ports=f['package_args'],
    )
    p = f['projection']
    r = p.decision.request
    t = p.target
    c = t.context
    b = CombinedTechnicalResultBinding(
        r.job_public_id,
        r.actor_id,
        r.connection_id,
        r.attempt_nonce,
        p.source.fingerprint,
        '1' * 64,
        t.context_fingerprint,
        '2' * 64,
        '3' * 64,
        c.host_registry_fingerprint,
        c.host_access_fingerprint,
        c.inventory_store_binding,
        t.execution_environment_digest,
        technical_targets_fingerprint(t.targets),
    )
    assert snapshot.require_binding(b, t.targets) is None
    for wrong in (
        dict(job_public_id='00000000-0000-4000-8000-000000000001'),
        dict(actor_id=99),
        dict(connection_id=100),
        dict(attempt_nonce='0' * 64),
        dict(source_review_fingerprint='0' * 64),
        dict(target_review_fingerprint='0' * 64),
        dict(host_registry_fingerprint='0' * 64),
        dict(host_access_fingerprint='0' * 64),
        dict(inventory_store_binding='0' * 64),
        dict(ee_digest='sha256:' + '0' * 64),
    ):
        with pytest.raises(AutomationPilotDenied):
            snapshot.require_binding(replace(b, **wrong), t.targets)
    with pytest.raises(AutomationPilotDenied):
        snapshot.require_binding(b, t.targets[::-1])


@pytest.mark.parametrize('full_preparation', [None, 'catalog-bound'], indirect=True)
@pytest.mark.parametrize('use_factory', [False, True])
@pytest.mark.parametrize(
    'fault', [None, 'no-selection', 'different-deployment', 'wrong-package', 'projection-lost', 'selection-changed']
)
def test_protected_full_controller_factory_is_exact_and_read_only(full_preparation, monkeypatch, fault, use_factory):
    from scripts.devcontainer import combined_native_full_controller_ports as full
    from scripts.devcontainer import combined_native_witness_coordinator as coordinator
    from scripts.devcontainer.combined_linux_provider_group import (
        ProtectedLinuxProviderFactory,
        ProtectedLinuxProviderRole,
    )
    from scripts.devcontainer.combined_native_installation_delivery import read_public_package
    from scripts.devcontainer.combined_native_provider_session import (
        NativeProviderObservationGroup,
        NativeProviderPorts,
    )

    f = full_preparation
    installed = read_public_package(**f['package_args'])
    clock = f['package_args']['clock']
    from scripts.devcontainer.combined_native_full_selection_install import full_selection_record
    from scripts.devcontainer.combined_native_policy_review_install import qualify_native_policy_reader_scope

    policy = qualify_native_policy_reader_scope(
        package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles']
    )
    selected = full_selection_record(f['plan'], policy, clock=clock)
    state = {'selection': selected}
    from scripts.devcontainer import combined_native_source_active_selection as active

    intent = f['package_args']['intent']
    catalog = intent.source_catalog_fingerprint
    if catalog is not None:
        state['active'] = active.NativeActiveSourceSelection(
            intent.scope,
            catalog,
            None,
            active.initial_enrollment_job_fingerprint(intent.scope, catalog),
            intent.fingerprint,
            f['package_args']['expected_fingerprint'],
            'a' * 64,
        )
        monkeypatch.setattr(active, 'read_active_source_selection', lambda **kw: state['active'])
        # Synthetic package fixture has no mounted owner journal or signed source
        # receipts. The real binding adapter is exercised with the separate
        # journal/receipt fixture; this test checks the controller's selection.
        rebound = []

        def synthetic_rebind(value):
            rebound.append(value['intent'].source_catalog_fingerprint)
            return value

        monkeypatch.setattr(full, 'bind_active_source_package_read_ports', synthetic_rebind)
    if fault == 'no-selection':
        state['selection'] = None
    elif fault == 'different-deployment':
        state['selection'] = replace(selected, deployment_fingerprint='0' * 64)
    elif fault == 'wrong-package':
        state['selection'] = replace(selected, public_package_fingerprint='0' * 64)
    calls = []

    def disallowed(*a, **kw):
        calls.append('unexpected')
        raise AssertionError('read-only qualification must not sign or start provider')

    def read_projection(bound, request):
        assert bound is not f['bound'] and request == f['approval_request']
        assert bound.native_policy_reader_scope.policy_generation == f['dns']
        assert bound.full_native_preparation is None
        if fault == 'projection-lost':
            return None
        return f['projection']

    reads = 0

    def read_selection(expected, *, clock):
        nonlocal reads
        reads += 1
        if fault == 'selection-changed' and reads > 1:
            return None
        return state['selection']

    group = NativeProviderObservationGroup(
        ports={p: NativeProviderPorts(*([disallowed] * 7)) for p in PURPOSES},
        read_registrations=lambda: installed.registry,
        read_installation=lambda: installed.installation,
        clock=clock,
        clock_boundary=disallowed,
    )
    monkeypatch.setattr(coordinator, 'require_native_provider_mounts', lambda project: None)
    monkeypatch.setattr(full, 'read_protected_full_selection', read_selection)

    def role(registration):
        def forbidden(*a, **kw):
            return disallowed(*a, **kw)

        def forbidden_publish(*a, **kw):
            return disallowed(*a, **kw)

        return ProtectedLinuxProviderRole(
            registration,
            lambda: registration,
            disallowed,
            forbidden,
            forbidden_publish,
        )

    factory = (
        ProtectedLinuxProviderFactory(
            {r.purpose: role(r) for r in installed.registry.registrations}, lambda: installed.registry
        )
        if use_factory
        else None
    )
    ports = full.ProtectedFullNativeControllerPorts(
        f['package_args'],
        read_projection,
        lambda: f['roles'],
        lambda: installed.installation,
        lambda: installed.topology,
        disallowed,
        disallowed,
        disallowed,
        disallowed,
        disallowed,
        None if use_factory else group,
        factory,
    )
    args = dict(
        bound=f['bound'],
        deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        ports=ports,
        read_deployment=lambda: f['plan'],
        clock=clock,
    )
    if fault is None:
        c = full.prepare_protected_full_coordinator(**args)
        if catalog is not None:
            assert rebound == [catalog]
        assert c.full_preparation.request_fingerprint == f['approval_request']
        assert c.full_preparation.execution_authorized is False
        # A later loss of owner selection is not optional or a partial fallback.
        if catalog is not None:
            state['active'] = None
        else:
            state['selection'] = None
        with pytest.raises(AutomationPilotDenied):
            c.require_full_preparation(f['bound'], f['approval_request'], f['projection'])
    else:
        with pytest.raises(AutomationPilotDenied):
            full.prepare_protected_full_coordinator(**args)
    assert calls == [] and tuple(f['signed']) == f['prequal_signed']


def test_full_native_reader_mounts_are_exact_and_never_reach_signer_or_passive_worker(full_preparation):
    from scripts.devcontainer import combined_native_full_preparation as full
    from scripts.devcontainer import combined_native_witness_installer as installer
    from scripts.devcontainer.worker_authority_ledger_launcher import ledger_job

    f = full_preparation
    snapshot = full.qualify_full_native_preparation(
        bound=f['bound'],
        expected_deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        read_deployment=lambda: f['plan'],
        read_projection=lambda: f['projection'],
        read_role_mounts=lambda: f['roles'],
        package_read_ports=f['package_args'],
    )
    bound = full.bind_full_native_readers(f['bound'], snapshot, f['approval_request'], clock=f['ports']['clock'])
    assert bound.full_native_preparation == snapshot and f['bound'].full_native_preparation is None
    common = dict(
        project=bound.project,
        cluster=bound.cluster,
        source=bound.source,
        native_source=bound.native_source,
        image=bound.image,
        checkout=bound.checkout,
        connection_id=bound.connection_id,
        nonce='3' * 64,
    )
    review = {
        'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
        'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
        'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
    }
    generation = snapshot.policy_generation
    policy = installer.native_witness_mounts(bound.project, 'policy-reader', policy_generation=generation)
    result = installer.native_witness_mounts(bound.project, 'result-owner', policy_generation=generation)
    for op in (
        'combined-request-read',
        'combined-owner-run',
        'combined-start-run',
        'combined-post-run',
        'combined-request-prove',
        'combined-owner-prove',
        'combined-start-prove',
        'combined-post-prove',
        'combined-post-review',
    ):
        signer = op.endswith('prove') or op.endswith('review')
        args = dict(common, operation=op, db_version=None if signer else 1, review_scope=None if signer else review)
        legacy = ledger_job(**args)
        actual = ledger_job(**args, full_native_preparation=snapshot)
        new = [m for m in actual if 'combined-independent-witness' in m and m not in legacy]
        assert tuple(new) == (() if signer else result if op == 'combined-post-run' else policy)
        assert all('readonly' in m for m in new)
    from uuid import uuid4

    from app.infrastructure_automation.remote_combined_technical_lifecycle import CombinedLaunchReservation
    from scripts.devcontainer.worker_combined_technical_owner_session import prewarmed_owner_job

    actual_bound = replace(bound, review_scope=review)
    reservation = CombinedLaunchReservation(str(uuid4()), 'b' * 64)
    for role in ('owner', 'reviewer'):
        command = prewarmed_owner_job(actual_bound, reservation, f['approval_request'], role, split_receipt=True)
        selected = [m for m in command if 'combined-independent-witness' in m]
        assert tuple(selected) == (result if role == 'owner' else ())
    assert installer.native_witness_mounts(bound.project, 'passive-worker') == ()
    with pytest.raises(Exception):
        ledger_job(
            **{**common, 'source': '0' * 40},
            operation='combined-request-read',
            db_version=1,
            review_scope=review,
            full_native_preparation=snapshot,
        )
    with pytest.raises(Exception):
        ledger_job(
            **common, operation='result-read', db_version=1, review_scope=review, full_native_preparation=snapshot
        )


def test_completed_archive_role_fixed_mounts_and_independent_docker_readback(full_preparation):
    import json
    from copy import deepcopy

    from test_remote_combined_technical_prepared_launch_4800 import inspection

    from scripts.devcontainer import combined_completed_review_archive_role as archive_role
    from scripts.devcontainer import combined_native_full_preparation as full
    from scripts.devcontainer.combined_terminal_review_archive_delivery import terminal_archive_mount
    from scripts.devcontainer.worker_authority_principals import parse_appointment

    f = full_preparation
    snapshot = full.qualify_full_native_preparation(
        bound=f['bound'],
        expected_deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        read_deployment=lambda: f['plan'],
        read_projection=lambda: f['projection'],
        read_role_mounts=lambda: f['roles'],
        package_read_ports=f['package_args'],
    )
    bound = full.bind_full_native_readers(f['bound'], snapshot, f['approval_request'], clock=f['ports']['clock'])
    bound = replace(
        bound,
        review_scope={
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_INVENTORY_KV_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID': '1',
            'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT': 'kaori-automation',
            'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT': 'development',
        },
    )
    nonce = '3' * 64
    p = parse_appointment(bound.appointment)
    mounts = {role: terminal_archive_mount(p, role) for role in ('reader', 'writer')}
    for role in ('reviewer', 'reader', 'writer'):
        args = archive_role.archive_role_args(bound, nonce, role)
        archive_mounts = [arg for arg in args if 'combined-terminal-review' in arg]
        assert archive_mounts == (
            []
            if role == 'reviewer'
            else [mounts['reader']]
            if role == 'reader'
            else [mounts['reader'], mounts['writer']]
        )
        assert args[args.index('--network') + 1] == ('none' if role == 'reviewer' else bound.project + '_default')
        assert args[args.index('--user') + 1] == '1000:1000'
        assert '--read-only' in args and '--cap-add' not in args
        row, env = inspection(bound, None, None, role, 'created', args_fn=lambda *unused: args)
        if role == 'writer':
            for entry in row['HostConfig']['Mounts']:
                if entry['Target'] == '/run/kaori/combined-terminal-review-writer':
                    entry['ReadOnly'] = False
            for entry in row['Mounts']:
                if entry['Destination'] == '/run/kaori/combined-terminal-review-writer':
                    entry['RW'] = True

        def qualify(value):
            return archive_role.qualify_archive_role(bound, nonce, role, 'd' * 64, env, value, phase='created')

        assert qualify(row)
        for mutation in (
            lambda q: q['Mounts'][0].update(RW=True),
            lambda q: q['Config'].update(User='0:0'),
            lambda q: q['Config']['Cmd'].append('unapproved'),
            lambda q: q['HostConfig'].update(Privileged=True),
            lambda q: q['Config']['Labels'].update({'kaori.combined.archive-role': 'foreign'}),
        ):
            bad = deepcopy(row)
            mutation(bad)
            assert not qualify(bad)
        if role == 'writer':
            bad = deepcopy(row)
            next(q for q in bad['HostConfig']['Mounts'] if q['Target'].endswith('review-writer'))['VolumeOptions'][
                'Subpath'
            ] = 'other'
            assert not qualify(bad)
    with pytest.raises(ValueError):
        archive_role.archive_role_args(replace(bound, full_native_preparation=None), nonce, 'writer')

    # A separate one-shot owner job independently observes exact created and
    # exited role metadata. No start/retry/removal of a foreign or ambiguous role.
    from types import SimpleNamespace

    for fault in (None, 'mount-drift', 'uncertain-running'):
        state = {'phase': None, 'starts': 0, 'removes': 0}

        def docker(*command):
            if command[:2] == ('image', 'inspect'):
                return json.dumps([{'Id': bound.image, 'Config': {'Env': list(env)}}])
            if command[0] == 'ps':
                return 'd' * 64 if state['phase'] is not None else ''
            if command[0] == 'create':
                assert list(command) == archive_role.archive_role_args(bound, nonce, 'writer')
                state['phase'] = 'created'
                return 'd' * 64
            if command[0] == 'inspect':
                current = deepcopy(row)
                phase = state['phase']
                current['State'].update(
                    Status=phase, Running=phase == 'running', Pid=5 if phase == 'running' else 0, ExitCode=0
                )
                if phase == 'running':
                    current['NetworkSettings']['Networks'] = {bound.project + '_default': {}}
                if fault == 'mount-drift':
                    current['Mounts'][0]['RW'] = True
                return json.dumps([current])
            if command[0] == 'rm':
                assert command == ('rm', 'd' * 64)
                assert state['phase'] == 'exited'
                state['removes'] += 1
                state['phase'] = None
                return 'd' * 64
            raise AssertionError(command)

        def start(identifier, raw, timeout):
            assert identifier == 'd' * 64 and raw == b'fixture-only'
            state['starts'] += 1
            if fault == 'uncertain-running':
                state['phase'] = 'running'
                raise TimeoutError()
            state['phase'] = 'exited'
            return SimpleNamespace(returncode=0, stdout=b'fixture-result')

        output = archive_role._run_archive_role(bound, nonce, 'writer', b'fixture-only', docker=docker, start=start)
        if fault is None:
            assert output == b'fixture-result'
            assert state == {'phase': None, 'starts': 1, 'removes': 1}
        else:
            assert output is None and state['removes'] == 0
            assert state['starts'] == (1 if fault == 'uncertain-running' else 0)

    # Optional true UID1000 named-volume installer fixture, no live state.
    import os
    import re
    from pathlib import Path

    if volume := os.environ.get('KAORI_QA_ARCHIVE_INSTALL_VOLUME'):
        from scripts.devcontainer import portable_docker

        assert re.fullmatch(r'kaori-archive-install-fixture-[0-9a-f]{12}', volume)
        root = Path('/run/kaori/archive-install-root')
        # The fixture owns its isolated named volume; project parent exists.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(portable_docker, 'PARENT', root)
            patch.setattr(portable_docker, 'VOLUME', volume)
            # The prequalification fixture creates root-owned public package
            # evidence first. Drop effective identity for the actual installer.
            assert os.geteuid() == os.getegid() == 0
            os.setegid(1000)
            os.seteuid(1000)
            try:
                project = root / bound.project
                project.mkdir(mode=0o700)
                archive_role.prepare_archive_directory(bound)
                target = project / 'combined-terminal-review' / str(bound.connection_id)
                assert target.stat().st_uid == target.stat().st_gid == 1000
                assert target.stat().st_mode & 0o777 == 0o700
                marker = target / 'synthetic-record'
                marker.write_bytes(b'preserve')
                archive_role.prepare_archive_directory(bound)
                assert marker.read_bytes() == b'preserve'
                target.chmod(0o755)
                with pytest.raises(ValueError):
                    archive_role.prepare_archive_directory(bound)
                assert target.stat().st_mode & 0o777 == 0o755
            finally:
                os.seteuid(0)
                os.setegid(0)


def prepare_setup(f, read_preflight):
    from scripts.devcontainer import combined_native_installation_package as package

    args = {
        k: v
        for k, v in f['ports'].items()
        if k.startswith('read_')
        and k not in ('read_approval', 'read_custody', 'read_custody_origin')
        or k in ('clock', 'qualify_custody_origin')
    }
    return package.prepare_protected_setup(
        scope=f['scope'],
        issued_at=_NOW,
        expires_at=_END,
        deployment_root=f['deployment'].public_key().public_bytes_raw(),
        excluded_keys=f['excluded'],
        read_preflight=read_preflight,
        **args,
    )


def test_setup_without_technical_custody_never_reads_sources_or_signs(package_fixture):
    from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

    f = package_fixture
    prior = f['ports']['read_custody']().prior
    f['ports']['read_provider_source'] = lambda _: pytest.fail('absent custody must not read providers')
    f['ports']['read_native_pin'] = lambda _: pytest.fail('absent custody must not read native pins')
    result = prepare_setup(f, lambda: TechnicalCustodyPreflight('custody_required', prior, None))
    assert result.state == 'custody_required'
    assert result.intent is None
    assert set(result.unavailable) == PURPOSES
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert f['signed'] == []


@pytest.mark.parametrize('count', [0, 1, 4])
def test_setup_preparation_qualifies_exact_sources_without_signing(package_fixture, count):
    from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

    f = package_fixture
    purposes = sorted(PURPOSES)[:count]
    for purpose in purposes:
        register(f, purpose)
    if P in purposes:
        f['dns'] = 'd' * 64

    def read_preflight():
        snapshot = f['ports']['read_custody']()
        return TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot)

    result = prepare_setup(f, read_preflight)
    assert result.state == ('approval_required' if count == 4 else 'sources_required')
    assert result.intent == draft(f)
    assert set(result.unavailable) == PURPOSES - set(purposes)
    assert result.execution_authorized is False
    assert result.mutation_authorized is False
    assert f['signed'] == []


@pytest.mark.parametrize('fault', ['partial', 'drift', 'flags', 'wrong-prior'])
def test_setup_refuses_inconsistent_preflight_without_signing(package_fixture, fault):
    from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

    f = package_fixture
    snapshot = f['ports']['read_custody']()
    valid = TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot)
    states = {
        'partial': replace(valid, completed=None),
        'flags': replace(valid, enrollment_authorized=True),
        'wrong-prior': replace(valid, prior=PriorCustody((), ())),
        'drift': replace(valid, state='custody_required', completed=None),
    }
    reads = iter([valid, states[fault]]) if fault == 'drift' else None

    with pytest.raises(AutomationPilotDenied):
        prepare_setup(f, lambda: next(reads) if reads else states[fault])
    assert f['signed'] == []


def test_setup_rejects_duplicate_provider_source_identity(package_fixture):
    from scripts.devcontainer.portable_technical_witness_install import TechnicalCustodyPreflight

    f = package_fixture
    for purpose in PURPOSES:
        register(f, purpose)
    f['dns'] = 'd' * 64
    first, second = sorted(PURPOSES)[:2]
    f['provider_sources'][second] = replace(
        f['provider_sources'][second], source_fingerprint=f['provider_sources'][first].source_fingerprint
    )
    snapshot = f['ports']['read_custody']()
    with pytest.raises(AutomationPilotDenied):
        prepare_setup(f, lambda: TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot))
    assert f['signed'] == []


@pytest.mark.parametrize('full_preparation', ['catalog-bound'], indirect=True)
@pytest.mark.parametrize('fault', [None, 'missing', 'stale', 'drift'])
def test_catalog_bound_full_preparation_requires_current_active_generation(full_preparation, monkeypatch, fault):
    from scripts.devcontainer import combined_native_full_preparation as full
    from scripts.devcontainer import combined_native_source_active_selection as active

    f = full_preparation
    ports = f['package_args']
    intent = ports['intent']
    catalog = intent.source_catalog_fingerprint
    record = active.NativeActiveSourceSelection(
        intent.scope,
        catalog,
        None,
        active.initial_enrollment_job_fingerprint(intent.scope, catalog),
        intent.fingerprint,
        ports['expected_fingerprint'],
        'a' * 64,
    )
    reads = []

    def selected(**kwargs):
        reads.append(True)
        if fault == 'missing':
            return None
        if fault == 'stale' or (fault == 'drift' and len(reads) > 1):
            return replace(record, catalog_fingerprint='e' * 64)
        return record

    monkeypatch.setattr(active, 'read_active_source_selection', selected)
    args = dict(
        bound=f['bound'],
        expected_deployment=f['plan'],
        request_fingerprint=f['approval_request'],
        read_deployment=lambda: f['plan'],
        read_projection=lambda: f['projection'],
        read_role_mounts=lambda: f['roles'],
        package_read_ports=ports,
    )
    if fault:
        with pytest.raises(AutomationPilotDenied):
            full.qualify_full_native_preparation(**args)
    else:
        prepared = full.qualify_full_native_preparation(**args)
        assert not prepared.execution_authorized and len(reads) >= 2


def test_public_package_reader_bounds_full_custody_requalification(package_fixture):
    from scripts.devcontainer import combined_native_installation_package as package

    f = package_fixture
    register(f, P)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    result = compose(f, intent)
    wire = package.public_package_wire(result)
    ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    calls = []
    original = ports['read_custody']

    def custody():
        calls.append(True)
        return original()

    ports['read_custody'] = custody
    assert (
        package.qualify_public_package(wire, intent=intent, expected_fingerprint=sha256(wire).hexdigest(), **ports)
        == result
    )
    # Full exact custody/source intent at the package boundaries, not
    # recursively for every nested signature/topology requalification.
    assert 2 <= len(calls) <= 6


def test_public_package_reader_bounds_nested_native_metadata_without_skipping_live_checks(package_fixture):
    from scripts.devcontainer import combined_native_installation_package as package

    f = package_fixture
    register(f, P)
    f['dns'] = 'd' * 64
    intent = draft(f)
    f['approved'] = intent.fingerprint
    result = compose(f, intent)
    wire = package.public_package_wire(result)
    ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    calls = {'pins': 0, 'sources': 0}
    original_pin, original_source = ports['read_native_pin'], ports['read_provider_source']

    def pin(role):
        calls['pins'] += 1
        return original_pin(role)

    def source(purpose):
        calls['sources'] += 1
        return original_source(purpose)

    ports.update(read_native_pin=pin, read_provider_source=source)
    assert (
        package.qualify_public_package(wire, intent=intent, expected_fingerprint=sha256(wire).hexdigest(), **ports)
        == result
    )
    assert calls == {'pins': 40, 'sources': 16}
    # Every full package read starts AND ends with fresh independent native
    # custody/pin/source qualification. A drift at the second boundary refuses.
    calls.update(pins=0, sources=0)

    def changed_pin(role):
        value = pin(role)
        if calls['pins'] > 20 and role == 'appointment':
            return None
        return value

    ports['read_native_pin'] = changed_pin
    with pytest.raises(AutomationPilotDenied):
        package.qualify_public_package(wire, intent=intent, expected_fingerprint=sha256(wire).hexdigest(), **ports)
