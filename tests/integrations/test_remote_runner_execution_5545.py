"""Prelaunch and output boundaries for the native Runner driver (#5545)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.infrastructure_automation import remote_runner_execution as service
from app.infrastructure_automation.remote_runner_settings import remote_runner_settings
from app.infrastructure_automation.source import AutomationPilotDenied


@pytest.fixture
def candidate(monkeypatch):
    calls = []
    config = SimpleNamespace(**remote_runner_settings())
    runner = SimpleNamespace(config=config, status='successful', rc=0)
    runner.run = lambda: calls.append('run')

    def init(**kwargs):
        calls.append(kwargs)
        return runner

    monkeypatch.setattr(service.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(service, 'version', lambda name: {'ansible-core': '2.19.15', 'ansible-runner': '2.4.3'}[name])
    monkeypatch.setattr(service, 'import_module', lambda name: SimpleNamespace(init_runner=init))
    return runner, calls


def _run(on_event=lambda event: True):
    return service._run_prepared_native(
        root=Path('/fixture'),
        project=Path('/fixture/project'),
        inventory=Path('/fixture/inventory'),
        playbook='local.yml',
        limit='kaori_remote_pilot',
        on_event=on_event,
        cancel=lambda: False,
    )


def test_prelaunch_config_and_event_suppression(candidate):
    _, calls = candidate
    events = []
    result = _run(lambda event: events.append(event) or True)
    assert result == service.NativeRunnerOutcome('successful', 0)
    kwargs = calls[0]
    assert kwargs['suppress_env_files'] is True
    assert kwargs['quiet'] is True
    assert 'envvars' not in kwargs
    assert kwargs['event_handler']({'event': 'fixture'}) is False
    assert events == [{'event': 'fixture'}]
    assert calls[1:] == ['run']


@pytest.mark.parametrize('key,value', [('suppress_output_file', False), ('job_timeout', 0), ('idle_timeout', 30.0)])
def test_mismatch_denies_before_run(candidate, key, value):
    runner, calls = candidate
    setattr(runner.config, key, value)
    with pytest.raises(AutomationPilotDenied):
        _run()
    assert len(calls) == 1


@pytest.mark.parametrize('status,rc', [('running', 0), ('successful', True), ('failed', None)])
def test_nonterminal_or_invalid_result_denied(candidate, status, rc):
    runner, _ = candidate
    runner.status, runner.rc = status, rc
    with pytest.raises(AutomationPilotDenied):
        _run()


def test_supervisor_rejects_root_before_invoking_runner(monkeypatch):
    monkeypatch.setattr(service.os, 'geteuid', lambda: 0)
    calls = []
    with pytest.raises(AutomationPilotDenied):
        service._run_supervised_native(lambda: calls.append('run'))
    assert not calls


def test_supervisor_rejects_existing_children_before_invoking_runner(monkeypatch):
    monkeypatch.setattr(service.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(service.signal, 'getsignal', lambda signum: service.signal.SIG_DFL)
    monkeypatch.setattr(service, '_owned_children', lambda: [123])
    calls = []
    with pytest.raises(AutomationPilotDenied):
        service._run_supervised_native(lambda: calls.append('run'))
    assert not calls


def test_supervised_facts_denies_incomplete_native_success(monkeypatch):
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget

    targets = tuple(
        RemoteFactsTarget(f'kaori-{index}', f'00000000-0000-4000-8000-{index:012d}', role)
        for index, role in enumerate(('control_plane', 'worker', 'worker'), start=1)
    )
    monkeypatch.setattr(service, '_run_supervised_native', lambda run: run())
    monkeypatch.setattr(service, '_run_prepared_native', lambda **kwargs: service.NativeRunnerOutcome('successful', 0))
    with pytest.raises(AutomationPilotDenied):
        service._collect_supervised_native_facts(
            root=Path('/fixture'),
            project=Path('/fixture/project'),
            inventory=Path('/fixture/inventory'),
            targets=targets,
        )
