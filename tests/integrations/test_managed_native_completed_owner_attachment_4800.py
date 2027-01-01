"""Read completed owner review without replaying approval/signing/installation."""

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_setup_job_4800 import phase_session as phase_session
from test_combined_native_source_owner_job_4800 import owner_job as owner_job
from test_combined_native_source_owner_job_4800 import package_fixture as package_fixture
from test_combined_native_source_owner_job_4800 import prepared as prepared
from test_combined_native_source_owner_job_4800 import source_ports as source_ports
from test_combined_native_source_owner_job_4800 import witness_fixture as witness_fixture
from test_combined_native_source_renewal_cycle_4800 import renewal as renewal
from test_managed_native_owner_cycle_4800 import case as case

from scripts.devcontainer import managed_native_owner_host_review as controller
from scripts.devcontainer import managed_native_owner_review_journal as journal


@pytest.mark.parametrize('fault', [None, 'absent', 'pending', 'approval', 'late-approval', 'completion', 'expired'])
def test_read_completed_owner_binds_fresh_approval_and_durable_journal(case, fault):
    host, request, ports, calls, state, approval = case
    now = ports['clock']()
    if fault == 'absent':
        with pytest.raises(ValueError):
            journal.bind_completed_owner_review(
                host.directory, request, read_approval=lambda ref: approval, clock=lambda: now
            )
        assert not (host.directory / journal.DIRECTORY).exists()
        return
    assert controller.advance_managed_owner_review(host, request, **ports) == 'approval_required'
    if fault == 'pending':
        with pytest.raises(ValueError):
            journal.bind_completed_owner_review(
                host.directory, request, read_approval=lambda ref: approval, clock=lambda: now
            )
        assert calls == ['prepare']
        return
    state['approval'] = approval
    assert controller.advance_managed_owner_review(host, request, **ports) == 'completed'
    folder = host.directory / journal.DIRECTORY
    ref = approval['offer_fingerprint']
    before = {x.name: x.read_bytes() for x in folder.iterdir()}
    clock_value = {'now': now}

    def read_approval(fingerprint):
        assert fingerprint == ref
        return state['approval']

    if fault == 'approval':
        state['approval'] = dict(approval, actor_id=999)
    if fault == 'expired':
        from scripts.devcontainer.portable_native_setup_display import _utc

        clock_value['now'] = _utc(approval['expires_at'])
    if fault in ('approval', 'expired'):
        with pytest.raises(ValueError):
            journal.bind_completed_owner_review(
                host.directory, request, read_approval=read_approval, clock=lambda: clock_value['now']
            )
    else:
        review, read_current = journal.bind_completed_owner_review(
            host.directory, request, read_approval=read_approval, clock=lambda: clock_value['now']
        )
        assert review.prepared_request == journal.canonical(request) and read_current() == approval
        if fault == 'late-approval':
            state['approval'] = None
        if fault == 'completion':
            path = folder / (ref + '.completed')
            path.write_bytes(b'foreign')
        if fault:
            with pytest.raises(ValueError):
                read_current()
        else:
            assert read_current() == approval
    if fault != 'completion':
        assert {x.name: x.read_bytes() for x in folder.iterdir()} == before
    assert calls == ['prepare', 'install']


