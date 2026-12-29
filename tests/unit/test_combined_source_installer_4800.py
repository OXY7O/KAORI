"""Public combined source installation must not touch private material."""
import pytest

from scripts.devcontainer import portable_docker as d
from scripts.devcontainer import portable_combined_source_setup as s

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
IMAGE = 'sha256:' + 'b' * 64
WORKER = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'c'*64
CHECKOUT = '/home/dev/KAORI'


def test_public_readback_has_only_read_only_source_and_code():
    clone = s.clone_command(PROJECT, WORKER)
    readback = s.readback_command(PROJECT, CHECKOUT, IMAGE)
    assert clone[clone.index('--network')+1] == 'bridge'
    assert readback[readback.index('--network')+1] == 'none'
    assert d._COMBINED_REVIEW_REVISION in clone[-1]
    assert 'https://github.com/OXY7O/kaori-operations.git' in clone[-1]
    assert any(f'source={PROJECT}-remote-combined-technical-source,' in arg for arg in clone)
    assert all('readonly' in arg for i,arg in enumerate(readback) if i and readback[i-1]=='--mount')
    assert not any('docker.sock' in arg or 'issuer-authority' in arg for arg in clone+readback)
    assert 'credential.helper=' in clone[-1]
    assert not any('credential' in arg for arg in clone[:-1]+readback)
    assert 'read_combined_review_source' in readback[-1]
    assert 'execution_authorized' in readback[-1] and 'mutation_authorized' in readback[-1]


def test_refuse_foreign_or_unpinned_commands():
    with pytest.raises(ValueError):
        s.clone_command('foreign', WORKER)
    with pytest.raises(ValueError):
        s.clone_command(PROJECT, 'worker:latest')
    with pytest.raises(ValueError):
        s.readback_command(PROJECT, CHECKOUT, 'workspace:latest')


def test_install_public_volume_refuses_preexisting_unmarked_volume(monkeypatch):
    monkeypatch.setattr(s, '_docker', lambda *args: PROJECT+'-remote-combined-technical-source')
    called=[]
    monkeypatch.setattr(s, '_run', lambda *args, **kwargs: called.append(args))
    with pytest.raises(ValueError):
        s.install_public_volume(PROJECT, CHECKOUT, IMAGE, WORKER, lambda:None)
    assert not called


def test_install_qualifies_after_clone_before_publish(monkeypatch):
    calls=[]
    name=PROJECT+'-remote-combined-technical-source'
    def docker(*args):
        calls.append(args)
        return name if args[:2]==('volume','create') else ''
    def run(args, **kwargs):
        calls.append(args)
        return 'COMBINED_SOURCE_RO_READBACK=PASS' if 'read_combined_review_source' in args[-1] else ''
    monkeypatch.setattr(s, '_docker', docker)
    monkeypatch.setattr(s, '_run', run)
    s.install_public_volume(PROJECT, CHECKOUT, IMAGE, WORKER, lambda: calls.append('current'))
    assert ('volume','ls','--format','{{.Name}}') in calls
    assert any(args[:2]==('volume','create') for args in calls if isinstance(args,tuple))
    assert 'read_combined_review_source' in calls[-2][-1]
    assert calls[-1]=='current'


def test_combined_source_pin_matches_application():
    from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA
    from app.infrastructure_automation.remote_combined_technical_review_ui import SOURCE_PATH
    assert TECHNICAL_CANDIDATE_SHA == d._COMBINED_REVIEW_REVISION
    assert str(SOURCE_PATH) == d._COMBINED_REVIEW_SOURCE_MOUNT['target']
