"""Native server orchestration boundaries."""

import os
import pty
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


@pytest.mark.parametrize(
    ('fresh', 'answer', 'expected'),
    [
        ('true', 'CONFIRM example', 0),
        ('true', 'kaori-app-uat-example', 1),
        ('true', 'CONFIRM other', 1),
        ('false', 'kaori-app-uat-example', 0),
        ('false', 'CONFIRM example', 1),
    ],
)
def test_native_confirmation_is_instance_bound(fresh, answer, expected):
    source = (SERVER / 'native-lifecycle.sh').read_text()
    function = 'confirm() {\n' + source.split('\nconfirm() {\n', 1)[1].split('\n}\n', 1)[0] + '\n}\n'
    script = (
        'set -eu\n'
        'project=kaori-app-uat-example\n'
        f'fresh_install_uat={fresh}\n'
        'fail() { exit 1; }\n' + function + 'confirm "Test confirmation"\n'
    )
    master, slave = pty.openpty()
    try:
        os.write(master, (answer + '\n').encode())
        result = subprocess.run(
            ['bash', '-c', script],
            stdin=slave,
            stdout=slave,
            stderr=subprocess.PIPE,
            check=False,
            timeout=5,
        )
        assert result.returncode == expected
    finally:
        os.close(slave)
        os.close(master)


@pytest.mark.parametrize(
    ('intent', 'authorized', 'answer', 'expected'),
    [
        ('install-intent', 'true', 'incorrect', 0),
        ('install-intent', 'false', 'incorrect', 1),
        ('install-intent', 'false', 'CONFIRM example', 0),
        ('', 'true', 'incorrect', 1),
        ('', 'true', 'CONFIRM example', 0),
    ],
)
def test_delegated_consent_is_limited_to_marked_install_intent(intent, authorized, answer, expected):
    source = (SERVER / 'native-lifecycle.sh').read_text()
    function = 'confirm() {\n' + source.split('\nconfirm() {\n', 1)[1].split('\n}\n', 1)[0] + '\n}\n'
    script = (
        'set -eu\nproject=kaori-app-uat-example\nfresh_install_uat=true\n'
        f'fresh_install_authorized={authorized}\n'
        'fail() { exit 1; }\n' + function + f'confirm "Test" "{intent}"\n'
    )
    master, slave = pty.openpty()
    try:
        os.write(master, (answer + '\n').encode())
        result = subprocess.run(
            ['bash', '-c', script],
            stdin=slave,
            stdout=slave,
            stderr=subprocess.PIPE,
            check=False,
            timeout=5,
        )
        assert result.returncode == expected
    finally:
        os.close(slave)
        os.close(master)


