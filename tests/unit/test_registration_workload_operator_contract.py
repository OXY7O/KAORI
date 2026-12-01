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