def test_partial_completed_owner_never_starts_full_preparation(case, monkeypatch):
    from scripts.devcontainer import native_full_preparation_transport as transport
    from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
    from scripts.devcontainer.result_live_launcher import LiveResultDeployment

    host, request, ports, calls, state, approval = case
    assert controller.advance_managed_owner_review(host, request, **ports) == 'approval_required'
    state['approval'] = approval
    assert controller.advance_managed_owner_review(host, request, **ports) == 'completed'
    scope = request['scope']
    plan = CombinedDeploymentPlan(
        LiveResultDeployment(
            scope['project'],
            scope['connection_id'],
            scope['source'],
            'sha256:' + '1' * 64,
            '2' * 64,
            'sha256:' + '3' * 64,
        )
    )
    monkeypatch.setattr(
        transport, 'invoke_full_native_preparation_operator', lambda *a, **kw: pytest.fail('unexpected full dispatch')
    )
    with pytest.raises(ValueError):
        controller.prepare_managed_full_attachment(host, request, read_admitted_plan=lambda: plan.encode(), **ports)
    assert calls == ['prepare', 'install']


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'no-plan',
        'approval',
        'package-drift',
        'plan-drift',
        'base-drift',
        'app-approved',
        'app-unapproved',
        'app-partial',
    ],
)
def test_managed_full_connector_uses_only_current_verified_package(full_preparation, monkeypatch, tmp_path, fault):
    import json
    from dataclasses import asdict
    from hashlib import sha256
    from types import SimpleNamespace

    from scripts.devcontainer import combined_native_host_package_signer as signer
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import combined_native_review_offer as offer
    from scripts.devcontainer import combined_native_setup_host_job as setup
    from scripts.devcontainer import native_full_preparation_transport as transport
    from scripts.devcontainer.combined_native_setup_owner_service import NativeSetupOwnerPackageReview

    f = full_preparation
    intent = f['package_args']['intent']
    scope = asdict(intent.scope)
    catalog = b'synthetic fixture catalog (native signing/verification tested separately)'
    catalog_ref = sha256(catalog).hexdigest()
    body = json.loads(package.public_installation_intent_wire(intent))
    body['source_catalog_fingerprint'] = catalog_ref
    intent_wire = journal.canonical(body)
    intent_fp = sha256(intent_wire).hexdigest()
    request = dict(
        scope=scope,
        phase='prepare-package',
        catalog_wire=catalog.hex(),
        catalog_fingerprint=catalog_ref,
        predecessor_fingerprint=None,
        predecessor_wire=None,
        issued_at=intent.issued_at.isoformat(),
        expires_at=intent.expires_at.isoformat(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    deployment = dict(
        deployment_ref='a' * 64,
        deployment_evidence_ref='b' * 64,
        source_owner_id=12,
        checker_id=13,
        cluster_id=scope['cluster'],
        expires_at=intent.expires_at.isoformat(),
    )
    result = dict(
        state='approval_required',
        registered_count=4,
        unavailable_count=0,
        intent_wire=intent_wire.hex(),
        intent_fingerprint=intent_fp,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    offer_wire = offer.build_review_offer(request, result, deployment, now=f['now'])
    review = NativeSetupOwnerPackageReview(journal.canonical(request), intent_wire, intent_fp, 4, 0, offer_wire)
    from dataclasses import replace

    from scripts.devcontainer.native_dns_base_context import build_base_context
    from scripts.devcontainer.native_full_base_context import build_full_base

    target = f['projection'].target
    packet = build_base_context(
        scope=scope,
        deployment=deployment,
        context=replace(target.context, dns_policy_ref=None, dns_requirements=()),
        targets=target.targets,
        expires_at=target.expires_at,
        now=f['now'],
    )
    full_base = build_full_base(packet, inventory_source_revision=target.inventory_source_revision)
    current = {
        'plan': f['plan'].encode(),
        'approval': True,
        'package': b'public verified fixture package',
        'base': full_base,
    }
    expected_digest = sha256(current['package']).hexdigest()
    from datetime import timedelta

    from scripts.devcontainer import native_full_artifact_admission as artifact
    from scripts.devcontainer.combined_result_deployment import decode_combined_plan

    artifact_status = journal.canonical(
        dict(
            schema='kaori.automation.combined_native_setup_status.v1',
            scope=scope,
            intent_fingerprint=intent_fp,
            package_fingerprint=expected_digest,
            installation_fingerprint='3' * 64,
            registry_fingerprint='4' * 64,
            policy_generation=intent.policy_generation,
            registered=sorted(artifact.PURPOSES),
            unavailable=[],
            issued_at=intent.issued_at.isoformat(),
            expires_at=intent.expires_at.isoformat(),
            **{flag: False for flag in artifact.FLAGS},
        )
    )
    artifact_offer = artifact.build_offer(
        plan=f['plan'],
        setup_wire=artifact_status,
        base=full_base,
        issued_at=f['now'],
        expires_at=f['now'] + timedelta(seconds=30),
        now=f['now'],
    )
    artifact_approval = artifact.approval_statement(
        artifact.parse_offer(artifact_offer, now=f['now']),
        offer_fingerprint=sha256(artifact_offer).hexdigest(),
        owner_decision='7' * 64,
        checker_decision='8' * 64,
    )
    calls = []
    ports = setup.ProtectedNativeSetupHostPorts(
        read_scope=lambda: scope,
        read_owner_authorities=lambda: (intent.deployment_root, ()),
        read_native_pin=lambda role: None,
        read_policy_generation=lambda: intent.policy_generation,
        read_catalog_fingerprint=lambda: catalog_ref,
        read_catalog_approval=lambda: catalog_ref,
        read_intent_approval=lambda: None,
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: {},
    )

    class Workspace:
        def __init__(self, *a, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read_deployment(self):
            return deployment

        def read_approval(self, ref):
            return {'fixture': True}

        def read_full_attachment_base_context(self):
            return current['base']

        def read_full_artifact_offer(self):
            if fault == 'app-partial':
                return journal.canonical(dict(json.loads(artifact_offer), purpose='combined-partial'))
            return artifact_offer

        def read_full_artifact_approval(self, ref):
            assert ref == sha256(artifact_offer).hexdigest()
            return None if fault == 'app-unapproved' else artifact_approval

    def approved():
        if not current['approval']:
            raise ValueError('revoked')
        return {'fixture': True}

    monkeypatch.setattr(controller, 'ManagedNativeOwnerWorkspaceRead', Workspace)
    monkeypatch.setattr(journal, 'bind_completed_owner_review', lambda *a, **kw: (review, approved))
    monkeypatch.setattr(controller.owner, '_current_catalog', lambda *a: catalog)

    def read_verified(**kw):
        calls.append('read-package')
        assert kw['read_approval']() == intent_fp and kw['read_intent']() == intent_wire
        return current['package']

    def bind(wire, **kw):
        assert wire == current['package']
        return lambda: sha256(current['package']).hexdigest()

    def invoke(req, *, ports, clock):
        calls.append('prepare')
        assert req['phase'] == 'read-full-attachment' and req['package_fingerprint'] == expected_digest
        assert req['intent_fingerprint'] == intent_fp and req['package_wire'] is None
        assert ports.read_deployment() == f['plan'].encode()
        assert ports.read_intent_approval() == intent_fp
        assert ports.read_full_base_context() == full_base
        if fault == 'package-drift':
            current['package'] = b'changed'
        elif fault == 'plan-drift':
            current['plan'] = None
        elif fault == 'base-drift':
            current['base'] = dict(full_base, inventory_source_revision='1' * 40)
        return {'state': 'attachment_prepared'}

    monkeypatch.setattr(signer, 'read_verified_native_installation_package', read_verified)
    monkeypatch.setattr(signer, 'bind_verified_native_package_fingerprint', bind)
    monkeypatch.setattr(
        signer, 'sign_approved_native_installation_package', lambda **kw: pytest.fail('signing forbidden')
    )
    monkeypatch.setattr(transport, 'invoke_full_native_preparation_operator', invoke)
    monkeypatch.setattr(
        controller,
        'bind_managed_full_artifact_inputs',
        lambda *a, **kw: (
            lambda: decode_combined_plan(current['plan']),
            lambda: artifact_status,
            lambda: current['base'],
        ),
    )
    if fault == 'no-plan':
        current['plan'] = None
    elif fault == 'approval':
        current['approval'] = False

    def perform():
        return controller.prepare_managed_full_attachment(
            SimpleNamespace(directory=tmp_path),
            request,
            ports=ports,
            read_catalog=lambda: catalog,
            read_admitted_plan=None if fault and fault.startswith('app-') else lambda: current['plan'],
            clock=f['ports']['clock'],
        )

    if fault and fault != 'app-approved':
        with pytest.raises(ValueError):
            perform()
    else:
        assert perform() == {'state': 'attachment_prepared'}
    assert calls == (
        []
        if fault == 'no-plan'
        else ['read-package']
        if fault in ('approval', 'app-unapproved', 'app-partial')
        else ['read-package', 'prepare']
    )
