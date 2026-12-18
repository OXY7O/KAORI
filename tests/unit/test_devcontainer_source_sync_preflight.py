import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path('scripts/devcontainer/source-sync-preflight.sh')


@pytest.mark.parametrize(
    ('change', 'expected', 'accepted'),
    [
        ('none', 'INSTALLED_SOURCE', True),
        ('app', 'ORDINARY_REFRESH', True),
        ('approved', 'REVIEWED_TRANSITION', True),
        ('runtime', 'incoming runtime changes are not approved', False),
        ('guard', 'source admission rules changed', False),
        ('dirty', 'tracked changes are present', False),
        ('diverged', 'not a fast-forward', False),
    ],
)
def test_source_sync_preflight_keeps_current_checkout(tmp_path, change, expected, accepted):
    directory = tmp_path / SCRIPT.parent
    directory.mkdir(parents=True)
    for name in (SCRIPT.name, 'fresh-common.sh', 'cli-presentation.sh'):
        shutil.copyfile(ROOT / SCRIPT.parent / name, directory / name)

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=tmp_path, text=True).strip()

    def commit(message):
        git('add', '.')
        git('commit', '-qm', message)
        return git('rev-parse', 'HEAD')

    git('init', '-q')
    git('config', 'user.email', 'fixture@example.invalid')
    git('config', 'user.name', 'Fixture')
    dockerfile = tmp_path / 'Dockerfile'
    dockerfile.write_text('original image\n')
    installed = commit('installed')
    incoming = installed

    if change == 'app':
        app_source = tmp_path / 'app/kubernetes/fixture.py'
        app_source.parent.mkdir(parents=True)
        app_source.write_text('VERSION = 2\n')
        incoming = commit('ordinary refresh')
    if change in {'approved', 'runtime'}:
        dockerfile.write_text('new app image\n')
        incoming = commit('image change')
        if change == 'approved':
            (directory / 'portable-source-transitions.tsv').write_text(f'{installed}\t{incoming}\n')
            incoming = commit('exact reviewed transition')
    if change == 'guard':
        with (directory / 'fresh-common.sh').open('a') as stream:
            stream.write('\n# changed policy implementation\n')
        incoming = commit('guard changed')
    if change == 'diverged':
        dockerfile.write_text('separate source\n')
        incoming = commit('incoming branch')
    git('switch', '--detach', installed)
    if change == 'diverged':
        dockerfile.write_text('local branch change\n')
        commit('local history diverged')
    if change == 'dirty':
        dockerfile.write_text('local edit\n')
    before = git('status', '--porcelain')
    head = git('rev-parse', 'HEAD')
    result = subprocess.run(
        ['bash', str(SCRIPT), installed, incoming], cwd=tmp_path, capture_output=True, text=True, check=False
    )
    assert (result.returncode == 0) is accepted
    assert expected in result.stdout + result.stderr
    assert git('rev-parse', 'HEAD') == head
    assert git('status', '--porcelain') == before
