"""Native registration admission and retired operator command contracts."""

import fcntl
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_only_doctor_can_share_with_native_web():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    lock_marker = 'if [[ "$action" = doctor ]]; then'
    lock = lock_marker + script.split(lock_marker, 1)[1].split('compose=(', 1)[0]
    assert 'if [[ "$action" = doctor ]]' in lock
    assert 'registration-workload-cycle' not in lock
    assert 'registration-workload-status' not in lock
    assert 'flock -sn 9' in lock and 'flock -n 9' in lock
    assert script.index('flock -n 8') < script.index('flock -sn 9')
    web = script.split('  web|editor)', 1)[1].split('  config-apply|config-rollback)', 1)[0]
    assert 'registration.active.json' not in web
    assert web.index('require_native_registration_admission') < web.index('flock -s 9') < web.index('flock -u 8')


def test_existing_cli_delegates_native_doctor():
    cli = (ROOT / 'kaori').read_text()
    doctor = cli.split('if [[ "$command_name" = doctor ]]; then', 1)[1].split(
        'installation and lifecycle require a private interactive terminal', 1
    )[0]
    assert 'life doctor' in doctor
    assert 'registration-workload' not in doctor
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    diagnostic = script.split('  doctor)\n', 1)[1].split('  bootstrap)\n', 1)[0]
    assert 'require_same_source' in diagnostic
    assert 'existing operator service; reconcile before doctor' in diagnostic
    assert diagnostic.index('verify_registration') < diagnostic.index('require_native_registration_admission')
    assert diagnostic.index('require_native_registration_admission') < diagnostic.index('verify_workers')
    assert diagnostic.index('verify_workers') < diagnostic.index('HTTP_READINESS=PASS')
    assert 'CREDENTIAL_DURABILITY=NOT_ADMITTED' in diagnostic
    assert 'workspace flask' not in diagnostic
    assert 'registration_operator_status' not in diagnostic


def test_resume_and_web_require_native_proxy_admission():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    for action, following in (('resume', 'web|editor'), ('web|editor', 'config-apply|config-rollback')):
        section = script.split(f'  {action})', 1)[1].split(f'  {following})', 1)[0]
        assert section.index('verify_registration') < section.index('require_native_registration_admission')
        if action == 'web|editor':
            assert section.index('require_native_registration_admission') < section.index('if [[ "$action" = editor ]]')


@pytest.mark.parametrize('method', ['', 'jwt', 'approle', 'native_proxy'])
@pytest.mark.parametrize('receipt', ['absent', 'state', 'keys', 'dangling-state', 'dangling-keys'])
def test_native_registration_admission_rejects_legacy(method, receipt, tmp_path):
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = (
        'require_native_registration_admission() {'
        + script.split(
            'require_native_registration_admission() {',
            1,
        )[1].split('\n}', 1)[0]
        + '\n}'
    )
    if receipt != 'absent':
        name = 'runtime-registration-keys' if receipt.endswith('keys') else 'runtime-registration-state'
        path = tmp_path / name
        if receipt.startswith('dangling'):
            path.symlink_to(tmp_path / 'missing')
        else:
            path.mkdir()
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -euo pipefail
abort() { printf '%s\\n' "$*" >&2; exit 19; }
state="$1"
registration_result="REGISTRATION_AUTH_METHOD=$2"
"""
            + helper
            + """
require_native_registration_admission
""",
            'fixture',
            str(tmp_path),
            method,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if method == 'native_proxy' and receipt == 'absent':
        assert result.returncode == 0
        assert result.stdout.strip() == 'REGISTRATION_LIFETIME=NATIVE_PROXY'
    else:
        assert result.returncode == 19
        assert result.stdout == ''
        expected = (
            'conflicting legacy registration receipts; review required'
            if method == 'native_proxy'
            else 'native Proxy registration required for lifecycle admission'
        )
        assert result.stderr.strip() == expected


@pytest.mark.parametrize('held_mode', ['unlocked', 'shared', 'exclusive'])
@pytest.mark.parametrize(
    'action',
    [
        'doctor',
        'registration-workload-cycle',
        'registration-workload-status',
        'start',
        'stop',
        'web',
        'upgrade',
        'config-apply',
    ],
)
def test_doctor_lock_compatibility(held_mode, action, tmp_path):
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    lock_marker = 'if [[ "$action" = doctor ]]; then'
    lock = lock_marker + script.split(lock_marker, 1)[1].split('compose=(', 1)[0]
    path = tmp_path / 'lifecycle.lock'
    with path.open('w') as held:
        if held_mode != 'unlocked':
            fcntl.flock(held, fcntl.LOCK_SH if held_mode == 'shared' else fcntl.LOCK_EX)
        result = subprocess.run(
            [
                'bash',
                '-c',
                """
