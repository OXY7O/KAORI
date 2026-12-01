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
    action = script.split('  registration-workload-enroll|registration-workload-cycle)', 1)[1].split('  rotate-registration)', 1)[0]
    assert script.index('flock -n 9') < script.index('  registration-workload-enroll|registration-workload-cycle)')
    assert 'require_same_source' in action
    assert 'verify_peer_inactive' in action and 'verify_native_ready' in action
    assert '--no-build --pull never -T native-registration-workload' in action
    assert 'openss' in action


def test_registration_cycle_shares_only_with_enrolled_web():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    lock = script.split('exec 9>"$state/lifecycle.lock"', 1)[1].split('compose=(', 1)[0]
    assert 'if [[ "$action" = registration-workload-cycle ]]' in lock
    assert 'flock -sn 9' in lock and 'flock -n 9' in lock
    assert script.index('flock -n 8') < script.index('flock -sn 9')
    web = script.split('  web)', 1)[1].split('  config-apply|config-rollback)', 1)[0]
    assert 'registration.active.json' in web
    assert web.index('flock -s 9') < web.index('flock -u 8')
    action = script.split('  registration-workload-enroll|registration-workload-cycle)', 1)[1].split('  rotate-registration)', 1)[0]
    assert 'worker-recreate-pending' in action
    assert '"$installed_image" = "$candidate_image"' in action
