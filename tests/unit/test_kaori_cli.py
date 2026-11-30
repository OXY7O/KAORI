"""Host CLI argument and fail-closed boundary contracts without Docker."""
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]


def cli(*args):
    return subprocess.run(['bash', str(ROOT / 'kaori'), *args], capture_output=True, text=True, check=False)


def test_shell_syntax():
    result = subprocess.run(['bash', '-n', str(ROOT / 'kaori')], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_help_and_version_do_not_require_docker():
    help_result = cli('--help')
    assert help_result.returncode == 0
    assert all(name in help_result.stdout for name in ('install', 'resume', 'status', 'doctor', 'logs', 'backup', 'restore', 'upgrade'))
    version = cli('--version')
    assert version.returncode == 0
    assert version.stdout.strip() == (ROOT / 'VERSION').read_text().strip()


@pytest.mark.parametrize('args', [
    ('upgrade',), ('restore',), ('install', '--project', 'kaori-dev'),
    ('install', '--project'), ('status', '--port', '5500'), ('status', '--unknown'),
    ('install', '--project', 'kaori-dev-fresh-example'),
])
def test_invalid_or_noninteractive_install_fails_closed(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_read_only_diagnostics_do_not_take_lifecycle_writer_lock():
    source = (ROOT / 'kaori').read_text()
    assert 'inspect_target()' in source
    assert 'life inspect' not in source
    assert 'ps -a' in source
    assert '--noproxy "*" ' in source


def test_presentation_plain_output_has_no_ansi_or_unicode(monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    script = ROOT / 'scripts/devcontainer/cli-presentation.sh'
    result = subprocess.run(
        ['bash', '-c', 'set -eu; source "$1"; cli_banner Setup; cli_stage 2 5 Vault; cli_status PASS Ready; cli_field Provider OpenBao', 'test', str(script)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert '\x1b' not in result.stdout
    assert result.stdout.isascii()
    assert '[#>---] 2/5 - Vault' in result.stdout
    assert '[PASS] Ready' in result.stdout


def test_lifecycle_commands_reuse_target_guard():
    script = (ROOT / 'kaori').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'life stop' in script
    assert 'life start' in script
    assert 'lifecycle requires a completed native installation' in script
    stop = lifecycle.split('  stop)\n', 1)[1].split('  start)', 1)[0]
    assert 'stop_writers' in stop
    assert 'stop redis db' in stop
    assert 'down' not in stop.replace('shutdown', '')
    assert 'flock -u 8' in lifecycle


def test_existing_lifecycle_never_initializes_provider():
    source = (ROOT / 'kaori').read_text()
    init = source.split('if [[ "$native_initialized" = false ]]; then', 1)[1].split('for ((attempt=0;', 1)[0]
    assert 'existing lifecycle cannot initialize a provider' in init
    assert '! -e "$state/cluster-id"' in init
    assert '! -e "$state/native-schema-ready"' in init
    assert init.index('existing lifecycle cannot initialize a provider') < init.index('native operator init')


def test_provider_status_retry_is_read_only_and_bounded():
    source = (ROOT / 'kaori').read_text()
    observe = source.split('observe_native() {', 1)[1].split('verify_workers() {', 1)[0]
    assert 'attempt<=15' in observe
    assert 'bao status -format=json' in observe
    assert 'native operator' not in observe
    assert 'native TLS/status unavailable' in observe


def test_existing_handoff_does_not_request_first_login_again():
    source = (ROOT / 'kaori').read_text()
    handoff = source.split('cli_banner "Application handoff"', 1)[1]
    assert 'if [[ "$existing_install" = false ]]; then' in handoff
    assert 'Existing administrator and application state preserved' in handoff


@pytest.mark.parametrize('args', [
    ('logs',), ('logs', '--service', 'unknown'),
    ('logs', '--service', '--all'), ('logs', '--service', 'db', '--service', 'redis'),
    ('logs', '--service', 'db', '--tail', '0'),
    ('logs', '--service', 'db', '--tail', '1001'),
    ('logs', '--service', 'db', '--tail', '-1'),
    ('logs', '--service', 'db', '--tail', '010'),
    ('logs', '--service', 'db'), ('status', '--service', 'db'),
    ('status', '--tail', '100'),
])
def test_logs_argument_and_private_terminal_guards(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_logs_use_only_scoped_compose_without_writer_lock():
    source = (ROOT / 'kaori').read_text()
    logs = source.split('if [[ "$command_name" = logs ]]; then', 1)[1].split('if [[ "$command_name" = status ]]; then', 1)[0]
    assert 'logs --tail "$log_tail" "$log_service"' in logs
    assert 'native target identity unavailable' in logs
    assert 'private interactive terminal' in logs
    assert 'do not share raw logs' in logs
    assert 'Foreground Flask output remains in its original terminal' in logs
    assert 'flock' not in logs
    assert 'life ' not in logs


@pytest.mark.parametrize('args', [
    ('restore', '--project', 'kaori-dev-fresh-recovery'),
    ('restore', '--port', '5501', '--checkpoint', '/private/checkpoint'),
    ('restore', '--project', 'kaori-dev-fresh-recovery', '--port', '5501'),
    ('restore', '--project', 'kaori-dev-fresh-recovery', '--port', '5000', '--checkpoint', '/private/checkpoint'),
    ('restore', '--project', 'kaori-dev-fresh-recovery', '--port', '5501', '--checkpoint', 'relative'),
    ('restore', '--project', 'kaori-dev-fresh-recovery', '--port', '5501', '--checkpoint', '/private/checkpoint'),
    ('restore', '--project', 'kaori-dev-fresh-recovery', '--port', '5501', '--port', '5502'),
    ('backup', '--checkpoint', '/private/checkpoint'),
    ('backup', '--port', '5501'),
    ('backup',),
])
def test_backup_restore_argument_and_private_terminal_guards(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_backup_restore_wiring_uses_existing_guarded_lifecycle():
    source = (ROOT / 'kaori').read_text()
    backup = source.split('if [[ "$command_name" = backup ]]; then', 1)[1].split('if [[ "$command_name" = restore ]]; then', 1)[0]
    assert 'life native-checkpoint' in backup
    assert 'latest-checkpoint' in backup
    assert 'recoverability still requires local restore UAT' in backup
    restore = source.split('cli_banner "Native independent restore"', 1)[1].split('if [[ "$command_name" = start', 1)[0]
    stages = (
        'life prepare-native-recovery "$port" "$checkpoint_path"',
        'life native-restore-data "$checkpoint_path"',
        'life native-recover-material',
        'life native-admit-recovery',
    )
    assert [restore.index(stage) for stage in stages] == sorted(restore.index(stage) for stage in stages)
    assert 'workers and web not started' in restore
    assert 'life bootstrap' not in restore
    assert 'operator init' not in restore


@pytest.mark.parametrize('args', [
    ('upgrade', '--project', 'kaori-dev-fresh-example'),
    ('upgrade', '--to', 'a' * 40),
    ('upgrade', '--project', 'kaori-dev-fresh-example', '--to', 'main'),
    ('upgrade', '--project', 'kaori-dev-fresh-example', '--to', 'a' * 40),
    ('status', '--to', 'a' * 40),
])
def test_upgrade_requires_exact_target_and_private_terminal(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_partial_recovery_and_upgrade_do_not_replay_writes():
    source = (ROOT / 'kaori').read_text()
    assert 'life native-stop-failed-recovery' in source
    assert 'life native-stop-failed-upgrade' in source
    assert 'pending upgrade or recovery; inspect or stop target, never resume partial mutation' in source


def test_recovery_resume_uses_only_completed_boundaries():
    source = (ROOT / 'kaori').read_text()
    resume = source.split('cli_banner "Native independent recovery continuation"', 1)[1].split(
        'if [[ "$command_name" = start', 1
    )[0]
    assert 'native-material-ready' in resume
    assert '! -e "$state/native-material-attempted"' in resume
    assert 'partial material write or inconsistent receipt' in resume
    assert 'life native-recover-material' in resume
    assert 'life native-admit-recovery' in resume
    assert 'life native-restore-data' not in resume
    assert 'life prepare-native-recovery' not in resume
    assert 'life bootstrap' not in resume
    assert 'workers and web not started' in resume
    guard = source.split('# Resume only after data restore', 1)[1].split(
        'cli_banner "Native independent recovery continuation"', 1
    )[0]
    for receipt in ('native-restore-data-ready', 'native-admission-attempted', 'prepared-source', 'upgrade-pending'):
        assert receipt in guard
    assert '"$project_explicit" = true' in guard
