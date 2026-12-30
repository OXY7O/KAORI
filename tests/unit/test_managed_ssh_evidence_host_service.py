"""Installed controller never acts without exact activation and owner request."""

from types import SimpleNamespace

import pytest


def test_absent_installation_does_not_touch_runtime(monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_host_service as host

    monkeypatch.setattr(host, 'read_installation', lambda *a, **kw: None)
    monkeypatch.setattr(host, '_receipt', lambda *_: pytest.fail('No receipt allowed without installation'))
    assert host.installed_cycle(SimpleNamespace(directory=None, pin=None, permit=None)) == 'not-installed'


@pytest.mark.parametrize('variant', ['idle', 'history', 'held'])
def test_cycle_never_signs_without_new_eligible_request(variant, monkeypatch, tmp_path):
    from scripts.devcontainer import managed_ssh_evidence_host_service as host

    service = object.__new__(host.ManagedSSHHostService)
    service.attempts = tmp_path / 'attempts'
    messages = []
    service.runtime = lambda: None
    service.status = lambda observation, status: messages.append(status)
    request = {'cohort_ref': 'a' * 64, 'issuer_ref': 'b' * 64}
    service.observe = lambda: dict(
        request=None if variant == 'idle' else request, publication_ready=variant != 'history', plan_ref='c' * 64
    )
    monkeypatch.setattr(host, 'scope_claimed', lambda *a, **kw: variant == 'held')
    monkeypatch.setattr(host, 'prepare_attempt', lambda **kw: pytest.fail('No new signing attempt allowed'))
    result = service.cycle()
    assert result == ('attention' if variant == 'held' else 'idle')
    assert messages == [result]


def test_service_unit_is_separate_and_has_no_http_listener():
    from scripts.devcontainer import managed_ssh_evidence_host_service as host

    unit = host.service_unit('/home/fixture/Application', '/usr/bin/python3')
    assert 'managed_ssh_evidence_host_service.py --loop' in unit
    assert 'NoNewPrivileges=true' in unit and 'UMask=0077' in unit
    assert 'managed_issuer_host_service.py' not in unit
    with pytest.raises(Exception, match='Managed SSH'):
        host.service_unit('/home/fixture/../private', '/usr/bin/python3')


@pytest.mark.parametrize(
    ('failure', 'stage'),
    [
        ('reservation', 'reserve-preparation'),
        ('spec', 'warm-specifications'),
        ('ready', 'warm-ready-sign-login'),
        ('public-ready', 'warm-ready-public-install'),
        ('reobserve', 'cohort-reobserve'),
    ],
)
def test_failed_preclaim_reports_only_fixed_stage(failure, stage, monkeypatch, tmp_path, capsys):
    from contextlib import contextmanager

    from scripts.devcontainer import managed_ssh_evidence_host_service as host

    service = object.__new__(host.ManagedSSHHostService)
    service.attempts = tmp_path / 'attempts'
    service.runtime = lambda: None
    statuses = []
    service.status = lambda _, status: statuses.append(status)
    request = {'cohort_ref': 'a' * 64, 'issuer_ref': 'b' * 64, 'nonce': 'd' * 64}
    observation = dict(request=request, publication_ready=True, plan_ref='c' * 64)
    count = 0

    def observe():
        nonlocal count
        count += 1
        if failure == 'reobserve' and count == 2:
            raise ValueError('SECRET-EXCEPTION-TEXT')
        return observation

    def refuse():
        raise ValueError('SECRET-EXCEPTION-TEXT')

    service.observe = observe
    service.warm_specs = refuse if failure == 'spec' else lambda: {'native': None}
    service.warm_public_specs = lambda: {'public': None}
    monkeypatch.setattr(host, 'scope_claimed', lambda *a, **kw: False)
    monkeypatch.setattr(
        host, 'reserve_preparation', lambda *a, **kw: refuse() if failure == 'reservation' else 'reserved'
    )
    monkeypatch.setattr(host, 'claim', lambda *a, **kw: pytest.fail('No attempt may be claimed'))

    @contextmanager
    def warm(_specs, *, timeout, report=None):
        if failure == 'ready' and 'native' in _specs or failure == 'public-ready' and 'public' in _specs:
            if report is not None:
                report('warm-ready-public-install' if failure == 'public-ready' else 'warm-ready-sign-login')
            refuse()
        yield {}

    monkeypatch.setattr(host, 'warm_jobs', warm)
    assert service.cycle() == 'attention'
    assert statuses == ['preparing', 'attention']
    out = capsys.readouterr().out
    assert 'MANAGED_SSH_STAGE_REFUSED=' + stage in out
    assert 'SECRET-EXCEPTION-TEXT' not in out


def test_diagnostic_output_failure_cannot_skip_attempt_failure_retirement(monkeypatch, tmp_path):
    from contextlib import contextmanager

    from scripts.devcontainer import managed_ssh_evidence_host_service as host

    service = object.__new__(host.ManagedSSHHostService)
    service.attempts = tmp_path / 'attempts'
    service.runtime = lambda: None
    service.issuer = SimpleNamespace(
        project='fixture', connection_id=2, source_sha='source', job_image='image', cluster_id='cluster'
    )
    service.installation = SimpleNamespace(raw=b'fixture', identity_pins=())
    service.receipt = SimpleNamespace(name='fixture')
    service.warm_specs = lambda: {}
    service.warm_public_specs = lambda: {}
    service.sign = lambda _: pytest.fail('No real signer allowed')
    request = {'cohort_ref': 'a' * 64, 'issuer_ref': 'b' * 64, 'nonce': 'd' * 64}
    observation = dict(request=request, publication_ready=True, plan_ref='c' * 64)
    service.observe = lambda: observation
    statuses = []
    service.status = lambda _, status: statuses.append(status)
    retired = []

    def refuse(*_args, **_kwargs):
        raise ValueError('fixture refusal')

    @contextmanager
    def warm(*_args, **_kwargs):
        yield {}

    def broken_output(*_args, **_kwargs):
        raise BrokenPipeError('fixture diagnostic sink closed')

    service.produce_warm = refuse
    monkeypatch.setattr(host, 'scope_claimed', lambda *a, **kw: False)
    monkeypatch.setattr(host, 'reserve_preparation', lambda *a, **kw: 'reserved')
    monkeypatch.setattr(host, 'warm_jobs', warm)
    monkeypatch.setattr(host, 'prepare_attempt', lambda **kw: (b'fixture', object()))
    monkeypatch.setattr(host, 'claim', lambda *a, **kw: SimpleNamespace(failed=lambda: retired.append(True)))
    monkeypatch.setattr(host, 'print', broken_output, raising=False)
    assert service.cycle() == 'attention'
    assert retired == [True]
    assert statuses == ['preparing', 'preparing', 'attention']
