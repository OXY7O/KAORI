"""One full native custody readback per protected phase; fast checks never re-enroll."""

from dataclasses import replace

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture

from scripts.devcontainer.technical_custody_public import qualify_public_handoff


@pytest.fixture
def fast(package_fixture, monkeypatch, tmp_path):
    from scripts.devcontainer import portable_technical_witness_install as native

    f = package_fixture
    scope = f['scope']
    snapshot = f['ports']['read_custody']()
    baseline = native.TechnicalCustodyPreflight('qualified', snapshot.prior, snapshot)
    root = tmp_path / scope.project
    root.mkdir()
    (root / native.TECHNICAL_RELATIVE).mkdir(parents=True)
    record = qualify_public_handoff(
        snapshot.intake,
        snapshot.proof,
        project=scope.project,
        cluster=scope.cluster,
        source=snapshot.origin,
        image=scope.image,
        technical=True,
    )
    state = {'prior': snapshot.prior, 'raw': snapshot.intake, 'proof': snapshot.proof}
    monkeypatch.setattr(native, 'PARENT', tmp_path)
    monkeypatch.setattr(native, '_require_preflight_state', lambda *a: None, raising=False)
    monkeypatch.setattr(native, 'prior_custody', lambda *a: state['prior'])
    monkeypatch.setattr(native, '_pair', lambda *a, **kw: (record, state['raw'], state['proof']))
    monkeypatch.setattr(
        native,
        'read_completed_technical',
        lambda *a: (_ for _ in ()).throw(AssertionError('full Docker re-read repeated')),
    )
    return native, scope, baseline, root, state


def test_exact_native_snapshot_public_recheck_is_not_second_native_enrollment(fast):
    native, scope, baseline, root, _ = fast
    assert (
        native.recheck_qualified_technical_custody(
            scope.project,
            scope.cluster,
            scope.source,
            scope.image,
            '/home/fixture/KAORI',
            root,
            baseline,
        )
        == baseline
    )


@pytest.mark.parametrize('fault', ['public', 'prior', 'missing', 'pin-drift'])
def test_fast_recheck_refuses_changed_or_partial_record(fast, fault):
    native, scope, baseline, root, state = fast
    if fault == 'public':
        state['proof'] = b'changed'
    elif fault == 'prior':
        state['prior'] = replace(state['prior'], roots=('f' * 64, *state['prior'].roots[1:]))
    elif fault == 'missing':
        (root / native.TECHNICAL_RELATIVE).rmdir()
    else:
        first, *rest = baseline.completed.pins
        baseline = replace(
            baseline, completed=replace(baseline.completed, pins=((first[0], 'f' * 64, first[2]), *rest))
        )
    with pytest.raises((ValueError, RuntimeError, SystemExit)):
        native.recheck_qualified_technical_custody(
            scope.project,
            scope.cluster,
            scope.source,
            scope.image,
            '/home/fixture/KAORI',
            root,
            baseline,
        )
