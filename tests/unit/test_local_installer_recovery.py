"""Fresh local installer must establish independent recovery before serving."""

from pathlib import Path

import yaml

from scripts import openbao_native_recovery as recovery

ROOT = Path(__file__).resolve().parents[2]
TARGET = 'kaori-dev-fresh-vscode-0123456789abcdef'


def test_local_operator_is_restricted_to_authenticated_bootstrap_proofs():
    assert recovery.recovery_target('', TARGET, 'enroll-installer-stdin') == TARGET
    assert recovery.recovery_target('', TARGET, 'verify-install-recovery') == TARGET
    for action in ('enroll', 'verify', 'recover-startup', 'recover-certificates', 'verify-recovery'):
        assert recovery.recovery_target('', TARGET, action) is None
    assert recovery.recovery_target('kaori-app-uat-test', TARGET, 'verify-install-recovery') is None
    assert recovery.recovery_target('', 'kaori-app-cloud', 'verify-install-recovery') is None


def test_local_bootstrap_recovery_brackets_root_retirement_and_precedes_receipt():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    bootstrap = lifecycle.split('  bootstrap)\n', 1)[1].split('completed native bootstrap requires', 1)[0]
    steps = [
        'verify_app',
        'enroll_local_recovery_operator',
        'prove_local_install_recovery',
        'retirement_result=',
        'unset bootstrap_root',
        'ROOT_TOKEN_RETIREMENT=PASS',
        'prove_local_install_recovery',
        '> "$state/installed-source"',
    ]
    offset = 0
    for step in steps:
        offset = bootstrap.index(step, offset) + len(step)


def test_local_recovery_job_mounts_no_app_provider_or_database_credentials():
    path = ROOT / 'scripts/devcontainer/recovery-operator.compose.yml'
    services = yaml.safe_load(path.read_text())['services']
    assert set(services) == {'native-local-recovery-operator'}
    job = services['native-local-recovery-operator']
    assert job['profiles'] == ['local-recovery-bootstrap']
    assert 'env_file' not in job and 'depends_on' not in job
    assert job['read_only'] and job['cap_drop'] == ['ALL']
    assert job['command'] == ['disabled']
    assert job['volumes'][:2] == ['./app:/workspace/kaori/app:ro', './scripts:/workspace/kaori/scripts:ro']
    assert len(job['volumes']) == 3
    provider_ca = job['volumes'][2]
    assert provider_ca['target'] == '/run/kaori/operator-ca.crt'
    assert provider_ca['read_only'] and not provider_ca['bind']['create_host_path']


def test_existing_local_enrollment_requires_proven_recovery_and_private_intake():
    source = (ROOT / 'scripts/devcontainer/local-recovery-bootstrap.sh').read_text()
    enrollment = source.split('enroll_local_inventory_writer_with_recovery() {', 1)[1]
    ordered = (
        'native-local-recovery-verified',
        'local-inventory-enrollment-admission.json',
        'verify_native_ready',
        'workspace image',
        'confirm ',
        'local-inventory-enrollment.pending',
        'recover-inventory-publisher',
        'LOCAL_INVENTORY_PUBLISHER_ENROLLED=PASS',
    )
    at = 0
    for step in ordered:
        at = enrollment.index(step, at) + len(step)
    assert 'operator init' not in enrollment
    assert 'bootstrap_root' not in enrollment
