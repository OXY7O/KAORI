"""Fixed public dispatch/phase qualification; no native root or signer mutation."""

import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_native_five_key_review_4800 import _ports
from test_native_vmware_authority_key_4800 import selection as selection
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture

from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_review as cohort
from scripts.devcontainer import native_vmware_authority_key as authority
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority


@pytest.fixture
def dispatch_case(selection):
    transport, args, state = selection
    p = args['plan']
    ports = _ports(selection)
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=p.scope.cluster,
        expires_at=p.expires_at.isoformat(),
    )
    result = cohort.prepare_current_five_key_offer(
        scope=p.scope,
        read_scope=lambda: p.scope,
        read_source=lambda: p.source,
        read_deployment=lambda: deployment,
        read_deployment_owner=lambda: p.deployment_owner,
        read_assets=ports['read_assets'],
        read_binding=ports['read_binding'],
        clock=ports['clock'],
        issued_at=p.issued_at,
        expires_at=p.expires_at,
    )
    decision = dict(
        scope=asdict(p.scope),
        offer_fingerprint=sha256(result.offer_wire).hexdigest(),
        intent_fingerprint=result.intent.fingerprint,
        independent_owner_ref=result.intent.authority_plan.independent_owner_ref,
        owner_decision='7' * 64,
        checker_decision='8' * 64,
        **{f: False for f in offer.FLAGS},
    )
    expected = dict(
        scope=p.scope,
        owner_pin=p.deployment_owner,
        offer_fingerprint=decision['offer_fingerprint'],
        lifecycle_ref='d' * 64,
    )
    return transport, result, decision, expected, ports, state


@pytest.mark.parametrize(
    'fault', ['none', 'root-field', 'source-drift', 'binding-drift', 'actor-replay', 'lifecycle', 'foreign', 'expiry']
)
def test_exact_public_dispatch_packet_and_no_native_authority(dispatch_case, fault):
    from scripts.devcontainer import native_five_key_dispatch_protocol as dispatch

    transport, result, decision, expected, ports, state = dispatch_case
    raw = dispatch.build_dispatch_packet(
        result, decision, lifecycle_ref=expected['lifecycle_ref'], now=ports['clock']()
    )
    body = json.loads(raw)
    if fault == 'root-field':
        body['root_token'] = 'fixture-forbidden'
    elif fault == 'source-drift':
        body['network_source']['evidence_ref'] = '0' * 64
    elif fault == 'binding-drift':
        intent = json.loads(bytes.fromhex(body['intent_wire']))
        intent['bindings'][0]['binding']['implementation_fingerprint'] = '0' * 64
        body['intent_wire'] = cohort.canonical(intent).hex()
    elif fault == 'actor-replay':
        body['approval']['checker_decision'] = body['approval']['owner_decision']
    elif fault == 'lifecycle':
        body['lifecycle_ref'] = '0' * 64
    elif fault == 'foreign':
        expected = dict(expected, offer_fingerprint='0' * 64)
    elif fault == 'expiry':
        state['now'] = result.intent.authority_plan.expires_at
    if fault == 'none':
        decoded = dispatch.qualify_dispatch_packet(raw, now=ports['clock'](), **expected)
        assert decoded.prepared == result
        assert decoded.approval_wire == cohort.canonical(decision)
        assert decoded.fingerprint == sha256(raw).hexdigest()
        assert decoded.packet == raw
        assert not any(body[f] for f in offer.FLAGS)
    else:
        with pytest.raises(ValueError):
            dispatch.qualify_dispatch_packet(cohort.canonical(body), now=ports['clock'](), **expected)
    assert not transport.writes


