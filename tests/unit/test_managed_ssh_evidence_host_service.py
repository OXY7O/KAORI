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
