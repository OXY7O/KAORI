"""Static deployment-owned full-mode selection never requires a user request."""

from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import full_preparation as full_preparation
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_installation_package_4800 import prepared as prepared
from test_combined_native_installation_package_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END

from app.infrastructure_automation.source import AutomationPilotDenied


def test_prepare_full_selection_uses_existing_installed_package_and_deployment_only(full_preparation):
    from scripts.devcontainer import combined_native_full_selection_install as selection
    from scripts.devcontainer.combined_native_policy_review_install import qualify_native_policy_reader_scope

    f = full_preparation
    f['projection'] = None  # User review/ACK does not have to exist yet.
    args = dict(package_read_ports=f['package_args'], read_role_mounts=lambda: f['roles'])
    policy = qualify_native_policy_reader_scope(**args)
    selected = selection.prepare_full_selection(
        expected_deployment=f['plan'], read_deployment=lambda: f['plan'], **args
    )
    assert selected == selection.full_selection_record(f['plan'], policy, clock=f['ports']['clock'])
    raw = selection.selection_wire(selected)
    assert b'request_fingerprint' not in raw and b'acknowledgement' not in raw
    assert selected.execution_authorized is selected.full_preflight_verified is False
    assert tuple(f['signed']) == f['prequal_signed']
    assert 'readonly' in selection.full_selection_mount(f['package_args']['intent'], 'reader')
    assert 'readonly' not in selection.full_selection_mount(f['package_args']['intent'], 'writer')

    import os

    if os.environ.get('KAORI_QA_SELECTION_PUBLIC_FIXTURE') == '1':
        import json
        from dataclasses import asdict

        from scripts.devcontainer.combined_native_installation_delivery import read_public_package
        from scripts.devcontainer.combined_native_installation_package import public_package_wire

        p = f['package_args']
        issued = read_public_package(**p)
        custody = p['read_custody']()
        public = {
            'scope': asdict(issued.intent.scope),
            'intent': issued.intent.fingerprint,
            'expected_fingerprint': p['expected_fingerprint'],
            'root': issued.intent.deployment_root.hex(),
            'excluded': [v.hex() for v in issued.intent.excluded_keys],
            'issued': issued.intent.issued_at.isoformat(),
            'expires': issued.intent.expires_at.isoformat(),
            'now': p['clock']().isoformat(),
            'origin': custody.origin,
            'intake': custody.intake.hex(),
            'proof': custody.proof.hex(),
            'prior_workloads': custody.prior.workloads,
            'prior_roots': custody.prior.roots,
            'custody_pins': custody.pins,
            'pins': {role: {'key': pin.public_key.hex(), 'ref': pin.authority_ref} for role, pin in issued.intent.pins},
            'sources': {
                x.purpose: {
                    'ref': x.source_fingerprint,
                    'key': x.pin.public_key.hex(),
                    'authority_ref': x.pin.authority_ref,
                }
                for x in issued.intent.sources
            },
            'policy_generation': issued.intent.policy_generation,
            'wire': public_package_wire(issued).hex(),
            'deployment': f['plan'].encode().hex(),
        }
        print('NATIVE_SELECTION_PUBLIC_FIXTURE=' + json.dumps(public, separators=(',', ':')))


@pytest.mark.parametrize('fault', ['deployment', 'approval', 'role', 'provider', 'expired', 'foreign-scope'])
def test_static_selection_refuses_changed_installed_package(full_preparation, fault):
    from scripts.devcontainer import combined_native_full_selection_install as selection

    f = full_preparation
    expected = f['plan']
    plan = expected
    if fault == 'deployment':
        plan = replace(plan, artifact=replace(plan.artifact, controller_image='sha256:' + '0' * 64))
    elif fault == 'approval':
        f['approved'] = None
    elif fault == 'role':
        f['roles']['policy-reader'] = ()
    elif fault == 'provider':
        f['provider_sources'].pop('dns_resolution')
    elif fault == 'expired':
        f['now'] = _END
    elif fault == 'foreign-scope':
        expected = plan = replace(plan, artifact=replace(plan.artifact, connection_id=91))
    with pytest.raises(AutomationPilotDenied):
        selection.prepare_full_selection(
            expected_deployment=expected,
            read_deployment=lambda: plan,
            package_read_ports=f['package_args'],
            read_role_mounts=lambda: f['roles'],
        )
    assert tuple(f['signed']) == f['prequal_signed']