@pytest.mark.parametrize(
    'fault',
    ['none', 'unexpected', 'wrong-payload', 'wrong-native-ref', 'stale-dispatch', 'wrong-lifecycle', 'phase-order'],
)
def test_phase_qualification_accepts_only_exact_current_native_key_plans(dispatch_case, fault):
    from scripts.devcontainer import native_five_key_dispatch_protocol as dispatch
    from scripts.devcontainer import native_provider_key_bootstrap as native_provider
    from scripts.devcontainer import native_provider_key_plan as pure_provider

    transport, result, decision, expected, ports, _ = dispatch_case
    raw = dispatch.build_dispatch_packet(
        result, decision, lifecycle_ref=expected['lifecycle_ref'], now=ports['clock']()
    )
    observed = [raw]
    native_read = [None]
    lifecycle = [expected['lifecycle_ref']]
    p = result.intent.authority_plan
    begin = cohort.canonical(authority.authority_key_approval_payload(p))
    params = dict(
        packet=raw,
        read_current_dispatch=lambda: observed[0],
        read_native_authority=lambda: native_read[0],
        read_lifecycle_ref=lambda: lifecycle[0],
        clock=ports['clock'],
        **expected,
    )
    assert dispatch.qualify_dispatch_phase(phase='authority', payload=begin, **params) == begin
    ref = sha256(
        cohort.canonical(dict(cluster=p.scope.cluster, mount=p.mount, key=authority.KEY, version=1))
    ).hexdigest()
    actual = NetworkPolicyAuthority(sha256(b'fixture authority public').digest(), ref, p.source.source_fingerprint)
    native_read[0] = actual
    rows = {(purpose, asset): binding for purpose, asset, binding in result.intent.bindings}
    pure = pure_provider.prepare_provider_key_batch(
        scope=p.scope,
        assets=result.intent.assets,
        read_scope=lambda: p.scope,
        read_assets=lambda: result.intent.assets,
        read_owner_key=lambda: p.deployment_owner,
        read_binding=lambda purpose, asset: rows[purpose, asset],
        read_network_authority=lambda: actual,
        clock=ports['clock'],
        issued_at=p.issued_at,
        expires_at=p.expires_at,
    )
    assert native_provider.prepare_provider_key_batch is pure_provider.prepare_provider_key_batch
    expected_phase = cohort.canonical(native_provider.provider_key_approval_payload(pure))
    phase = 'provider'
    if fault == 'unexpected':
        phase = 'sign-arbitrary'
    elif fault == 'wrong-payload':
        changed = json.loads(expected_phase)
        changed['plan_fingerprint'] = '0' * 64
        expected_phase = cohort.canonical(changed)
    elif fault == 'wrong-native-ref':
        native_read[0] = replace(actual, authority_ref='0' * 64)
    elif fault == 'stale-dispatch':
        observed[0] = b'{}'
    elif fault == 'wrong-lifecycle':
        lifecycle[0] = '0' * 64
    elif fault == 'phase-order':
        phase, expected_phase = 'authority', begin
    if fault == 'none':
        assert dispatch.qualify_dispatch_phase(phase=phase, payload=expected_phase, **params) == expected_phase
    else:
        with pytest.raises(ValueError):
            dispatch.qualify_dispatch_phase(phase=phase, payload=expected_phase, **params)
    assert not transport.writes


