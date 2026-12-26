"""Source-less deployment packaging and custody contracts; no Docker mutation."""

import importlib.util
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('deployment_bundle', ROOT / 'scripts/setup/deployment_bundle.py')
assert spec and spec.loader
bundle = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundle)


def run(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.DEVNULL).decode().strip()


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / 'repo'
    root.mkdir()
    run(root, 'init')
    run(root, 'config', 'user.name', 'Fixture')
    run(root, 'config', 'user.email', 'fixture@example.invalid')
    for p in bundle.PATHS:
        path = root / p
        if p in ('deploy/env', 'deploy/server', 'scripts/setup'):
            path /= 'fixture.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(p)
    (root / 'app' / 'private-code.py').write_text('not distributed')
    run(root, 'add', '.')
    run(root, 'commit', '-m', 'fixture')
    return root


def test_pack_and_install(checkout, monkeypatch):
    if bundle.os.geteuid() != 0:
        pytest.skip('root-only isolated custody test')
    with tempfile.TemporaryDirectory(dir='/opt', prefix='kaori-test-') as raw:
        base = Path(raw) / 'installers'
        monkeypatch.setattr(bundle, 'INSTALL_ROOT', base)
        payload = bundle.pack(checkout)
        root = bundle.install(payload)
        sha = run(checkout, 'rev-parse', 'HEAD')
        assert bundle.verify(root, sha) == sha
        assert not (root / '.git').exists()
        assert not (root / 'app/private-code.py').exists()
        with pytest.raises(ValueError, match='source mismatch'):
            bundle.verify(root, '0' * 40)
        with pytest.raises(FileExistsError):
            bundle.install(payload)
        target = root / 'VERSION'
        content = target.read_bytes()
        target.write_text('tampered')
        with pytest.raises(ValueError, match='changed'):
            bundle.verify(root, sha)
        target.write_bytes(content)
        (root / 'unexpected').mkdir()
        with pytest.raises(ValueError, match='Unexpected deployment directory'):
            bundle.verify(root, sha)
        (root / 'unexpected').rmdir()
        target.unlink()
        target.symlink_to('/etc/passwd')
        with pytest.raises(ValueError, match='Untrusted deployment file'):
            bundle.verify(root, sha)


def test_build_shell_and_dirty_refusal(checkout, tmp_path):
    output = tmp_path / 'install.sh'
    bundle.build(checkout, output)
    subprocess.run(['bash', '-n', str(output)], check=True)
    result = subprocess.run(['bash', str(output)], input='QUALIFY\n', text=True, capture_output=True)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr
    (checkout / 'VERSION').write_text('dirty')
    with pytest.raises(ValueError, match='clean checkout'):
        bundle.pack(checkout)


@pytest.mark.parametrize(
    ('options', 'prompts'),
    [
        ([], 1),
        (['--qualification'], 0),
        (['--qualification', '--web'], 0),
    ],
)
def test_guided_bundle_launch_requires_no_redundant_staging_confirmation(monkeypatch, options, prompts):
    from types import SimpleNamespace
    from unittest.mock import Mock

    tty = Mock()
    tty.isatty.return_value = True
    fake_root = Path('/opt/kaori/installers') / ('a' * 40)
    stage = Mock(return_value=fake_root)
    install = Mock(return_value=fake_root)
    prompt = Mock(return_value='QUALIFY')
    handoff = Mock()
    monkeypatch.setattr(bundle, 'EMBEDDED_PAYLOAD', 'eA==')
    monkeypatch.setattr(
        bundle,
        'sys',
        SimpleNamespace(argv=['installer', *options], stdin=tty, stdout=tty, stderr=tty, executable='python3'),
    )
    monkeypatch.setattr(bundle.os, 'fdopen', lambda fd: tty)
    monkeypatch.setattr(bundle.os, 'geteuid', lambda: 0)
    monkeypatch.setattr(bundle.os, 'umask', Mock())
    monkeypatch.setattr(bundle, 'stage_for_handoff', stage)
    monkeypatch.setattr(bundle, 'install', install)
    monkeypatch.setattr(bundle, 'ensure_directory', Mock())
    monkeypatch.setattr(bundle.subprocess, 'run', handoff)
    monkeypatch.setattr('builtins.input', prompt)
    bundle.main()
    assert prompt.call_count == prompts
    if options:
        stage.assert_called_once_with(b'x')
        install.assert_not_called()
        handoff.assert_called_once()
        assert ('--web' in handoff.call_args.args[0]) == ('--web' in options)
    else:
        install.assert_called_once_with(b'x')
        stage.assert_not_called()
        handoff.assert_not_called()


