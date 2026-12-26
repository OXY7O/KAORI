"""Source-only canonical attachment projection: not deployment authority."""

import json
from types import SimpleNamespace

import pytest

from scripts.devcontainer import portable_docker as transport

PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
SOURCE_SHA = 'db4986b20a0049c1b735669fa672c91e264b5376'


def _operator_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    state = tmp_path / PROJECT
    state.mkdir(mode=0o700)
    marker = state / 'worker-review-attachment.json'
    marker.write_text(
        json.dumps({'schema': 'kaori.worker_review_attachment.v1', 'project': PROJECT, 'source_sha': SOURCE_SHA})
    )
    marker.chmod(0o600)
    return marker


def test_optional_attachment_absent_does_not_discover_or_create(tmp_path, monkeypatch):
    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    monkeypatch.setattr(transport.subprocess, 'run', lambda *a, **k: pytest.fail('No Docker call when absent'))
    assert transport.worker_review_attachment_available(PROJECT) is False


def test_fragment_only_fixed_project_volumes_and_review_remains_disabled():
    f = transport.worker_review_attachment_fragment(PROJECT)
    assert set(f['services']) == {'workspace', 'automation-worker'}
    authority, source = f['services']['automation-worker']['volumes']
    assert f['services']['workspace']['volumes'] == [authority]
    assert authority == {
        'type': 'volume',
        'source': 'kaori_worker_authority',
        'target': '/run/kaori/automation-worker-authority',
        'read_only': True,
        'volume': {'nocopy': True},
    }
    assert source == {
        'type': 'volume',
        'source': 'kaori_remote_review_source',
        'target': '/run/kaori/remote-preflight-source',
        'read_only': True,
        'volume': {'nocopy': True},
    }
    assert f['volumes'] == {
        'kaori_worker_authority': {'external': True, 'name': PROJECT + '-automation-worker-authority'},
        'kaori_remote_review_source': {'external': True, 'name': PROJECT + '-remote-review-source'},
    }
    assert f['services']['automation-worker']['environment'] == {
        'KAORI_LOCAL_REMOTE_REVIEW_SOURCE': '/run/kaori/remote-preflight-source',
        'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW': '0',
        'AUTOMATION_EXECUTION_ENABLED': 'false',
    }
    assert 'environment' not in f['services']['workspace']
    with pytest.raises(ValueError):
        transport.worker_review_attachment_fragment('other-project')


@pytest.mark.parametrize(
    'defect', [None, 'marker-mode', 'marker-scope', 'missing', 'foreign', 'driver', 'options', 'label', 'revision']
)
def test_protected_operator_opt_in_and_exact_external_volumes(tmp_path, monkeypatch, defect):
    marker = _operator_marker(tmp_path, monkeypatch)
    if defect == 'marker-mode':
        marker.chmod(0o644)
    elif defect == 'marker-scope':
        data = json.loads(marker.read_text())
        data['project'] = 'other'
        marker.write_text(json.dumps(data))
    entries = {
        PROJECT + '-automation-worker-authority': {
            'Name': PROJECT + '-automation-worker-authority',
            'Driver': 'local',
            'Scope': 'local',
            'Options': None,
            'Labels': {
                'org.kaori.automation-worker-authority.project': PROJECT,
                'org.kaori.automation-worker-authority.purpose': 'independent-review',
            },
        },
        PROJECT + '-remote-review-source': {
            'Name': PROJECT + '-remote-review-source',
            'Driver': 'local',
            'Scope': 'local',
            'Options': None,
            'Labels': {
                'org.kaori.remote-review-source.project': PROJECT,
                'org.kaori.remote-review-source.revision': SOURCE_SHA,
            },
        },
    }
    src = entries[PROJECT + '-remote-review-source']
    if defect == 'foreign':
        src['Name'] = 'foreign'
    elif defect == 'driver':
        src['Driver'] = 'nfs'
    elif defect == 'options':
        src['Options'] = {'device': '/other'}
    elif defect == 'label':
        src['Labels']['org.kaori.remote-review-source.project'] = 'foreign'
    elif defect == 'revision':
        src['Labels']['org.kaori.remote-review-source.revision'] = '0' * 40

    def run(argv, **kwargs):
        assert argv[:3] == ['docker', 'volume', 'inspect']
        name = argv[-1]
        assert name in entries
        if defect == 'missing' and name.endswith('-remote-review-source'):
            return SimpleNamespace(returncode=1, stdout='')
        return SimpleNamespace(returncode=0, stdout=json.dumps([entries[name]]))

    monkeypatch.setattr(transport.subprocess, 'run', run)
    if defect is None:
        assert transport.worker_review_attachment_available(PROJECT) is True
    else:
        with pytest.raises(ValueError):
            transport.worker_review_attachment_available(PROJECT)


def test_worker_review_refresh_respects_authority_attachment_without_recreating_workspace(monkeypatch):
    from scripts.devcontainer import portable_worker_refresh as refresh
    from tests.unit.test_portable_worker_refresh import IMAGE, PIN, PROJECT, metadata

    marker = {'value': True}
    monkeypatch.setattr(refresh, 'worker_review_attachment_available', lambda _: marker['value'])
    monkeypatch.setattr(refresh, 'console_authority_available', lambda _: False)
    data = {s: [metadata(s, candidate=(s == 'automation-worker'))] for s in ('workspace', 'automation-worker')}
    calls = []
    f = transport.worker_review_attachment_fragment(PROJECT)

    def attach(record, service):
        for m in f['services'][service]['volumes']:
            name = f['volumes'][m['source']]['name']
            record['Mounts'].append(
                {'Type': 'volume', 'Name': name, 'Destination': m['target'], 'Driver': 'local', 'RW': False}
            )
            record['HostConfig'].setdefault('Mounts', []).append(
                {
                    'Type': 'volume',
                    'Source': name,
                    'Target': m['target'],
                    'ReadOnly': True,
                    'VolumeOptions': {'NoCopy': True},
                }
            )
        if service == 'automation-worker':
            record['Config']['Env'].extend(
                [
                    'KAORI_LOCAL_REMOTE_REVIEW_SOURCE=/run/kaori/remote-preflight-source',
                    'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW=0',
                ]
            )

    def compose(argv):
        calls.append(argv)
        row = metadata('automation-worker', candidate=True)
        row['Id'] = '1' * 64
        attach(row, 'automation-worker')
        data['automation-worker'] = [row]
        return 0

    kwargs = dict(
        project=PROJECT,
        pin=PIN,
        expected_image=IMAGE,
        inspect=data.__getitem__,
        check_cache=lambda _: None,
        compose_call=compose,
        confirmed_idle=lambda _: True,
    )
    # The approved canonical workspace attachment must happen first.
    with pytest.raises(ValueError):
        refresh.refresh_worker_only(**kwargs)
    assert not calls
    attach(data['workspace'][0], 'workspace')
    assert refresh.refresh_worker_only(**kwargs) is True
    assert len(calls) == 1 and calls[0][-1] == 'automation-worker'
    assert refresh.refresh_worker_only(**kwargs) is False
    # Missing marker with existing authority cannot silently detach it.
    marker['value'] = False
    with pytest.raises(ValueError):
        refresh.refresh_worker_only(**kwargs)
    assert len(calls) == 1