def test_public_dispatch_planning_imports_without_app_runtime():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    code = """
import importlib.abc,sys
class NoApp(importlib.abc.MetaPathFinder):
    def find_spec(self,fullname,path=None,target=None):
        if fullname == 'app' or fullname.startswith('app.'):
            raise ImportError('App unavailable on installer host')
sys.meta_path.insert(0,NoApp())
sys.path.insert(0,sys.argv[1])
from scripts.devcontainer.native_five_key_dispatch_protocol import qualify_dispatch_phase,qualify_dispatch_packet
from scripts.devcontainer.native_provider_key_plan import prepare_provider_key_batch
assert callable(qualify_dispatch_phase) and callable(qualify_dispatch_packet) and callable(prepare_provider_key_batch)
"""
    result = subprocess.run([sys.executable, '-B', '-c', code, str(root)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    'fault',
    [
        'none',
        'unapproved',
        'authority-drift',
        'provider-false',
        'uncertain-signature',
        'phase-claim-drift',
        'post-sign-drift',
        'phase-receipt-drift',
        'lifecycle-proof',
    ],
)
def test_fixed_host_signer_session_one_shot_and_no_generic_signature(dispatch_case, monkeypatch, tmp_path, fault):
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import managed_issuer_host_controller as issuer
    from scripts.devcontainer import managed_native_five_key_dispatch as managed
    from scripts.devcontainer import native_five_key_dispatch_protocol as dispatch
    from scripts.devcontainer import native_provider_key_plan as provider

    transport, original, _, expected, ports, state = dispatch_case
    p = original.intent.authority_plan
    fixture_owner = Ed25519PrivateKey.generate()
    pin = fixture_owner.public_key().public_bytes_raw()
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=p.scope.cluster,
        expires_at=p.expires_at.isoformat(),
    )
    result = cohort.prepare_current_five_key_offer(
        scope=p.scope,
        read_scope=lambda: p.scope,
        read_source=lambda: p.source,
        read_deployment=lambda: deployment,
        read_deployment_owner=lambda: pin,
        read_assets=ports['read_assets'],
        read_binding=ports['read_binding'],
        clock=ports['clock'],
        issued_at=p.issued_at,
        expires_at=p.expires_at,
    )
    plan = result.intent.authority_plan
    ref = sha256(result.offer_wire).hexdigest()
    decision = dict(
        scope=asdict(p.scope),
        offer_fingerprint=ref,
        intent_fingerprint=result.intent.fingerprint,
        independent_owner_ref=plan.independent_owner_ref,
        owner_decision='7' * 64,
        checker_decision='8' * 64,
        **{f: False for f in offer.FLAGS},
    )
    lifecycle_ref = expected['lifecycle_ref']
    packet = dispatch.build_dispatch_packet(result, decision, lifecycle_ref=lifecycle_ref, now=ports['clock']())
    permit = SimpleNamespace(
        project=p.scope.project,
        cluster_id=p.scope.cluster,
        source_sha=p.scope.source,
        workspace_image=p.scope.image,
        connection_id=p.scope.connection_id,
        expires_at=p.expires_at,
        deployment_ref='a' * 64,
        source_owner_id=12,
        checker_id=13,
    )
    tmp_path.chmod(0o700)
    public = tmp_path / 'root.pub'
    public.write_text(pin.hex() + '\n')
    public.chmod(0o600)
    binding = object()
    host = SimpleNamespace(pin=pin, permit=permit, directory=tmp_path, runtime=lambda: binding)
    monkeypatch.setattr(issuer, 'read_controller_permit', lambda *a, **kw: permit)
    monkeypatch.setattr(issuer, 'controller_activation_ready', lambda *a, **kw: True)
    current_review = [(result.offer_wire, decision) if fault != 'unapproved' else None]
    native_authority = [None]
    lifecycle = [lifecycle_ref]
    signed = []
    current_packet = [packet]
    if fault in ('phase-claim-drift', 'phase-receipt-drift'):
        original_create = managed.journal._create

        def create(fd, name, raw):
            original_create(fd, name, raw)
            if (fault == 'phase-claim-drift' and name.endswith('.authority.pending')) or (
                fault == 'phase-receipt-drift' and name.endswith('.authority.signature')
            ):
                current_packet[0] = b'{}'

        monkeypatch.setattr(managed.journal, '_create', create)

    def sign(directory, message, owner):
        assert directory == tmp_path and owner == pin
        signed.append(message)
        if fault == 'uncertain-signature' and len(signed) > 1:
            raise ValueError('fixture interrupted signer')
        signature = fixture_owner.sign(message)
        if fault == 'post-sign-drift' and len(signed) > 1:
            current_packet[0] = b'{}'
        return signature

    monkeypatch.setattr(issuer, 'sign_with_existing_host_key', sign)
    kwargs = dict(
        packet=packet,
        scope=p.scope,
        offer_fingerprint=ref,
        lifecycle_ref=lifecycle_ref,
        read_current_dispatch=lambda: current_packet[0],
        read_current_review=lambda actual: current_review[0] if actual == ref else None,
        read_native_authority=lambda: native_authority[0],
        read_lifecycle_ref=lambda: lifecycle[0],
        clock=ports['clock'],
    )
    if fault == 'unapproved':
        with pytest.raises(ValueError):
            with managed.open_managed_five_key_dispatch(host, **kwargs):
                pass
        assert not signed and not list(tmp_path.glob('native-five-key-host-*'))
        return

    with managed.open_managed_five_key_dispatch(host, **kwargs) as channel:
        from scripts.devcontainer import native_five_key_dispatch_native as native_client

        client = native_client.NativeFiveKeyPublicClient(
            packet=packet,
            scope=p.scope,
            owner_pin=pin,
            offer_fingerprint=ref,
            lifecycle_ref=lifecycle_ref,
            read_owner=channel.read_public_frame,
            read_lifecycle_ref=lambda: lifecycle[0],
            clock=ports['clock'],
        )
        assert client.read_current_intent() == result.intent
        assert client.read_current_review(ref) == (result.offer_wire, decision)
        assert client.read_approval_wire() == channel.approval_wire
        with pytest.raises(ValueError):
            channel.read_public_frame({'op': 'root', 'argument': None})
        with pytest.raises(ValueError):
            channel.read_public_frame({'op': 'review', 'argument': {'ref': ref, 'root': 'forbidden'}})
        batch = json.loads(channel.approval_wire)
        fixture_owner.public_key().verify(bytes.fromhex(batch['signature']), cohort.canonical(batch['payload']))
        assert batch['payload'] == cohort.five_key_approval_payload(result.intent)
        if fault == 'lifecycle-proof':
            # The networked native child has no host Docker socket. Only the
            # exact signed, current private lifecycle proof may replace local
            # lock access; its signature cannot be reused for another packet.
            proof = client.bind_private_lifecycle()
            assert proof.current() == lifecycle_ref
            assert len(signed) == 2
            assert client.bind_private_lifecycle().current() == lifecycle_ref
            assert len(signed) == 2
            native_dir = tmp_path / 'native-journal'
            native_dir.mkdir(mode=0o700)
            (native_dir / 'root.pub').write_text(pin.hex() + '\n')
            (native_dir / 'root.pub').chmod(0o600)
            # A historical execution or uncertain partial scope must fail
            # before the native recovery login or root generation begins.
            for prior in ('_execution_name', '_result_name'):
                prior_dir = tmp_path / prior
                prior_dir.mkdir(mode=0o700)
                (prior_dir / 'root.pub').write_text(pin.hex() + '\n')
                (prior_dir / 'root.pub').chmod(0o600)
                prior_recovery = native_client.NativeFiveKeyRecovery(client, prior_dir)
                marker = prior_dir / getattr(prior_recovery, prior)
                marker.write_bytes(b'{}')
                marker.chmod(0o600)
                with pytest.raises(ValueError):
                    prior_recovery.reserve()
                assert not list(prior_dir.glob('*.recovery.pending'))
            recovery = native_client.NativeFiveKeyRecovery(client, native_dir)
            recovery.reserve()
            recovery.result = b'{}'  # No independently committed native execution result exists.
            with pytest.raises(ValueError):
                recovery._release_retired()
            assert not list(native_dir.glob('*.retired'))
            with pytest.raises(ValueError):
                channel.read_public_frame({'op': 'lifecycle-proof', 'argument': '0' * 64})
            lifecycle[0] = '0' * 64
            with pytest.raises(ValueError):
                proof.current()
            lifecycle[0] = lifecycle_ref
            assert not transport.writes
            return
        first = cohort.canonical(authority.authority_key_approval_payload(plan))
        if fault == 'authority-drift':
            current_review[0] = None
        if fault in (
            'authority-drift',
            'uncertain-signature',
            'phase-claim-drift',
            'post-sign-drift',
            'phase-receipt-drift',
        ):
            with pytest.raises(ValueError):
                channel.sign_phase('authority', first)
            with pytest.raises(ValueError):
                channel.sign_phase('authority', first)
            if fault in ('phase-claim-drift', 'post-sign-drift', 'phase-receipt-drift'):
                assert not list(tmp_path.glob('native-five-key-host-*.authority.verified'))
                assert len(signed) == (1 if fault == 'phase-claim-drift' else 2)
        else:
            signature = client.sign_owner_phase(first)
            fixture_owner.public_key().verify(signature, first)
            authority_ref = sha256(
                cohort.canonical(dict(cluster=p.scope.cluster, mount=plan.mount, key=authority.KEY, version=1))
            ).hexdigest()
            observed = NetworkPolicyAuthority(
                sha256(b'fixture-public-authority').digest(), authority_ref, plan.source.source_fingerprint
            )
            native_authority[0] = observed
            rows = {(purpose, asset): binding for purpose, asset, binding in result.intent.bindings}
            derived = provider.prepare_provider_key_batch(
                scope=p.scope,
                assets=result.intent.assets,
                read_scope=lambda: p.scope,
                read_assets=lambda: result.intent.assets,
                read_owner_key=lambda: pin,
                read_binding=lambda purpose, asset: rows[purpose, asset],
                read_network_authority=lambda: observed,
                clock=ports['clock'],
                issued_at=p.issued_at,
                expires_at=p.expires_at,
            )
            second = cohort.canonical(provider.provider_key_approval_payload(derived))
            if fault == 'provider-false':
                with pytest.raises(ValueError):
                    channel.sign_phase('provider', b'{}')
                assert len(signed) == 2
            else:
                signature = client.sign_owner_phase(second)
                fixture_owner.public_key().verify(signature, second)
                assert len(signed) == 3
                with pytest.raises(ValueError):
                    channel.sign_phase('provider', second)
        assert not transport.writes
    # Even if the UI is again current, no automatic retry can repeat a
    # completed, partial or uncertain native dispatch/signature.
    current_review[0] = (result.offer_wire, decision)
    current_packet[0] = packet
    with pytest.raises(ValueError):
        with managed.open_managed_five_key_dispatch(host, **kwargs):
            pass
    assert len(list(tmp_path.glob('native-five-key-host-*.pending'))) >= 1
