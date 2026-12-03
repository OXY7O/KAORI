"""Source contracts for isolated registration operator wiring."""

import fcntl
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_operator_keys_only_in_explicit_job():
    compose = (ROOT / '.devcontainer/compose.fresh-native.yml').read_text()
    before, job = compose.split('  native-registration-workload:', 1)
    assert 'runtime-registration-keys' not in before
    assert 'runtime-registration-state' not in before
    assert 'profiles: [operator-bootstrap]' in job
    assert 'target: /run/kaori/runtime-issuer-identity' in job
    assert 'read_only: true' in job
    assert 'cap_drop: [ALL]' in job
    assert 'docker.sock' not in job
    assert 'restart: "no"' in job


def test_existing_lock_and_no_interactive_cycle():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = script.split('  registration-workload-enroll|registration-workload-cycle|registration-workload-status)', 1)[1].split('  rotate-registration)', 1)[0]
    assert script.index('flock -n 9') < script.index('  registration-workload-enroll|registration-workload-cycle|registration-workload-status)')
    preflight = script.split('registration_operator_preflight() {', 1)[1].split('registration_operator_custody() {', 1)[0]
    assert 'registration_operator_preflight' in action
    assert 'require_same_source' in preflight
    assert 'verify_peer_inactive' in preflight and 'verify_native_ready' in preflight
    assert '--no-build --pull never -T native-registration-workload' in action
    assert 'openss' in action


def test_only_doctor_can_share_with_native_web():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    lock = script.split('exec 9>"$state/lifecycle.lock"', 1)[1].split('compose=(', 1)[0]
    assert 'if [[ "$action" = doctor ]]' in lock
    assert 'registration-workload-cycle' not in lock
    assert 'registration-workload-status' not in lock
    assert 'flock -sn 9' in lock and 'flock -n 9' in lock
    assert script.index('flock -n 8') < script.index('flock -sn 9')
    web = script.split('  web)', 1)[1].split('  config-apply|config-rollback)', 1)[0]
    assert 'registration.active.json' not in web
    assert web.index('require_native_registration_admission') < web.index('flock -s 9') < web.index('flock -u 8')
    action = script.split('  registration-workload-enroll|registration-workload-cycle|registration-workload-status)', 1)[1].split('  rotate-registration)', 1)[0]
    preflight = script.split('registration_operator_preflight() {', 1)[1].split('registration_operator_custody() {', 1)[0]
    assert 'registration_operator_preflight' in action
    assert 'worker-recreate-pending' in preflight
    assert '"$installed_image" = "$candidate_image"' in preflight


def test_existing_cli_exposes_readonly_observation_and_noninteractive_cycle():
    cli = (ROOT / 'kaori').read_text()
    assert 'life registration-workload-status' in cli
    assert 'life registration-workload-cycle' in cli
    assert cli.index('life registration-workload-cycle') < cli.index('installation and lifecycle require a private interactive terminal')
    doctor = cli.split('if [[ "$command_name" = doctor ]]; then', 1)[1].split('installation and lifecycle require a private interactive terminal', 1)[0]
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


def test_early_qualification_is_explicit_and_not_scheduler_default():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    cli = (ROOT / 'kaori').read_text()
    assert 'private qualification terminal required' in script
    assert '--cluster-id "$cluster_id" --qualification-rotate' in script
    assert 'life registration-workload-cycle --qualification-rotate' in cli
    assert 'qualification rotation is registration-cycle-only' in cli


def test_schedule_requires_completed_native_evidence_and_never_forces_rotation():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    schedule = script.split('  registration-workload-schedule)', 1)[1].split('  rotate-registration)', 1)[0]
    assert 'REGISTRATION_ROTATION_EVIDENCE=PASS' in schedule
    assert 'REGISTRATION_LIFETIME=HEALTHY' in schedule
    assert 'systemctl is-active --quiet cron.service' in schedule
    assert 'registration-cycle --project $project' in schedule
    assert '--qualification-rotate' not in schedule
    assert 'crontab changed; no schedule write' in schedule
    assert 'grep -Fvx -- "$entry"' in schedule


def test_resume_and_web_require_native_proxy_admission():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    for action, following in (('resume', 'web'), ('web', 'config-apply|config-rollback')):
        section = script.split(f'  {action})', 1)[1].split(f'  {following})', 1)[0]
        assert section.index('verify_registration') < section.index('require_native_registration_admission')


@pytest.mark.parametrize('method', ['', 'jwt', 'approle', 'native_proxy'])
@pytest.mark.parametrize('receipt', ['absent', 'state', 'keys', 'dangling-state', 'dangling-keys'])
def test_native_registration_admission_rejects_legacy(method, receipt, tmp_path):
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = 'require_native_registration_admission() {' + script.split(
        'require_native_registration_admission() {', 1,
    )[1].split('\n}', 1)[0] + '\n}'
    if receipt != 'absent':
        name = 'runtime-registration-keys' if receipt.endswith('keys') else 'runtime-registration-state'
        path = tmp_path / name
        if receipt.startswith('dangling'):
            path.symlink_to(tmp_path / 'missing')
        else:
            path.mkdir()
    result = subprocess.run([
        'bash', '-c', '''
set -euo pipefail
abort() { printf '%s\\n' "$*" >&2; exit 19; }
state="$1"
registration_result="REGISTRATION_AUTH_METHOD=$2"
''' + helper + '''
require_native_registration_admission
''', 'fixture', str(tmp_path), method,
    ], capture_output=True, text=True, check=False)
    if method == 'native_proxy' and receipt == 'absent':
        assert result.returncode == 0
        assert result.stdout.strip() == 'REGISTRATION_LIFETIME=NATIVE_PROXY'
    else:
        assert result.returncode == 19
        assert result.stdout == ''
        expected = (
            'conflicting legacy registration receipts; review required' if method == 'native_proxy'
            else 'native Proxy registration required for lifecycle admission'
        )
        assert result.stderr.strip() == expected


@pytest.mark.parametrize('held_mode', ['unlocked', 'shared', 'exclusive'])
@pytest.mark.parametrize('action', [
    'doctor', 'registration-workload-cycle', 'registration-workload-status',
    'start', 'stop', 'web', 'upgrade', 'config-apply',
])
def test_doctor_lock_compatibility(held_mode, action, tmp_path):
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    lock = script.split('exec 9>"$state/lifecycle.lock"', 1)[1].split('compose=(', 1)[0]
    path = tmp_path / 'lifecycle.lock'
    with path.open('w') as held:
        if held_mode != 'unlocked':
            fcntl.flock(held, fcntl.LOCK_SH if held_mode == 'shared' else fcntl.LOCK_EX)
        result = subprocess.run([
            'bash', '-c', '''
set -euo pipefail
abort() { printf '%s\\n' "$*" >&2; exit 19; }
action="$1"
exec 9>"$2"
''' + lock, 'fixture', action, str(path),
        ], capture_output=True, text=True, check=False)
    allowed = held_mode == 'unlocked' or (held_mode == 'shared' and action == 'doctor')
    assert result.returncode == (0 if allowed else 19)
    if allowed:
        assert result.stderr == ''
    else:
        assert 'lifecycle action is active' in result.stderr or 'lifecycle command is active' in result.stderr