@pytest.mark.parametrize(
    ('action', 'expected'),
    [
        ('--native-install-uat', 'private host administrator authorization required'),
        ('--native-install-cloud', 'private host administrator authorization required'),
        ('--native-external-install-uat', 'private host administrator authorization required'),
        ('--native-stop', 'installation authorization is not valid for this action'),
        ('--native-restore', 'installation authorization is not valid for this action'),
    ],
)
def test_delegated_install_authority_rejects_noninteractive_or_unrelated_action(action, expected):
    args = [action, 'image', 'source', 'release', '--authorized-install-target=kaori-app-uat-example']
    result = subprocess.run(
        ['bash', str(SERVER / 'native-lifecycle.sh'), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode != 0 and expected in result.stderr


def test_native_install_keeps_pending_before_mutation_and_no_active_release():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    install = source.split('\n  --native-install)\n', 1)[1].split('\n  --native-start)\n', 1)[0]
    assert install.index('record "$pending"') < install.index('up -d')
    for token in (
        'native-db-roles',
        'native-storage prepare',
        'initialize_native_provider',
        'native-startup-provision',
        'migrate',
        'db-bootstrap-admin',
        'db-verify',
        'bootstrap-secret-store --apply',
        'verify_all',
    ):
        assert token in install
    assert install.index('verify_all') < install.index('record "$qualified"') < install.index('rm -- "$pending"')
    assert 'active or previous governed release exists' in source
    assert 'docker volume rm' not in source
    assert 'docker compose down' not in source


def test_native_restart_preserves_existing_state_and_reuses_verifier():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    start = source.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert 'require_qualified' in start
    assert 'start postgres redis' in start
    assert 'operator init' not in start
    assert 'up -d' not in start
    assert 'verify_all' in start
    assert '--native-candidate' in (SERVER / 'verify.sh').read_text()
    assert 'native-lifecycle.sh' in (SERVER / 'deploy.sh').read_text()


def test_beat_only_starts_after_worker_and_web_admission():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    install = source.split('\n  --native-install)\n', 1)[1].split('\n  --native-start)\n', 1)[0]
    assert install.index('verify_before_beat') < install.index('up -d --no-deps --pull never beat')
    start = source.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('verify_before_beat') < start.index('start beat')
    assert 'verify_container_identity' in start
    verify = (SERVER / 'verify.sh').read_text()
    assert '--native-before-beat' in verify
    assert 'Beat must remain stopped before worker admission' in verify


def test_report_database_preparation_reuses_locked_checkpoint_and_keeps_fence():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    report = (SERVER / 'native-report-candidate.sh').read_text()
    recovery = (SERVER / 'native-recovery.sh').read_text()
    deploy = (SERVER / 'deploy.sh').read_text()
    preflight = (SERVER / 'native-preflight.sh').read_text()
    assert '--native-report-database-prepare' in deploy
    assert lifecycle.index('flock -n 8') < lifecycle.index(
        '--native-report-database-prepare) prepare_report_database_checkpoint'
    )
    assert 'database S3 cutover not admitted' in preflight
    capture = recovery.split('capture_native_checkpoint() {', 1)[1].split('validate_native_checkpoint() {', 1)[0]
    assert capture.index("confirm 'Capture paired checkpoint") < capture.index(
        'report_database_before_checkpoint_drain'
    )
    assert capture.index('report_database_before_checkpoint_drain') < capture.index('\n  drain\n')
    assert capture.index('\n  drain\n') < capture.index('report_database_after_checkpoint_drain')
    assert capture.index('report_database_after_checkpoint_drain') < capture.index('stop secret-store')
    assert capture.index('stop postgres redis') < capture.index('mv -T -- "$pointer"')
    assert capture.count('if [[ "$action" = --native-report-database-prepare ]]') == 2
    before = report.split('report_database_before_checkpoint_drain() {', 1)[1].split(
        'report_database_after_checkpoint_drain() {',
        1,
    )[0]
    assert 'database-stage' in before
    assert 'web reports-worker maintenance-worker' in before
    assert before.index('initial consumer proof differs') < before.index('invalidate_latest_checkpoint')
    after = report.split('report_database_after_checkpoint_drain() {', 1)[1].split(
        'prepare_report_database_checkpoint() {',
        1,
    )[0]
    assert after.index('assert_no_writers') < after.index('run --rm --no-deps --pull never -T web')
    assert after.count('assert_broker_empty') == 2
    assert 'post-drain candidate proof differs' in after
    prepare = report.split('prepare_report_database_checkpoint() {', 1)[1].split(
        'check_report_database_prepared() {',
        1,
    )[0]
    assert prepare.index('require_qualified') < prepare.index('capture_native_checkpoint')
    assert prepare.index('capture_native_checkpoint') < prepare.index('checkpoint manifest differs')
    assert prepare.index('source must remain stopped') < prepare.index('record "$report_database_receipt"')
    assert 'report_database_revision $report_database_proof $report_database_stage_hash $checkpoint_hash' in prepare
    assert 'existing database preparation' in prepare and 'do not replay' in prepare
    assert 'mv -T' not in prepare and 'up -d' not in prepare
    start = lifecycle.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('invalidate_latest_checkpoint') < start.index('start postgres redis')


@pytest.mark.parametrize(
    ('output', 'command_status', 'accepted'),
    [
        ('REPORT_DATABASE_INITIAL=PASS revision=' + 'a' * 32 + ' proof=' + 'b' * 64, 0, True),
        ('REPORT_DATABASE_INITIAL=PASS revision=' + 'c' * 32 + ' proof=' + 'b' * 64, 0, False),
        ('REPORT_DATABASE_INITIAL=PASS revision=' + 'a' * 32 + ' proof=invalid', 0, False),
        ('extra output\\nREPORT_DATABASE_INITIAL=PASS revision=' + 'a' * 32 + ' proof=' + 'b' * 64, 0, False),
        ('REPORT_DATABASE_INITIAL=PASS revision=' + 'a' * 32 + ' proof=' + 'b' * 64, 1, False),
    ],
)
def test_database_initial_proof_requires_exact_success_marker(output, command_status, accepted):
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -Eeuo pipefail
source "$1"
report_database_revision="$2"
fail() { printf '%s\\n' "$*" >&2; exit 1; }
# Pass synthetic output via positional parameters; actual CLI is never invoked.
fake_cli() { printf '%s\\n' "$fixture_output"; return "$fixture_status"; }
fixture_output="$3"
fixture_status="$4"
report_database_initial_proof fake_cli
""",
            'fixture',
            str(SERVER / 'native-report-candidate.sh'),
            'a' * 32,
            output,
            str(command_status),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if accepted:
        assert result.returncode == 0
        assert result.stdout.strip() == 'b' * 64
    else:
        assert result.returncode != 0
        assert not result.stdout
        assert output not in result.stderr


def test_database_prepared_revalidation_is_read_only_and_binds_checkpoint():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    report = (SERVER / 'native-report-candidate.sh').read_text()
    deploy = (SERVER / 'deploy.sh').read_text()
    assert '--native-report-database-check-prepared' in deploy
    assert lifecycle.index('flock -n 8') < lifecycle.index(
        '--native-report-database-check-prepared) check_report_database_prepared',
    )
    prepare = report.split('prepare_report_database_checkpoint() {', 1)[1].split(
        'check_report_database_prepared() {',
        1,
    )[0]
    assert prepare.index('capture_native_checkpoint') < prepare.index('report_database_verify_stage')
    assert prepare.index('report_database_stopped_binding') < prepare.index('record "$report_database_receipt"')
    check = report.split('check_report_database_prepared() {', 1)[1].split(
        'require_report_database_recovery_lineage() {',
        1,
    )[0]
    assert 'require_qualified' in check
    assert 'report-database-prepared-v2' in check
    assert 'checkpoint eligibility differs' in check
    assert 'source was restarted or recreated' in check
    assert 'checkpoint receipt digest differs' in check
    assert check.count('report_database_verify_stage') == 2
    assert check.count('report_database_stopped_binding') == 3
    assert 'up -d' not in check and 'record "$' not in check and 'mv -T' not in check
    assert 'database S3 cutover not admitted' in (SERVER / 'native-preflight.sh').read_text()


@pytest.mark.parametrize('case', ['stable', 'restarted', 'recreated', 'running', 'failed', 'extra', 'duplicate'])
def test_database_stopped_binding_detects_changed_or_unqualified_history(case):
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -Eeuo pipefail
source "$1"
scenario="$2"
project=kaori-app-fixture
infrastructure=(postgres)
app=(web)
compose=(fixture_compose)
printf -v a '%064d' 1
printf -v b '%064d' 2
printf -v c '%064d' 3
fail() { printf '%s\\n' "$*" >&2; exit 1; }
fixture_compose() {
  if [[ "$4" = postgres ]]; then printf '%s\\n' "$a"
  elif [[ "$mode" = recreated ]]; then printf '%s\\n' "$c"
  elif [[ "$mode" = duplicate ]]; then printf '%s\\n' "$a"
  else printf '%s\\n' "$b"; fi
}
docker() {
  if [[ "$1" = inspect ]]; then
    local status=exited started=2026-12-01T01:00:00Z
    if [[ "$mode" = restarted && "$4" = "$b" ]]; then started=2026-12-01T02:00:00Z; fi
    printf '%s %s %s %s 0\\n' "$4" "$status" "$started" 2026-12-01T03:00:00Z
  elif [[ "$2" = -q ]]; then
    if [[ "$mode" = failed ]]; then return 1; fi
    if [[ "$mode" = running ]]; then printf '%s\\n' "$a"; fi
    return 0
  elif [[ "$2" = -aq ]]; then
    printf '%s\\n' "$a"
    if [[ "$mode" = recreated ]]; then printf '%s\\n' "$c"
    elif [[ "$mode" = duplicate ]]; then :
    else printf '%s\\n' "$b"; fi
    if [[ "$mode" = extra ]]; then printf '%s\\n' "$c"; fi
    return 0
  else return 1; fi
}
mode=stable
before="$(report_database_stopped_binding)"
mode="$scenario"
after="$(report_database_stopped_binding)"
if [[ "$before" = "$after" ]]; then echo SAME; else echo CHANGED; fi
""",
            'fixture',
            str(SERVER / 'native-report-candidate.sh'),
            case,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if case in {'stable', 'restarted', 'recreated'}:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == ('SAME' if case == 'stable' else 'CHANGED')
    else:
        assert result.returncode != 0
        assert not result.stdout


@pytest.mark.parametrize(
    'case',
    [
        'valid',
        'old-version',
        'revision',
        'profile',
        'receipt-line',
        'missing-pointer',
        'pointer',
        'checkpoint',
        'stopped',
        'failed-observation',
    ],
)
def test_database_preparation_receipt_denies_stale_or_unqualified_binding(tmp_path, case):
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -Eeuo pipefail
umask 077
source "$1"
KAORI_STATE_DIR="$2"
scenario="$3"
report_active=false
archive_active=false
printf -v digest '%064d' 1
printf -v other '%064d' 2
printf -v report_database_revision '%032d' 1
binding="kaori-app-fixture $digest fixture/image@sha256:$digest $digest"
cluster=12345678-1234-4234-9234-123456789abc
path="$KAORI_STATE_DIR/checkpoint.synthetic"
receipt="$KAORI_STATE_DIR/report-database-prepared"
pointer="$KAORI_STATE_DIR/latest-native-checkpoint"
path_hash="$(printf '%s' "$path" | sha256sum | cut -d ' ' -f1)"
printf '%s\\n' "$path" > "$pointer"
version=report-database-prepared-v2
revision="$report_database_revision"
recorded_binding="$binding"
if [[ "$scenario" = old-version ]]; then version=legacy; fi
if [[ "$scenario" = revision ]]; then printf -v revision '%032d' 2; fi
if [[ "$scenario" = profile ]]; then recorded_binding="kaori-app-fixture $digest fixture/image@sha256:$digest $other"; fi
printf '%s\\n' "$version $recorded_binding $cluster $revision $digest $digest $digest $path_hash $digest" > "$receipt"
if [[ "$scenario" = receipt-line ]]; then printf '\\n' >> "$receipt"; fi
if [[ "$scenario" = missing-pointer ]]; then rm -- "$pointer"; fi
if [[ "$scenario" = pointer ]]; then printf '%s\\n' "$path-other" > "$pointer"; fi
fail() { printf '%s\\n' "$*" >&2; exit 1; }
require_qualified() { :; }
private_checkpoint_file() { [[ -f "$1" && ! -L "$1" && -s "$1" ]] || fail 'private file absent'; }
report_database_verify_stage() { :; }
report_database_check_preparation_binding() { :; }
verify_container_identity() { :; }
report_database_checkpoint_binding() {
  if [[ "$scenario" = checkpoint ]]; then echo "$other"; else echo "$digest"; fi
}
report_database_stopped_binding() {
  if [[ "$scenario" = stopped ]]; then echo "$other"
  elif [[ "$scenario" = failed-observation ]]; then return 1
  else echo "$digest"; fi
}
check_report_database_prepared
""",
            'fixture',
            str(SERVER / 'native-report-candidate.sh'),
            str(tmp_path),
            case,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if case == 'valid':
        assert result.returncode == 0, result.stderr
        assert 'REPORT_DATABASE_PREPARED_REVALIDATION=PASS' in result.stdout
    else:
        assert result.returncode != 0
        assert 'REPORT_DATABASE_PREPARED_REVALIDATION=PASS' not in result.stdout


def test_database_transition_requires_recovered_candidate_and_keeps_pending_until_verified():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    report = (SERVER / 'native-report-candidate.sh').read_text()
    preflight = (SERVER / 'native-preflight.sh').read_text()
    deploy = (SERVER / 'deploy.sh').read_text()
    production = (ROOT / 'scripts/validate_production_env.py').read_text()
    for action in ('--native-report-database-activate', '--native-report-database-rollback'):
        assert action in deploy and action in lifecycle
    assert lifecycle.index('flock -n 8') < lifecycle.index(
        '--native-report-database-activate) transition_report_database_candidate',
    )
    transition = report.split('transition_report_database_candidate() {', 1)[1]
    assert transition.index('require_report_database_recovery_lineage') < transition.index('record "$transaction"')
    assert transition.index('check_report_database_prepared') < transition.index('record "$transaction"')
    assert transition.index('verify-database-rollback-estate') < transition.index('capture_native_checkpoint')
    assert transition.index('capture_native_checkpoint') < transition.index('record "$transaction"')
    assert transition.index('record "$transaction"') < transition.index('invalidate_latest_checkpoint')
    assert transition.index('initial candidate proof changed') < transition.index('report_database_switch_profile')
    assert transition.index('report_database_switch_profile') < transition.index('invalidate-database-readiness')
    assert transition.index('invalidate-database-readiness') < transition.index(
        '--force-recreate --wait maintenance-worker'
    )
    assert transition.index('verify-database-transition-write') < transition.index('--force-recreate --wait web')
    assert transition.index('verify_before_beat') < transition.index('--force-recreate beat')
    assert transition.index('verify_all') < transition.index('record "$forward_receipt"')
    assert transition.index('record "$committed"') < transition.index('rm -- "$transaction"')
    assert 'No automatic replay or ENV-only rollback' in transition
    assert 'pg_restore' not in transition and 'docker volume rm' not in transition
    assert 'database S3 cutover not admitted for governed release' in preflight
    assert 'report-database-profile-v1' in preflight
    assert 'database-stage-verify' in preflight and 'cmp -s -- "$KAORI_APP_ENV_FILE"' in preflight
    assert 'native_report_database_candidate: bool = False' in production
    assert "if domain != 'REPORT' or not candidate_admitted:" in production
    assert 'database Report candidate lifecycle limited' in lifecycle


@pytest.mark.parametrize('case', ['valid', 'wrong-revision', 'wrong-proof', 'extra-output', 'command-failure'])
def test_database_transition_cli_marker_requires_exact_binding(case):
    revision, proof = 'a' * 32, 'b' * 64
    output = f'REPORT_DATABASE_TRANSITION_WRITE=PASS revision={revision} proof={proof}'
    if case == 'wrong-revision':
        output = output.replace(revision, 'c' * 32)
    elif case == 'wrong-proof':
        output = output.replace(proof, 'c' * 64)
    elif case == 'extra-output':
        output += '\\nextra'
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -Eeuo pipefail
source "$1"
report_database_revision="$2"
proof="$3"
fixture_output="$4"
fixture_status="$5"
fail() { printf '%s\\n' "$*" >&2; exit 1; }
fake_cli() { printf '%b\\n' "$fixture_output"; return "$fixture_status"; }
report_database_command_proof verify-database-transition-write TRANSITION_WRITE "$proof" fake_cli
""",
            'fixture',
            str(SERVER / 'native-report-candidate.sh'),
            revision,
            proof,
            output,
            '1' if case == 'command-failure' else '0',
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if case == 'valid':
        assert result.returncode == 0
        assert result.stdout.strip() == output
    else:
        assert result.returncode != 0
        assert not result.stdout


def test_external_infrastructure_phase_stops_before_initialization_and_uses_one_lock():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    phase = source.split('qualify_external_infrastructure() {', 1)[1].split(
        '\n# Read-only checkpoint continuation guard.',
        1,
    )[0]
    assert source.index('flock -n 8') < source.index('qualify_external_infrastructure()')
    assert phase.index('record "$stage_pending"') < phase.index('up -d --no-deps --pull never redis')
    assert (
        phase.index('wait_infra')
        < phase.index('native-external-preinit')
        < phase.index('up -d --no-deps --pull never secret-store')
    )
    assert phase.index('external provider is not virgin and sealed') < phase.index(
        '--external-authority-phase pre-init'
    )
    assert '--lifecycle-lock-fd 8' in phase
    assert phase.count('run --rm --no-deps --pull never -T native-external-preinit') == 2
    assert phase.index('verify_external_redis_binding') < phase.index('native-external-preinit')
    assert 'external Redis image, network or persistence binding differs' in source
    assert phase.index('external pre-init authority changed') < phase.index('--external-authority-phase pre-init')
    assert 'len .HostConfig.PortBindings' in source
    assert phase.index('--external-authority-phase pre-init') < phase.index('record "$stage_qualified"')
    assert 'initialize_native_provider' not in phase and 'bootstrap_root' not in phase
    assert 'native-storage prepare' not in phase and 'up -d --no-deps --pull never postgres' not in phase
    assert 'migration' not in phase and 'record "$qualified"' not in phase
    assert '--native-external-infrastructure|' in (SERVER / 'deploy.sh').read_text()


def test_external_revalidation_is_read_only_and_under_existing_lock():
    source = (SERVER / 'native-lifecycle.sh').read_text()

    phase = source.split('revalidate_external_infrastructure() {', 1)[1].split('\n}\n', 1)[0]

    assert source.index('flock -n 8') < source.index('revalidate_external_infrastructure()')

    assert phase.index('external infrastructure checkpoint differs') < phase.index('wait_infra')

    assert phase.index('verify_external_redis_binding') < phase.index('native-external-preinit')

    assert '--external-authority-phase recheck-pre-init' in phase
    assert '--lifecycle-lock-fd 8' in phase

    assert 'run --rm --no-deps --pull never -T native-external-preinit' in phase

    # Only the exact existing ephemeral Compose invocation is
    # normalized. All remaining mutation guards stay enforced.
    checked = phase.replace(
        'run --rm --no-deps --pull never -T native-external-preinit',
        'run --no-deps --pull never -T native-external-preinit',
    )

    for forbidden in (
        'up -d',
        'initialize_native_provider',
        'bootstrap_root',
        'record "',
        'rm --',
        'docker volume rm',
        'docker compose down',
    ):
        assert forbidden not in checked


def test_external_bootstrap_source_orders_root_retirement_before_qualification():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    phase = source.split('bootstrap_external_candidate() {', 1)[1].split(
        '\n# Do not expose a mutating continuation',
        1,
    )[0]
    steps = [
        'revalidate_external_infrastructure',
        'record "$pending"',
        'initialize_native_provider',
        '--external-authority-phase post-init',
        '--server-external-provision "$cluster"',
        'native-external-migrate --external',
        'native-external-first-admin external-first-admin',
        '--server-external-proxy-compare',
        'independent_recovery_before_retirement',
        'external-registration "$cluster" "$sha" enroll',
        'external-registration "$cluster" "$sha" observe',
        'external-registration "$cluster" "$sha" register',
        'unset bootstrap_root',
        'ROOT_TOKEN_RETIREMENT=PASS',
        'external-registration "$cluster" "$sha" verify',
        'independent_recovery_after_retirement "$retirement_result"',
        'record "$KAORI_STATE_DIR/external-postgres-bootstrap-qualified"',
    ]
    assert [phase.index(step) for step in steps] == sorted(phase.index(step) for step in steps)
    assert 'record "$qualified"' not in phase and 'up -d' not in phase
    assert 'External bootstrap activation fenced pending independent recovery' in source
    assert source.index('source "$SCRIPT_DIR/native-recovery.sh"') < source.index('    bootstrap_external_candidate\n')


def test_bundled_install_orders_independent_recovery_and_retirement_before_writers():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    install = source.split('\n  --native-install)\n', 1)[1].split('\n  --native-start)\n', 1)[0]
    steps = (
        'Bundled install activation fenced pending independent recovery',
        'record "$pending"',
        'initialize_native_provider',
        'compare_startup_material native_proxy',
        'independent_recovery_before_retirement',
        '--enroll-native-proxy',
        'wait_registration_proxy',
        'retirement_result=$(printf',
        '--installer-stdin --native-proxy',
        'unset bootstrap_root',
        'ROOT_TOKEN_RETIREMENT=PASS',
        'stop_native_proxy native-registration-proxy',
        'verify_registration',
        'independent_recovery_after_retirement "$retirement_result"',
        'up -d --no-deps --pull never --wait web',
        'verify_before_beat',
        'up -d --no-deps --pull never beat',
        'record "$qualified"',
    )
    positions = [install.index(step) for step in steps]
    assert positions == sorted(positions)
    assert '<<< "$retirement_result"' in install
    assert source.index('flock -n 8') < source.index('source "$SCRIPT_DIR/native-recovery.sh"')


def test_external_bootstrap_preserves_retirement_evidence_across_registration_readback():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    phase = source.split('bootstrap_external_candidate() {', 1)[1].split(
        '\n# Do not expose a mutating continuation',
        1,
    )[0]
    assert phase.index('retirement_result=$(printf') < phase.index('unset bootstrap_root')
    assert phase.index('ROOT_TOKEN_RETIREMENT=PASS') < phase.index('registration_result=$(')
    assert phase.index('registration_result=$(') < phase.index(
        'independent_recovery_after_retirement "$retirement_result"'
    )
    assert phase.count('retirement_result=$(') == 1
    assert '<<< "$retirement_result"' in phase
    assert 'External bootstrap activation fenced pending independent recovery' in source


def test_external_checkpoint_capture_candidate_preserves_stop_fence_and_uses_existing_verifiers():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    capture = source.split('capture_external_checkpoint_candidate() {', 1)[1].split(
        '\nsource "$SCRIPT_DIR/native-upgrade.sh"',
        1,
    )[0]
    steps = (
        'external-postgres-bootstrap-qualified',
        'verify_external_redis_binding',
        '--external-authority-phase recheck-recovery',
        'external-recovery-database-admission',
        'native_proxy_fingerprints',
        'external-registration "$cluster" "$sha" verify',
        '--server-external-proxy-compare',
        'record "$KAORI_STATE_DIR/external-postgres-checkpoint-pending"',
        'stop secret-store redis',
        'instance_archive >',
        'validate_instance_archive',
        '--external-checkpoint-commit',
    )
    positions = [capture.index(step) for step in steps]
    assert positions == sorted(positions)
    assert source.count('capture_external_checkpoint_candidate') == 1
    assert 'External source fenced or checkpoint incomplete' in source
    assert 'pg_dump' not in capture and 'pg_restore' not in capture


def test_external_instance_restore_uses_shared_writer_and_receipts_without_public_dispatch():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    restore = source.split('restore_external_instance_candidate() {', 1)[1].split(
        'admit_external_recovery_authority_candidate() {',
        1,
    )[0]
    steps = (
        'flock -n 8 && flock -n 9',
        'private_checkpoint_file',
        'confirm ',
        '--external-instance-restore-phase attempt',
        'prepare_native_restore_instance_volume',
        'restore_native_instance_archive',
        '--external-instance-restore-phase complete',
        'EXTERNAL_INSTANCE_RESTORE=RECORDED',
    )
    positions = [restore.index(step) for step in steps]
    assert positions == sorted(positions)
    assert restore.count('verify_external_redis_binding') == 2
    assert 'pg_restore' not in restore and 'operator init' not in restore
    assert source.count('restore_external_instance_candidate') == 1


def test_external_recovery_authority_requires_sql_before_publication():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    authority = source.split('admit_external_recovery_authority_candidate() {', 1)[1].split(
        'recover_external_startup_candidate() (',
        1,
    )[0]
    steps = (
        'flock -n 8 && flock -n 9',
        '--external-recovery-authority-phase candidate',
        'external-recovery-candidate-admission',
        '--external-recovery-authority-phase publish',
        'EXTERNAL_RECOVERY_AUTHORITY=RECORDED',
    )
    positions = [authority.index(step) for step in steps]
    assert positions == sorted(positions)
    assert source.count('admit_external_recovery_authority_candidate') == 1
    assert 'operator init' not in authority and 'pg_restore' not in authority


def test_external_startup_recovery_candidate_preserves_quorum_and_runtime_fences():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    recovery = source.split('recover_external_startup_candidate() (', 1)[1].split(
        'verify_external_recovery_proxies() {',
        1,
    )[0]
    steps = (
        'flock -n 8 && flock -n 9',
        '--external-material-phase recheck',
        'external-committed-recovery-admission',
        '--external-material-phase attempt',
        'recover-external-startup "$cluster"',
        '--external-material-phase complete',
        'EXTERNAL_STARTUP_MATERIAL=RECORDED',
        'runtime fenced',
    )
    positions = [recovery.index(step) for step in steps]
    assert positions == sorted(positions)
    assert recovery.count('external-committed-recovery-admission') == 2
    assert source.count('recover_external_startup_candidate') == 1
    assert 'operator init' not in recovery and 'pg_restore' not in recovery


def test_external_certificate_recovery_stays_fenced_after_positive_proxy_verification():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    recovery = source.split('recover_external_certificates_candidate() (', 1)[1].split(
        'verify_external_runtime_candidate() {',
        1,
    )[0]
    steps = (
        '--external-certificate-phase plan',
        'external-committed-recovery-admission',
        '--external-certificate-phase attempt',
        '--external-negative-credential-phase attempt',
        'recover-certificates-negative "$cluster"',
        '--external-certificate-phase complete',
        '--external-negative-credential-phase complete',
        'verify_external_recovery_proxies',
        '--external-certificate-phase proxy-verified',
        'pending restart continuity and final runtime admission',
    )
    positions = [recovery.index(step) for step in steps]
    assert positions == sorted(positions)
    assert recovery.count('external-committed-recovery-admission') == 2
    assert source.count('recover_external_certificates_candidate') == 1
    assert 'operator init' not in recovery and 'pg_restore' not in recovery


def test_external_continuity_reuses_positive_checks_without_runtime_dispatch():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    continuation = source.split('recover_external_continuity_candidate() (', 1)[1].split(
        'source "$SCRIPT_DIR/native-upgrade.sh"',
        1,
    )[0]
    steps = (
        '--external-continuity-phase attempt',
        'stop secret-store',
        'start secret-store',
        '"$sealed" = true',
        'unseal',
        '--external-continuity-phase restarted',
        'independent_recovery_proof',
        'verify_external_recovery_proxies',
        '--external-continuity-phase complete',
        'pending final runtime admission and integrated qualification',
    )
    positions = [continuation.index(step) for step in steps]
    assert positions == sorted(positions)
    assert source.count('recover_external_continuity_candidate') == 1
    assert 'up -d' not in continuation and 'operator init' not in continuation
    assert continuation.count('external-committed-recovery-admission') == 3


def test_external_runtime_candidate_is_read_only_and_fenced():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    candidate = source.split('verify_external_runtime_candidate() {', 1)[1].split(
        'recover_external_continuity_candidate() (',
        1,
    )[0]
    steps = (
        '--external-runtime-candidate-binding',
        'external-committed-recovery-admission',
        'external-recovery-runtime-preflight "$cluster"',
        'EXTERNAL_RUNTIME_CANDIDATE=VERIFIED',
    )
    assert [candidate.index(step) for step in steps] == sorted(candidate.index(step) for step in steps)
    assert candidate.count('--external-runtime-candidate-binding') == 2
    assert 'up -d' not in candidate and 'native-qualified' not in candidate
    assert 'verify_external_runtime_candidate\n  fail' in source


def test_retired_server_registration_recovery_fails_before_preflight():
    for script in ('deploy.sh', 'native-lifecycle.sh'):
        result = subprocess.run(
            [
                'bash',
                str(SERVER / script),
                '--native-registration-recover',
                'invalid-image',
                'invalid-source',
                'invalid-release',
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1
        assert 'legacy registration command retired' in result.stderr
        assert result.stdout == ''
    source = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'rotate-internal-openbao-registration' not in source


def test_global_fresh_uat_reuses_native_engine_and_keeps_ordinary_install_fenced():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    dispatch = source.split('case "$action" in\n  --native-external-install-uat)', 1)[1].split(
        '  --native-resume-install)',
        1,
    )[0]
    order = (
        'qualify_external_infrastructure',
        'bootstrap_external_candidate',
        'select_external_runtime_model',
        'up -d --no-deps --pull never --wait web',
        'verify_before_beat',
        'up -d --no-deps --pull never beat',
        'verify_all',
        'record "$qualified"',
        'rm -- "$pending"',
    )
    assert [dispatch.index(step) for step in order] == sorted(dispatch.index(step) for step in order)
    assert 'kaori-app-uat-' in source
    assert '[[ "$fresh_install_uat" = true ]] ||' in source
    overlay = (SERVER / 'secret-store/compose.external-postgres-runtime.yml').read_text()
    assert 'env_file: !override' in overlay
    assert 'KAORI_POSTGRES_DEPLOYMENT_PROFILE: external' in overlay
    assert 'ports: !reset []' in overlay
    for forbidden in (
        'postgres-admin.env',
        'postgres-migrate.env',
        'external-postgres-migrate.input',
        'external-postgres-storage.input',
        'redis.env',
    ):
        assert forbidden not in overlay


@pytest.mark.parametrize('profile', ['bundled', 'external'])
def test_global_fresh_cli_rejects_missing_profile_inputs_before_mutation(profile):
    target = 'kaori-app-uat-example'
    args = [
        'bash',
        str(ROOT / 'kaori'),
        'install',
        '--qualification',
        '--target',
        target,
        '--image',
        'registry.invalid/kaori@sha256:' + 'a' * 64,
        '--source',
        'b' * 40,
        '--release',
        'v1.0.0',
    ]
    if profile == 'external':
        args += ['--external-postgres-input-dir', 'relative-path']
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    assert result.returncode != 0 and 'ABORT:' in result.stderr
    assert 'NATIVE_HOST_PREPARED' not in result.stdout
