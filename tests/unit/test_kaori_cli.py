"""Host CLI argument and fail-closed boundary contracts without Docker."""

import hashlib
import json
import subprocess
from pathlib import Path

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
    assert all(
        name in help_result.stdout
        for name in ('install', 'resume', 'status', 'doctor', 'logs', 'backup', 'restore', 'upgrade')
    )
    version = cli('--version')
    assert version.returncode == 0
    assert version.stdout.strip() == (ROOT / 'VERSION').read_text().strip()


@pytest.mark.parametrize(
    'args',
    [
        ('upgrade',),
        ('restore',),
        ('install', '--project', 'kaori-dev'),
        ('install', '--project'),
        ('status', '--port', '5500'),
        ('status', '--unknown'),
        ('install', '--project', 'kaori-dev-fresh-example'),
    ],
)
def test_invalid_or_noninteractive_install_fails_closed(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_status_bypasses_writer_lock_and_doctor_uses_guarded_readiness():
    source = (ROOT / 'kaori').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    status = source.split('if [[ "$command_name" = status ]]; then', 1)[1].split('if [[ "$command_name" = doctor', 1)[0]
    assert 'inspect_target()' in source
    assert 'life inspect' not in source
    assert 'ps -a' in source.split('inspect_target() {', 1)[1].split('}', 1)[0]
    assert 'inspect_target' in status
    assert 'exit 0' in status
    assert 'flock' not in status
    assert source.index('life doctor') < source.index('flock -n 7')
    assert 'flock -n 8' in lifecycle
    doctor_lock = lifecycle.split('if [[ "$action" = doctor ]]; then', 1)[1].split('else', 1)[0]
    assert 'flock -sn 9' in doctor_lock
    doctor = lifecycle.split('  doctor)\n', 1)[1].split('  bootstrap)', 1)[0]
    assert 'curl --noproxy "*" --fail --silent --show-error --max-time 10' in doctor
    assert '"http://127.0.0.1:$port/health/ready"' in doctor
    assert 'CREDENTIAL_DURABILITY=NOT_ADMITTED' in doctor


def test_presentation_plain_output_has_no_ansi_or_unicode(monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    script = ROOT / 'scripts/devcontainer/cli-presentation.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            'set -eu; source "$1"; cli_banner Setup; cli_stage 2 5 Vault; cli_status PASS Ready; cli_field Provider OpenBao',
            'test',
            str(script),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert '\x1b' not in result.stdout
    assert result.stdout.isascii()
    assert '[#>---] 2/5 - Vault' in result.stdout
    assert '[Completed] Ready' in result.stdout


def test_presentation_preserves_technical_evidence_on_redirected_stdout(monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    script = ROOT / 'scripts/devcontainer/cli-presentation.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            'set -eu; source "$1"; cli_evidence "Health verified" "HTTP_READINESS=PASS"; KAORI_TECHNICAL_OUTPUT=1 cli_status PASS Ready',
            'test',
            str(script),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == ['HTTP_READINESS=PASS', '  [PASS] Ready']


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
    assert init.index('existing lifecycle cannot initialize a provider') < init.index('initialize_native_provider')


def test_provider_status_retry_is_read_only_and_bounded():
    source = (ROOT / 'kaori').read_text()
    observe = source.split('observe_native() {', 1)[1].split('# Retired commands fail', 1)[0]
    assert 'attempt<=15' in observe
    assert 'bao status -format=json' in observe
    assert 'native operator' not in observe
    assert 'native TLS/status unavailable' in observe


def test_existing_handoff_does_not_request_first_login_again():
    source = (ROOT / 'kaori').read_text()
    handoff = source.split('cli_banner "Application handoff"', 1)[1]
    assert 'if [[ "$existing_install" = false ]]; then' in handoff
    assert 'Existing administrator and application state preserved' in handoff


@pytest.mark.parametrize(
    'args',
    [
        ('logs',),
        ('logs', '--service', 'unknown'),
        ('logs', '--service', '--all'),
        ('logs', '--service', 'db', '--service', 'redis'),
        ('logs', '--service', 'db', '--tail', '0'),
        ('logs', '--service', 'db', '--tail', '1001'),
        ('logs', '--service', 'db', '--tail', '-1'),
        ('logs', '--service', 'db', '--tail', '010'),
        ('logs', '--service', 'db'),
        ('status', '--service', 'db'),
        ('status', '--tail', '100'),
    ],
)
def test_logs_argument_and_private_terminal_guards(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_logs_use_only_scoped_compose_without_writer_lock():
    source = (ROOT / 'kaori').read_text()
    logs = source.split('if [[ "$command_name" = logs ]]; then', 1)[1].split(
        'if [[ "$command_name" = status ]]; then', 1
    )[0]
    assert 'logs --tail "$log_tail" "$log_service"' in logs
    assert 'native target identity unavailable' in logs
    assert 'private interactive terminal' in logs
    assert 'do not share raw logs' in logs
    assert 'Foreground Flask output remains in its original terminal' in logs
    assert 'flock' not in logs
    assert 'life ' not in logs


@pytest.mark.parametrize(
    'args',
    [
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
    ],
)
def test_backup_restore_argument_and_private_terminal_guards(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_backup_restore_wiring_uses_existing_guarded_lifecycle():
    source = (ROOT / 'kaori').read_text()
    backup = source.split('if [[ "$command_name" = backup ]]; then', 1)[1].split(
        'if [[ "$command_name" = restore ]]; then', 1
    )[0]
    assert 'life native-checkpoint' in backup
    assert 'latest-checkpoint' in backup
    assert 'verify recoverability through a separate restore' in backup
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


@pytest.mark.parametrize(
    'args',
    [
        ('upgrade', '--project', 'kaori-dev-fresh-example'),
        ('upgrade', '--to', 'a' * 40),
        ('upgrade', '--project', 'kaori-dev-fresh-example', '--to', 'main'),
        ('upgrade', '--project', 'kaori-dev-fresh-example', '--to', 'a' * 40),
        ('status', '--to', 'a' * 40),
    ],
)
def test_upgrade_requires_exact_target_and_private_terminal(args):
    result = cli(*args)
    assert result.returncode != 0
    assert 'ABORT' in result.stderr


def test_partial_recovery_and_upgrade_do_not_replay_writes():
    source = (ROOT / 'kaori').read_text()
    assert 'life native-stop-failed-recovery' in source
    assert 'life native-stop-failed-upgrade' in source
    assert 'pending upgrade or recovery; inspect or stop target, never resume partial mutation' in source


def test_config_inspection_is_read_only_and_explicit():
    help_result = cli('config', '--help')
    assert help_result.returncode == 0
    assert 'show|validate|diff' in help_result.stdout
    for args in (('config', 'apply'), ('config', 'show'), ('config', 'validate', '--project', 'kaori-dev')):
        result = cli(*args)
        assert result.returncode != 0
        assert 'ABORT' in result.stderr
    script = read_config_inspection_source()
    assert 'REPORT_STORAGE_STATUS_CACHE_SECONDS' in script
    assert '(( $1 <= 300 ))' in script
    assert 'unsupported ENV additions or removals' in script
    assert 'unsupported ENV change' in script
    assert 'duplicate ENV assignment' in script
    assert 'custom host override outside the supported default profile' in script
    assert 'baseline already enrolled; never overwrite it to hide drift' in script
    assert 'ln -- "$temporary" "$receipt"' in script
    assert 'printenv "$key"' in script
    assert 'checkout differs from installed source' in script
    assert 'configuration mutation requires a private interactive terminal' in script
    assert 'config-$operation' in script
    assert 'docker_local compose' not in script
    assert 'source "$root/.env"' not in script


def read_config_inspection_source():
    return (ROOT / 'scripts/devcontainer/configuration.sh').read_text()


@pytest.fixture
def config_profile(tmp_path, monkeypatch):
    """Minimal isolated Git/ENV fixture; no Docker or real credentials."""
    root = tmp_path / 'source'
    scripts = root / 'scripts/devcontainer'
    scripts.mkdir(parents=True)
    for name in ('configuration.sh', 'fresh-common.sh', 'cli-presentation.sh'):
        (scripts / name).write_text((ROOT / 'scripts/devcontainer' / name).read_text())
    (root / '.env.example').write_text(
        'KAORI_PUBLIC_BASE_URL=http://localhost:5000\nREPORT_STORAGE_STATUS_CACHE_SECONDS=15\n'
        'AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false\n'
    )
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    subprocess.run(['git', '-C', str(root), 'add', '.'], check=True)
    subprocess.run(
        [
            'git',
            '-C',
            str(root),
            '-c',
            'user.name=Test',
            '-c',
            'user.email=test@example.invalid',
            'commit',
            '-qm',
            'fixture',
        ],
        check=True,
    )
    sha = subprocess.check_output(['git', '-C', str(root), 'rev-parse', 'HEAD'], text=True).strip()
    project = 'kaori-dev-fresh-config-test'
    home = tmp_path / 'home'
    state = home / '.kaori-dev/fresh' / project
    state.mkdir(mode=0o700, parents=True)
    for name, value in {
        'checkout': str(root),
        'install-mode': 'native',
        'installed-source': sha,
        'cluster-id': '00000000-0000-0000-0000-000000000001',
        'web-port': '5500',
    }.items():
        receipt = state / name
        receipt.write_text(value + '\n')
        receipt.chmod(0o600)
    env = root / '.env'
    env.write_text(
        'KAORI_DEV_RUNTIME_MODE=openbao\n'
        'KAORI_PUBLIC_BASE_URL=http://localhost:5500\nREPORT_STORAGE_STATUS_CACHE_SECONDS=30\n'
        'AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false\n'
        'FLASK_OPENBAO_VERSION=1\nINTEGRATION_OPENBAO_VERSION=1\n'
        'RESOLVER_OPENBAO_VERSION=1\nDATABASE_OPENBAO_VERSION=1\nREDIS_OPENBAO_VERSION=1\n'
    )
    env.chmod(0o600)
    override = root / 'secrets/devcontainer/compose.host-overrides.yml'
    override.parent.mkdir(parents=True)
    override.write_text('services: {}\n')
    override.chmod(0o600)
    monkeypatch.setenv('HOME', str(home))

    def validate():
        return subprocess.run(
            ['bash', str(scripts / 'configuration.sh'), 'validate', '--project', project],
            capture_output=True,
            text=True,
            check=False,
        )

    return env, override, state, validate


def test_default_native_config_profile_validation(config_profile):
    _, _, state, validate = config_profile
    result = validate()
    assert result.returncode == 0, result.stderr
    assert 'CONFIG_PROFILE_VALIDATION=PASS' in result.stdout
    assert 'Candidate: 30' in result.stdout
    assert not (state / 'config-baseline').exists()


@pytest.mark.parametrize(
    'old,new',
    [
        ('AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false', 'AUTH_BREAK_GLASS_RECOVERY_ALLOWED=true'),
        ('FLASK_OPENBAO_VERSION=1', 'FLASK_OPENBAO_VERSION=2'),
        ('REPORT_STORAGE_STATUS_CACHE_SECONDS=30', 'REPORT_STORAGE_STATUS_CACHE_SECONDS=301'),
        (
            'REPORT_STORAGE_STATUS_CACHE_SECONDS=30',
            'REPORT_STORAGE_STATUS_CACHE_SECONDS=30\nSECRET_KEY=private-test-value',
        ),
        (
            'REPORT_STORAGE_STATUS_CACHE_SECONDS=30',
            'REPORT_STORAGE_STATUS_CACHE_SECONDS=30\nREPORT_STORAGE_STATUS_CACHE_SECONDS=31',
        ),
        ('AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false', 'export AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false'),
        ('AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false', 'AUTH_BREAK_GLASS_RECOVERY_ALLOWED=false\nAPP_ENV=development'),
    ],
)
def test_config_profile_refuses_unsupported_changes(config_profile, old, new):
    env, _, _, validate = config_profile
    env.write_text(env.read_text().replace(old, new))
    result = validate()
    assert result.returncode != 0
    assert 'ABORT' in result.stderr
    assert 'private-test-value' not in result.stdout + result.stderr


def test_config_profile_refuses_untrusted_target_receipt(config_profile):
    _, _, state, validate = config_profile
    (state / 'checkout').chmod(0o644)
    result = validate()
    assert result.returncode != 0
    assert 'invalid native target receipt: checkout' in result.stderr
    assert 'CONFIG_PROFILE_VALIDATION=PASS' not in result.stdout


def test_config_profile_refuses_custom_override(config_profile):
    _, override, _, validate = config_profile
    override.write_text('services:\n  workspace: {}\n')
    result = validate()
    assert result.returncode != 0
    assert 'custom host override' in result.stderr


def test_configuration_transaction_uses_guarded_existing_lifecycle():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    transaction = lifecycle.split('  config-apply|config-rollback)', 1)[1].split('  native-checkpoint)', 1)[0]
    assert 'require_same_source' in transaction
    assert 'verify-baseline' in transaction
    assert 'config-pending' in transaction
    assert transaction.index('ln -- "$temporary" "$pending"') < transaction.index('stop beat')
    assert transaction.index('CONFIG_WORKER_DRAIN=PASS') < transaction.index('stop "${app_services[@]}"')
    assert 'verify-candidate' in transaction
    assert 'infrastructure_ids' in transaction
    assert transaction.index('verify-candidate') < transaction.index('mv -T -- "$temporary" "$state/config-baseline"')
    assert transaction.index('config-last-transition') < transaction.index('rm -- "$pending"')
    assert 'rm -- "$pending"' in transaction
    assert 'stop redis db' not in transaction
    assert 'operator init' not in transaction
    assert 'db-bootstrap' not in transaction
    assert 'partial worker availability' in transaction
    assert 'pending configuration transaction' in lifecycle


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


def test_retired_registration_recovery_fails_closed_before_target_access():
    denial = 'legacy registration command retired; native identity recovery requires qualification (#5968)'
    for args in (('registration-recover',), ('registration-recover', '--project', 'kaori-dev-fresh-example')):
        result = cli(*args)
        assert result.returncode != 0
        assert 'ABORT' in result.stderr
        assert denial in result.stderr
    result = subprocess.run(
        [
            'bash',
            str(ROOT / 'scripts/devcontainer/lifecycle.sh'),
            'rotate-registration',
            'kaori-dev-fresh-example',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert 'ABORT' in result.stderr
    assert denial in result.stderr


def test_primary_migrate_help_is_available_without_docker():
    result = cli('migrate', '--help')
    assert result.returncode == 0
    assert '--check' in result.stdout
    assert 'primary Development DevContainer' in result.stdout


def test_primary_migrate_rejects_isolated_project_selector():
    result = cli('migrate', '--project', 'kaori-dev-fresh-example')
    assert result.returncode != 0


@pytest.mark.parametrize('case', ['fresh', 'recovery', 'wrong-version', 'mixed-password', 'missing-auth', 'replay'])
def test_local_redis_service_material_delivery(tmp_path, case):
    state = tmp_path / 'target'
    state.mkdir(mode=0o700)
    directory = state / 'redis'
    directory.mkdir(mode=0o700)
    startup = state / 'startup'
    startup.mkdir(mode=0o700)
    env = directory / 'redis.env'
    env.touch(mode=0o600)
    password = 'r' * 64
    selector = 'fresh' if case in ('fresh', 'replay') else '3'
    if selector != 'fresh':
        material = {'schema': 'kaori.secrets.kv2.redis_client_connections.v1'}
        for key, index in {
            'REDIS_URL': 0,
            'CELERY_BROKER_URL': 1,
            'RATELIMIT_STORAGE_URI': 2,
            'CELERY_RESULT_BACKEND': 3,
        }.items():
            material[key] = f'redis://:{password}@redis:6379/{index}'
        if case == 'mixed-password':
            material['CELERY_BROKER_URL'] = 'redis://:' + 's' * 64 + '@redis:6379/1'
        if case == 'missing-auth':
            material['REDIS_URL'] = 'redis://redis:6379/0'
        envelope = startup / 'redis-clients.json'
        envelope.write_text(json.dumps({'version': 2 if case == 'wrong-version' else 3, 'material': material}))
        envelope.chmod(0o600)
    if case == 'replay':
        env.write_text('already-delivered')

    result = subprocess.run(
        [
            'bash',
            '-c',
            'set -euo pipefail; source "$1"; state="$2"; docker_local() { :; }; prepare_local_redis "$3"',
            'test',
            str(ROOT / 'scripts/devcontainer/fresh-common.sh'),
            str(state),
            selector,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if case not in ('fresh', 'recovery'):
        assert result.returncode != 0
        assert not (directory / 'users.acl').exists()
        assert password not in result.stdout + result.stderr
        return
    assert result.returncode == 0, result.stderr
    delivered = env.read_text().removeprefix('REDIS_PASSWORD=').strip()
    assert len(delivered) == 64
    if case == 'recovery':
        assert delivered == password
    assert (directory / 'users.acl').read_text() == (
        'user default on #' + hashlib.sha256(delivered.encode()).hexdigest() + ' ~* &* +@all\n'
    )
    assert env.stat().st_mode & 0o777 == 0o600
    assert (directory / 'users.acl').stat().st_mode & 0o777 == 0o600
    assert delivered not in result.stdout + result.stderr