set -euo pipefail
abort() { printf '%s\\n' "$*" >&2; exit 19; }
action="$1"
exec 9>"$2"
"""
                + lock,
                'fixture',
                action,
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    allowed = held_mode == 'unlocked' or (held_mode == 'shared' and action == 'doctor')
    assert result.returncode == (0 if allowed else 19)
    if allowed:
        assert result.stderr == ''
    else:
        assert 'lifecycle action is active' in result.stderr or 'lifecycle command is active' in result.stderr


@pytest.mark.parametrize(
    'command',
    [
        'registration-enroll',
        'registration-cycle',
        'registration-status',
        'registration-schedule',
        'registration-recover',
    ],
)
@pytest.mark.parametrize('environment', ['development', 'staging', 'production'])
def test_retired_product_registration_commands_fail_before_target(command, environment):
    result = subprocess.run(
        [
            'bash',
            str(ROOT / 'kaori'),
            command,
            '--environment',
            environment,
            '--project',
            'not-a-valid-target',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert 'legacy registration command retired' in result.stderr
    assert result.stdout == ''


@pytest.mark.parametrize(
    'action',
    [
        'rotate-registration',
        'registration-workload-enroll',
        'registration-workload-cycle',
        'registration-workload-status',
        'registration-workload-schedule',
    ],
)
def test_retired_local_lifecycle_commands_fail_before_target(action):
    result = subprocess.run(
        [
            'bash',
            str(ROOT / 'scripts/devcontainer/lifecycle.sh'),
            action,
            'not-a-valid-target',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert 'legacy registration command retired' in result.stderr
    assert result.stdout == ''


def test_retired_local_operator_has_no_compose_or_cron_executor():
    compose = (ROOT / '.devcontainer/compose.fresh-native.yml').read_text()
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert '  native-registration-workload:' not in compose
    assert 'runtime-registration-keys' not in compose
    assert 'runtime-registration-state' not in compose
    assert 'crontab -' not in script
    assert 'registration_operator_preflight()' not in script
    assert 'rotate-internal-openbao-registration' not in script
    assert '  native-registration:' in compose
    assert '  native-registration-proxy:' in compose


def test_retired_registration_commands_absent_from_application_registry():
    commands = (ROOT / 'app/commands/__init__.py').read_text()
    secret_store = (ROOT / 'app/commands/secret_store.py').read_text()
    bootstrap = (ROOT / 'app/integrations/secrets_management/secrets_pki/providers/openbao/bootstrap.py').read_text()
    assert 'registration_workload_candidate' not in commands
    assert 'rotate_internal_openbao_registration' not in commands
    assert "'registration-workload-candidate'" not in secret_store
    assert "'rotate-internal-openbao-registration'" not in secret_store
    assert 'def rotate_registration(' not in bootstrap
    assert 'def _retire_registration_secret(' not in bootstrap
    assert 'def enroll_native_registration_proxy(' in bootstrap
    assert 'def retire_initial_root(' in bootstrap
    assert not (
        ROOT / 'app/integrations/secrets_management/secrets_pki/providers/openbao/runtime_registration_handover.py'
    ).exists()

    assert not (
        ROOT / 'app/integrations/secrets_management/secrets_pki/providers/openbao/runtime_registration_retirement.py'
    ).exists()
    assert (ROOT / 'app/integrations/secrets_management/secrets_pki/providers/openbao/runtime_retirement.py').is_file()


def test_internal_bootstrap_has_no_legacy_issuance_path():
    commands = (ROOT / 'app/commands/__init__.py').read_text()
    bootstrap = (ROOT / 'app/integrations/secrets_management/secrets_pki/providers/openbao/bootstrap.py').read_text()
    apply = bootstrap.split('def apply_bootstrap(', 1)[1].split('def enroll_runtime_readers(', 1)[0]
    assert 'register_internal_openbao' not in commands
    assert 'if not native_proxy:' in apply
    assert 'register_native_proxy(values)' in apply
    assert 'generate_private_key' not in apply
    assert '/secret-id' not in apply
    assert 'register_connection(' not in apply


def test_internal_registration_reader_has_no_custom_jwt_executor():
    provider = ROOT / 'app/integrations/secrets_management/secrets_pki/providers/openbao'
    identity = (provider / 'runtime_workload_identity.py').read_text()
    service = (provider / 'service.py').read_text()
    assert 'def registration_workload_enrollment(' not in identity
    assert 'def acquire_registration_token(' not in identity
    assert 'acquire_registration_token' not in service
    assert 'client_type = ExternalOpenBaoClient' in service
