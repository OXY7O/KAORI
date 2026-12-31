"""Managed owner renewal journal and exact generation activation qualification."""

from dataclasses import asdict
from datetime import timedelta
from hashlib import sha256

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_source_identity_4800 import source_ports as source_ports
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _envelope

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def owner_job(source_ports, monkeypatch, tmp_path):
    from scripts.devcontainer import combined_native_source_owner_job as job

    f, reader, dirs, expected, payload, ports = source_ports
    purpose = 'dns_resolution'
    owner = f['deployment']
    source = expected[purpose].source
    rows = {p: {'state': 'unavailable'} for p in PURPOSES}
    rows[purpose] = {
        'state': 'registered',
        'public_key': source.pin.public_key.hex(),
        'authority_ref': source.pin.authority_ref,
        'source_fingerprint': source.source_fingerprint,
    }
    body = {
        'schema': reader.CATALOG_SCHEMA,
        'scope': asdict(f['scope']),
        'sources': rows,
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    previous = _envelope(body, owner)
    digest = sha256(previous).hexdigest()
    receipt = _envelope(dict(payload, catalog_fingerprint=digest), f['keys']['provider:' + purpose])
    (dirs[purpose] / reader.FILE).write_bytes(receipt)
    (dirs[purpose] / reader.COMMIT).write_bytes(reader._commit_bytes(receipt))
    journal = tmp_path / 'owner-job'
    journal.mkdir()
    monkeypatch.setattr(job, 'WRITER', journal)
    monkeypatch.setattr(job, 'READER', journal)
    monkeypatch.setattr(job, '_require_mount', lambda *a, **kw: None)
    state = {'approval': None, 'signs': [], 'fail_sign': False, 'owner': owner.public_key().public_bytes_raw()}

    def sign(statement):
        state['signs'].append(statement)
        if state['fail_sign']:
            raise RuntimeError('uncertain native signer result')
        return owner.sign(statement)

    common = dict(
        scope=f['scope'],
        read_scope=ports['read_scope'],
        read_owner_key=lambda: state['owner'],
        read_catalog=lambda: previous,
        read_expected_fingerprint=lambda: digest,
        read_native_pin=ports['read_native_pin'],
        clock=ports['clock'],
        excluded_keys=f['excluded'],
        read_renewal_approval=lambda: state['approval'],
    )
    state['approval'] = job.renewal_selection_fingerprint(
        **{k: v for k, v in common.items() if k not in ('read_renewal_approval', 'read_native_pin')}
    )
    return job, reader, f, dirs, journal, state, common, sign


def test_durable_owner_renewal_is_once_and_resumes_only_committed(owner_job):
    job, _, _, _, journal, state, common, sign = owner_job
    args = dict(**common, expires_at=_END + timedelta(minutes=30), sign_owner=sign)
    first = job.prepare_managed_source_renewal(**args)
    assert first.state == 'prepared' and len(state['signs']) == 1
    recovered = job.prepare_managed_source_renewal(**args)
    assert recovered.wire == first.wire and recovered.successor_fingerprint == first.successor_fingerprint
    assert len(state['signs']) == 1
    assert sorted(p.name for p in journal.iterdir()) == sorted((job.CLAIM, job.SUCCESSOR, job.COMMIT))
    assert first.execution_authorized is first.mutation_authorized is False


def test_uncertain_signature_preserves_claim_and_never_retries(owner_job):
    job, _, _, _, journal, state, common, sign = owner_job
    state['fail_sign'] = True
    args = dict(**common, expires_at=_END + timedelta(minutes=30), sign_owner=sign)
    with pytest.raises(AutomationPilotDenied):
        job.prepare_managed_source_renewal(**args)
    assert [p.name for p in journal.iterdir()] == [job.CLAIM]
    state['fail_sign'] = False
    with pytest.raises(AutomationPilotDenied):
        job.prepare_managed_source_renewal(**args)
    assert len(state['signs']) == 1


def test_no_renewal_approval_no_claim_or_signature(owner_job):
    job, _, _, _, journal, state, common, sign = owner_job
    state['approval'] = None
    with pytest.raises(AutomationPilotDenied):
        job.prepare_managed_source_renewal(**common, expires_at=_END + timedelta(minutes=30), sign_owner=sign)
    assert not state['signs'] and not list(journal.iterdir())


def test_owner_job_mount_is_scope_and_predecessor_bound(owner_job):
    job, _, f, _, _, _, common, _ = owner_job
    prior = common['read_expected_fingerprint']()
    assert job.owner_job_mount(f['scope'], prior, 'writer') != job.owner_job_mount(f['scope'], 'e' * 64, 'writer')
    assert job.owner_job_mount(f['scope'], prior, 'reader').endswith(',readonly')
    with pytest.raises(AutomationPilotDenied):
        job.owner_job_mount(f['scope'], '../bad', 'writer')


@pytest.mark.parametrize('fault', [None, 'approval', 'old-receipt', 'wrong-package-generation', 'unqualified-status'])
def test_activation_requires_successor_cohort_and_exact_installed_package(owner_job, monkeypatch, fault):
    import json

    from test_combined_native_installation_package_4800 import compose, draft

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    job, reader, f, dirs, journal, state, common, sign = owner_job
    prepared = job.prepare_managed_source_renewal(**common, expires_at=_END + timedelta(minutes=30), sign_owner=sign)
    purpose = 'dns_resolution'
    old_wire = (dirs[purpose] / reader.FILE).read_bytes()
    payload = json.loads(old_wire)['payload']
    receipt = _envelope(
        dict(payload, catalog_fingerprint=prepared.successor_fingerprint), f['keys']['provider:' + purpose]
    )
    (dirs[purpose] / reader.FILE).write_bytes(receipt)
    (dirs[purpose] / reader.COMMIT).write_bytes(reader._commit_bytes(receipt))
    expect = reader.bind_native_source_expectation_catalog(
        scope=f['scope'],
        read_scope=common['read_scope'],
        read_owner_key=common['read_owner_key'],
        read_catalog=lambda: prepared.wire,
        read_expected_fingerprint=lambda: prepared.successor_fingerprint,
        clock=common['clock'],
        excluded_keys=f['excluded'],
    )
    f['ports']['read_provider_source'] = reader.bind_native_provider_source_reader(
        scope=f['scope'],
        read_scope=common['read_scope'],
        read_expectation=expect,
        read_native_pin=common['read_native_pin'],
        clock=common['clock'],
        excluded_keys=(state['owner'], *f['excluded']),
    )
    f['ports']['read_source_catalog_fingerprint'] = lambda: prepared.successor_fingerprint
    intent = draft(f)
    f['approved'] = intent.fingerprint
    installed = compose(f, intent)
    wire = package.public_package_wire(installed)
    package_ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    package_ports.update(intent=intent, expected_fingerprint=sha256(wire).hexdigest())

    def package_read(**kwargs):
        return package.qualify_public_package(wire, **kwargs)

    monkeypatch.setattr(job, 'read_public_package', package_read)
    monkeypatch.setattr(delivery, 'read_public_package', package_read)

    def roles():
        return dict(installed.topology.roles)

    raw = delivery.prepare_native_setup_status(package_read_ports=package_ports, read_role_mounts=roles)
    if fault == 'unqualified-status':
        raw = canonical_statement(dict(json.loads(raw), full_preflight_verified=True))
    monkeypatch.setattr(job, 'read_installed_setup_status', lambda **kw: raw)
    if fault == 'old-receipt':
        (dirs[purpose] / reader.FILE).write_bytes(old_wire)
        (dirs[purpose] / reader.COMMIT).write_bytes(reader._commit_bytes(old_wire))
    elif fault == 'wrong-package-generation':
        from dataclasses import replace

        package_ports['intent'] = replace(intent, source_catalog_fingerprint=prepared.predecessor_fingerprint)
    args = dict(
        **common,
        read_successor_approval=lambda: None if fault == 'approval' else prepared.successor_fingerprint,
        package_read_ports=package_ports,
        read_role_mounts=roles,
    )
    if fault:
        with pytest.raises(AutomationPilotDenied):
            job.commit_managed_source_activation(**args)
        assert not (journal / job.ACTIVATION).exists()
    else:
        result = job.commit_managed_source_activation(**args)
        assert result.successor_fingerprint == prepared.successor_fingerprint
        assert result.intent_fingerprint == intent.fingerprint
        assert result.execution_authorized is result.mutation_authorized is False
        assert job.commit_managed_source_activation(**args) == result
        assert (journal / job.ACTIVATION).is_file()
        from scripts.devcontainer import combined_native_source_active_selection as active

        selected = active.NativeActiveSourceSelection(
            f['scope'],
            result.successor_fingerprint,
            result.predecessor_fingerprint,
            result.predecessor_fingerprint,
            result.intent_fingerprint,
            result.package_fingerprint,
            result.status_fingerprint,
        )
        monkeypatch.setattr(active, 'read_active_source_selection', lambda **kw: selected)
        original = job._fd_current
        monkeypatch.setattr(job, '_fd_current', lambda scope, key, role, fd: original(scope, key, 'writer', fd))
        active_wire = active.read_current_active_source_catalog(
            **{k: common[k] for k in ('scope', 'read_scope', 'read_owner_key', 'clock', 'excluded_keys')}
        )
        assert active_wire.wire == prepared.wire and active_wire.selection == selected
    assert len(state['signs']) == 1


@pytest.mark.parametrize('fault', [None, 'already-active', 'approval'])
def test_first_enrollment_requires_explicit_absence_and_approved_signed_catalog(owner_job, fault):
    job, reader, _, dirs, journal, _, common, _ = owner_job
    catalog = common['read_expected_fingerprint']()
    (dirs['dns_resolution'] / reader.FILE).unlink()
    (dirs['dns_resolution'] / reader.COMMIT).unlink()
    args = {k: v for k, v in common.items() if k not in ('read_native_pin', 'read_renewal_approval')}
    args.update(
        read_enrollment_approval=lambda: None if fault == 'approval' else catalog,
        read_active_catalog_fingerprint=lambda: 'a' * 64 if fault == 'already-active' else None,
    )
    if fault:
        with pytest.raises(AutomationPilotDenied):
            job.prepare_managed_source_enrollment(**args)
        assert not list(journal.iterdir())
    else:
        result = job.prepare_managed_source_enrollment(**args)
        assert result.catalog_fingerprint == catalog
        assert result.predecessor_fingerprint is None
        assert result.execution_authorized is result.mutation_authorized is False
        assert sorted(p.name for p in journal.iterdir()) == sorted((job.CLAIM, job.SUCCESSOR, job.COMMIT))
        assert job.prepare_managed_source_enrollment(**args) == result
        assert not (journal / job.ACTIVATION).exists()


@pytest.mark.parametrize('active_drift', [False, True])
def test_initial_activation_selects_only_verified_first_generation(owner_job, monkeypatch, active_drift):
    from test_combined_native_installation_package_4800 import compose, draft

    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import combined_native_setup_status_delivery as delivery

    job, reader, f, _, journal, _, common, _ = owner_job
    catalog = common['read_expected_fingerprint']()
    active = [None]
    args = {k: v for k, v in common.items() if k not in ('read_native_pin', 'read_renewal_approval')}
    args.update(read_enrollment_approval=lambda: catalog, read_active_catalog_fingerprint=lambda: active[0])
    job.prepare_managed_source_enrollment(**args)
    expect = reader.bind_native_source_expectation_catalog(
        scope=f['scope'],
        read_scope=common['read_scope'],
        read_owner_key=common['read_owner_key'],
        read_catalog=common['read_catalog'],
        read_expected_fingerprint=common['read_expected_fingerprint'],
        clock=common['clock'],
        excluded_keys=f['excluded'],
    )
    f['ports']['read_provider_source'] = reader.bind_native_provider_source_reader(
        scope=f['scope'],
        read_scope=common['read_scope'],
        read_expectation=expect,
        read_native_pin=common['read_native_pin'],
        clock=common['clock'],
        excluded_keys=(common['read_owner_key'](), *f['excluded']),
    )
    f['ports']['read_source_catalog_fingerprint'] = lambda: catalog
    intent = draft(f)
    f['approved'] = intent.fingerprint
    installed = compose(f, intent)
    wire = package.public_package_wire(installed)
    package_ports = {k: v for k, v in f['ports'].items() if not k.startswith('sign_')}
    package_ports.update(intent=intent, expected_fingerprint=sha256(wire).hexdigest())

    def read_package(**kwargs):
        return package.qualify_public_package(wire, **kwargs)

    def roles():
        return dict(installed.topology.roles)

    monkeypatch.setattr(job, 'read_public_package', read_package)
    monkeypatch.setattr(delivery, 'read_public_package', read_package)
    raw = delivery.prepare_native_setup_status(package_read_ports=package_ports, read_role_mounts=roles)
    monkeypatch.setattr(job, 'read_installed_setup_status', lambda **kw: raw)
    if active_drift:
        active[0] = '9' * 64
    call = dict(
        **args, read_native_pin=common['read_native_pin'], package_read_ports=package_ports, read_role_mounts=roles
    )
    if active_drift:
        with pytest.raises(AutomationPilotDenied):
            job.commit_managed_source_enrollment_activation(**call)
        assert not (journal / job.ACTIVATION).exists()
    else:
        result = job.commit_managed_source_enrollment_activation(**call)
        assert result.predecessor_fingerprint is None and result.successor_fingerprint == catalog
        assert result.intent_fingerprint == intent.fingerprint
        assert (journal / job.ACTIVATION).is_file()
        assert result.execution_authorized is result.mutation_authorized is False


@pytest.mark.parametrize('fault', [None, 'unapproved', 'changed-active', 'changed-source', 'wrong-signature'])
def test_adopt_presigned_successor_without_second_signature(owner_job, fault, monkeypatch):
    job, reader, f, _, journal, state, common, sign = owner_job
    prior = common['read_expected_fingerprint']()
    end = _END + timedelta(minutes=30)
    body, _ = job._envelope(common['read_catalog'](), 16384)
    body = dict(body, issued_at=_NOW.isoformat(), expires_at=end.isoformat())
    if fault == 'changed-source':
        body['sources']['dns_resolution']['source_fingerprint'] = 'c' * 64
    owner = f['deployment'] if fault != 'wrong-signature' else f['keys']['provider:dns_resolution']
    wire = _envelope(body, owner)
    ref = sha256(wire).hexdigest()
    args = dict(
        **common,
        expires_at=end,
        successor_wire=wire,
        read_successor_approval=lambda: None if fault == 'unapproved' else ref,
        read_active_fingerprint=lambda: 'd' * 64 if fault == 'changed-active' else prior,
    )
    if fault:
        with pytest.raises(AutomationPilotDenied):
            job.adopt_signed_managed_source_renewal(**args)
        assert not list(journal.iterdir()) and not state['signs']
        return
    result = job.adopt_signed_managed_source_renewal(**args)
    assert result.wire == wire and result.successor_fingerprint == ref
    # Unit fixture has one mutable temp mount; actual native phase has a separate RO mount.
    original = job._fd_current
    monkeypatch.setattr(job, '_fd_current', lambda scope, key, role, fd: original(scope, key, 'writer', fd))
    assert job.read_adopted_managed_source_renewal(**args) == result
    assert job.adopt_signed_managed_source_renewal(**args) == result
    assert not state['signs']
    # Same expiry, different approved wire cannot replace a committed generation.
    other = _envelope(dict(body, issued_at=(_NOW + timedelta(seconds=1)).isoformat()), f['deployment'])
    with pytest.raises(AutomationPilotDenied):
        job.adopt_signed_managed_source_renewal(
            **dict(args, successor_wire=other, read_successor_approval=lambda: sha256(other).hexdigest())
        )
    assert job.read_adopted_managed_source_renewal(**args) == result