def test_path_validation():
    assert not bundle.safe_name('../kaori')
    assert not bundle.safe_name('/kaori')
    assert not bundle.safe_name('deploy/server/../../.env')
    assert not bundle.safe_name('app/private-code.py')
    assert bundle.safe_name('deploy/server/verify.sh')


def test_pinned_release_plan(checkout, monkeypatch):
    if bundle.os.geteuid() != 0:
        pytest.skip('root-only isolated custody test')
    plan = {
        'release': 'v1.2.3-rc.1',
        **{key: f'registry.invalid/{key}@sha256:' + 'a' * 64 for key in bundle.PLAN_KEYS[1:]},
    }
    with tempfile.TemporaryDirectory(dir='/opt', prefix='kaori-test-') as raw:
        monkeypatch.setattr(bundle, 'INSTALL_ROOT', Path(raw) / 'installers')
        root = bundle.install(bundle.pack(checkout, plan))
        assert bundle.plan_lines(root) == [run(checkout, 'rev-parse', 'HEAD'), *(plan[key] for key in bundle.PLAN_KEYS)]
    launcher = checkout.parent / 'kaori-install.sh'
    bundle.build(checkout, launcher, plan)
    import json

    desc = json.loads(subprocess.check_output(['bash', str(launcher), '--describe']))
    assert desc == {
        'purpose': 'isolated-qualification',
        'source': run(checkout, 'rev-parse', 'HEAD'),
        'release_plan': plan,
    }
    plan['image'] = 'registry.invalid/kaori:latest'
    with pytest.raises(ValueError, match='Immutable release'):
        bundle.pack(checkout, plan)


def test_guided_handoff_reuses_only_identical_pinned_bundle(checkout, monkeypatch):
    if bundle.os.geteuid() != 0:
        pytest.skip('root-only isolated custody test')
    plan = {
        'release': 'v1.2.3-rc.1',
        **{key: f'registry.invalid/{key}@sha256:' + 'a' * 64 for key in bundle.PLAN_KEYS[1:]},
    }
    with tempfile.TemporaryDirectory(dir='/opt', prefix='kaori-test-') as raw:
        monkeypatch.setattr(bundle, 'INSTALL_ROOT', Path(raw) / 'installers')
        with pytest.raises(ValueError, match='pinned release plan'):
            bundle.stage_for_handoff(bundle.pack(checkout))
        payload = bundle.pack(checkout, plan)
        root = bundle.stage_for_handoff(payload)
        inode = (root / bundle.MANIFEST).stat().st_ino
        assert bundle.stage_for_handoff(payload) == root
        assert (root / bundle.MANIFEST).stat().st_ino == inode
        original_manifest = (root / bundle.MANIFEST).read_bytes()
        rebuilt = {**plan, 'image': 'registry.invalid/image@sha256:' + 'b' * 64}
        with pytest.raises(bundle.BundleConflict, match='same source') as conflict:
            bundle.stage_for_handoff(bundle.pack(checkout, rebuilt))
        assert 'Preserve the existing bundle and application instances' in str(conflict.value)
        assert (root / bundle.MANIFEST).read_bytes() == original_manifest
        assert (root / bundle.MANIFEST).stat().st_ino == inode
        with pytest.raises(bundle.BundleConflict, match='differs'):
            bundle.stage_for_handoff(bundle.pack(checkout, {**plan, 'release': 'v1.2.3-rc.2'}))
        (root / 'VERSION').write_text('tampered')
        with pytest.raises(ValueError, match='changed'):
            bundle.stage_for_handoff(payload)


