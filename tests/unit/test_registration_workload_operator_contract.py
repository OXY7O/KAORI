"""Source contracts for isolated registration operator wiring."""

from pathlib import Path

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


def test_registration_cycle_shares_only_with_enrolled_web():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    lock = script.split('exec 9>"$state/lifecycle.lock"', 1)[1].split('compose=(', 1)[0]
    assert 'if [[ "$action" = registration-workload-cycle || "$action" = registration-workload-status ]]' in lock
    assert 'flock -sn 9' in lock and 'flock -n 9' in lock
    assert script.index('flock -n 8') < script.index('flock -sn 9')
    web = script.split('  web)', 1)[1].split('  config-apply|config-rollback)', 1)[0]
    assert 'registration.active.json' in web
    assert web.index('flock -s 9') < web.index('flock -u 8')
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
    assert 'life registration-workload-status' in doctor
    assert 'life registration-workload-cycle' not in doctor
    assert 'CREDENTIAL_DURABILITY=NOT_ADMITTED' in doctor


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


def test_enrolled_resume_and_web_require_current_lifetime():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    gate = script.split('registration_admission_if_enrolled() {', 1)[1].split('confirm() {', 1)[0]
    assert 'REGISTRATION_LIFETIME=HEALTHY' in gate
    for action, following in (('resume', 'web'), ('web', 'config-apply|config-rollback')):
        section = script.split(f'  {action})', 1)[1].split(f'  {following})', 1)[0]
        assert 'registration_admission_if_enrolled' in section
