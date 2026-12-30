from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import managed_technical_custody_once as managed
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
from scripts.devcontainer.portable_technical_witness_install import PriorCustody, TechnicalCustodyPreflight
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES


@pytest.fixture
def setup(tmp_path, monkeypatch):
    scope = NativeWitnessScope(
        'kaori-dev-fresh-vscode-' + 'a' * 16,
        '1e5feb5a-64e7-4487-af47-9a48d63f9eda',
        'b' * 40,
        'sha256:' + 'c' * 64,
        2,
        'd' * 64,
        'sha256:' + 'e' * 64,
    )
    prior = PriorCustody(tuple(str(i) * 64 for i in range(1, 5)), tuple(str(i) * 64 for i in range(5, 9)))
    state = tmp_path / scope.project
    state.mkdir(mode=0o700)
    now = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)
    living = dict(
        scope=scope,
        now=now,
        checkout='/home/fixture/KAORI',
        preflight=TechnicalCustodyPreflight('custody_required', prior, None),
    )
    monkeypatch.setattr(managed, 'PARENT', tmp_path)
    monkeypatch.setattr(managed, '_require_lifecycle_locks', lambda path: None, raising=False)

    def read(project, cluster, source, image, checkout, path):
        assert (project, cluster, source, image) == (scope.project, scope.cluster, scope.source, scope.image)
        assert checkout == living['checkout'] and path == state
        return living['preflight']

    monkeypatch.setattr(managed, 'read_technical_custody_preflight', read)
    ports = managed.ManagedCustodyReadPorts(lambda: living['scope'], lambda: living['checkout'], lambda: living['now'])
    return scope, now, state, living, ports


def intent(setup):
    scope, now, _, _, ports = setup
    return managed.prepare_managed_custody(
        scope=scope, issued_at=now, expires_at=now + timedelta(minutes=15), ports=ports
    )


def test_review_is_exact_read_only_and_redacted(setup):
    value = intent(setup)
    _, _, state, _, _ = setup
    assert value.purposes == TECHNICAL_PURPOSES
    assert len(value.fingerprint) == 64
    assert not list(state.iterdir())
    view = value.presentation()
    assert view['state'] == 'approval_required' and view['required_count'] == 6
    assert view['execution_authorized'] is view['enrollment_authorized'] is False
    assert 'fingerprint' not in str(view) and 'root' not in str(view)


def test_exact_approval_is_reserved_only_once(setup):
    value = intent(setup)
    _, _, state, _, ports = setup
    record = managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)
    path = state / managed.CLAIM
    assert path.read_bytes() == record
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(AutomationPilotDenied):
        managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)
    assert path.read_bytes() == record


@pytest.mark.parametrize(
    'fault', ['wrong-approval', 'expired', 'scope-drift', 'checkout-drift', 'changed-prior', 'partial', 'foreign-dir']
)
def test_refuses_before_reserving(setup, fault):
    value = intent(setup)
    scope, now, state, living, ports = setup
    approval = value.fingerprint
    if fault == 'wrong-approval':
        approval = 'f' * 64
    elif fault == 'expired':
        living['now'] = now + timedelta(minutes=15)
    elif fault == 'scope-drift':
        living['scope'] = replace(scope, connection_id=3)
    elif fault == 'checkout-drift':
        living['checkout'] = '/home/other/KAORI'
    elif fault == 'changed-prior':
        prior = living['preflight'].prior
        living['preflight'] = replace(living['preflight'], prior=replace(prior, roots=prior.roots[:3] + ('f' * 64,)))
    elif fault == 'partial':
        living['preflight'] = replace(living['preflight'], state='qualified')
    elif fault == 'foreign-dir':
        state.chmod(0o755)
    with pytest.raises(AutomationPilotDenied):
        managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: approval)
    assert not (state / managed.CLAIM).exists()


def test_changed_approval_after_claim_preserves_uncertain_state(setup):
    value = intent(setup)
    _, _, state, _, ports = setup
    approvals = iter([value.fingerprint, value.fingerprint, 'f' * 64])
    with pytest.raises(AutomationPilotDenied):
        managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: next(approvals))
    assert (state / managed.CLAIM).is_file()
    with pytest.raises(AutomationPilotDenied):
        managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)


def test_existing_symlink_claim_refuses_without_overwrite(setup):
    value = intent(setup)
    _, _, state, _, ports = setup
    foreign = state / 'foreign'
    foreign.write_text('unchanged')
    (state / managed.CLAIM).symlink_to(foreign)
    with pytest.raises(AutomationPilotDenied):
        managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)
    assert foreign.read_text() == 'unchanged'


def test_refuses_if_canonical_lifecycle_locks_not_held(setup, monkeypatch):
    value = intent(setup)
    _, _, state, _, ports = setup

    def missing(_path):
        raise AutomationPilotDenied('Lifecycle lock missing')

    monkeypatch.setattr(managed, '_require_lifecycle_locks', missing, raising=False)
    with pytest.raises(AutomationPilotDenied):
        managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)
    assert not (state / managed.CLAIM).exists()


def test_concurrent_claims_only_one_reservation(setup):
    from concurrent.futures import ThreadPoolExecutor

    value = intent(setup)
    _, _, state, _, ports = setup

    def submit():
        try:
            return managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)
        except AutomationPilotDenied:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    records = [record for record in results if record is not None]
    assert len(records) == 1
    assert (state / managed.CLAIM).read_bytes() == records[0]


def test_legacy_recovery_refuses_managed_uncertain_claim(setup):
    from scripts.devcontainer.portable_worker_custody_setup import require_legacy_technical_custody_unclaimed

    value = intent(setup)
    _, _, state, _, ports = setup
    require_legacy_technical_custody_unclaimed(state)
    managed.reserve_approved_custody(value, ports=ports, read_approval=lambda: value.fingerprint)
    with pytest.raises(ValueError):
        require_legacy_technical_custody_unclaimed(state)
    assert (state / managed.CLAIM).exists()