def test_embedded_qualification_help_and_noninteractive_refusal(checkout, tmp_path):
    launcher = tmp_path / 'install.sh'
    bundle.build(checkout, launcher)
    help_text = subprocess.check_output(['bash', str(launcher), '--help'], text=True)
    assert '--qualification [--web]' in help_text
    for options in (['--qualification'], ['--qualification', '--web'], ['--web']):
        result = subprocess.run(['bash', str(launcher), *options], input='QUALIFY\n', text=True, capture_output=True)
        assert result.returncode != 0 and 'ABORT' in result.stderr


def test_packaged_shell_scripts_parse():
    tracked = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '-z', '--', *bundle.PATHS])
    paths = [p for p in tracked.decode().split('\0') if p == 'kaori' or p.endswith('.sh')]
    assert 'deploy/server/native-ldap-candidate.sh' in paths
    failures = []
    for path in paths:
        result = subprocess.run(['bash', '-n', str(ROOT / path)], capture_output=True, text=True)
        if result.returncode or result.stderr:
            failures.append(f'{path}: {result.stderr.strip()}')
    assert not failures, '\n'.join(failures)


def test_pack_carries_optional_first_party_worker_digest(checkout):
    import io
    import zipfile

    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64
    plan = {
        'release': 'v0.3.0',
        'image': 'ghcr.io/oxy7o/kaori@sha256:' + 'b' * 64,
        'postgres_image': 'docker.io/library/postgres@sha256:' + 'c' * 64,
        'redis_image': 'docker.io/library/redis@sha256:' + 'd' * 64,
        'provider_image': 'ghcr.io/openbao/openbao@sha256:' + 'e' * 64,
        'automation_worker_image': pin,
    }
    import json

    installer = checkout.parent / 'kaori-install.sh'
    bundle.build(checkout, installer, plan)
    description = json.loads(subprocess.check_output(['bash', installer, '--describe']))
    assert description['release_plan']['automation_worker_image'] == pin

    payload = bundle.pack(checkout, plan)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert bundle.parse_manifest(archive.read(bundle.MANIFEST))['release_plan']['automation_worker_image'] == pin

    for invalid in (
        'ghcr.io/oxy7o/kaori-automation-worker:latest',
        'ghcr.io/other/kaori-automation-worker@sha256:' + 'a' * 64,
    ):
        with pytest.raises(ValueError, match='Immutable first-party automation worker'):
            bundle.pack(checkout, {**plan, 'automation_worker_image': invalid})


def test_preflight_requires_local_repository_digest(monkeypatch):
    import json

    pin = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64
    monkeypatch.setattr(bundle, 'automation_worker_image', lambda root: pin)
    calls = []

    def inspect(args, **kwargs):
        calls.append(args)
        return json.dumps([pin]).encode()

    monkeypatch.setattr(bundle.subprocess, 'check_output', inspect)
    assert bundle.verify_cached_automation_worker(Path('/fixture')) == pin
    assert calls == [['docker', 'image', 'inspect', '--format', '{{json .RepoDigests}}', pin]]
    monkeypatch.setattr(bundle.subprocess, 'check_output', lambda *args, **kwargs: b'[]')
    with pytest.raises(ValueError, match='Automation worker digest not present'):
        bundle.verify_cached_automation_worker(Path('/fixture'))
    monkeypatch.setattr(bundle, 'automation_worker_image', lambda root: None)
    assert bundle.verify_cached_automation_worker(Path('/fixture')) is None
