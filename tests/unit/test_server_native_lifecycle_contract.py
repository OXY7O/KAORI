"""Source-only native server orchestration boundaries."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


def test_native_install_keeps_pending_before_mutation_and_no_active_release():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    install = source.split('  --native-install)', 1)[1].split('  --native-start)', 1)[0]
    assert install.index('record "$pending"') < install.index('up -d')
    for token in ('native-db-roles', 'native-storage prepare', 'initialize_native_provider', 'native-startup-provision',
                  'migrate', 'db-bootstrap-admin', 'db-verify', 'bootstrap-secret-store --apply', 'verify_all'):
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
    install = source.split('  --native-install)', 1)[1].split('  --native-start)', 1)[0]
    assert install.index('verify_before_beat') < install.index('up -d --no-deps --pull never beat')
    start = source.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('verify_before_beat') < start.index('start beat')
    assert 'verify_container_identity' in start
    verify = (SERVER / 'verify.sh').read_text()
    assert '--native-before-beat' in verify
    assert 'Beat must remain stopped before worker admission' in verify


def test_registration_recovery_reuses_exact_isolated_operator_and_leaves_target_stopped():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    recovery = source.split('  --native-registration-recover)', 1)[1].split('  --native-doctor)', 1)[0]
    assert recovery.index('require_qualified') < recovery.index('rotate-internal-openbao-registration')
    assert 'application writers must be stopped' in recovery
    assert '--server-recovery --cluster-id' in recovery
    assert recovery.index('verify_registration') < recovery.index('stop secret-store postgres redis')
    assert 'operator init' not in recovery and 'migrate' not in recovery
    assert 'CREDENTIAL_DURABILITY=NOT_ADMITTED' in source


def test_report_database_preparation_reuses_locked_checkpoint_and_keeps_fence():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    report = (SERVER / 'native-report-candidate.sh').read_text()
    recovery = (SERVER / 'native-recovery.sh').read_text()
    deploy = (SERVER / 'deploy.sh').read_text()
    preflight = (SERVER / 'native-preflight.sh').read_text()
    assert '--native-report-database-prepare' in deploy
    assert lifecycle.index('flock -n 8') < lifecycle.index('--native-report-database-prepare) prepare_report_database_checkpoint')
    assert 'database S3 cutover not admitted' in preflight
    capture = recovery.split('capture_native_checkpoint() {', 1)[1].split('validate_native_checkpoint() {', 1)[0]
    assert capture.index("confirm 'Capture paired checkpoint") < capture.index('report_database_before_checkpoint_drain')
    assert capture.index('report_database_before_checkpoint_drain') < capture.index('\n  drain\n')
    assert capture.index('\n  drain\n') < capture.index('report_database_after_checkpoint_drain')
    assert capture.index('report_database_after_checkpoint_drain') < capture.index('stop secret-store')
    assert capture.index('stop postgres redis') < capture.index('mv -T -- "$pointer"')
    assert capture.count('if [[ "$action" = --native-report-database-prepare ]]') == 2
    before = report.split('report_database_before_checkpoint_drain() {', 1)[1].split(
        'report_database_after_checkpoint_drain() {', 1,
    )[0]
    assert 'database-stage' in before
    assert 'web reports-worker maintenance-worker' in before
    assert before.index('initial consumer proof differs') < before.index('invalidate_latest_checkpoint')
    after = report.split('report_database_after_checkpoint_drain() {', 1)[1].split(
        'prepare_report_database_checkpoint() {', 1,
    )[0]
    assert after.index('assert_no_writers') < after.index('run --rm --no-deps --pull never -T web')
    assert after.count('assert_broker_empty') == 2
    assert 'post-drain candidate proof differs' in after
    prepare = report.split('prepare_report_database_checkpoint() {', 1)[1]
    assert prepare.index('require_qualified') < prepare.index('capture_native_checkpoint')
    assert prepare.index('capture_native_checkpoint') < prepare.index('checkpoint manifest differs')
    assert prepare.index('source must remain stopped') < prepare.index('record "$report_database_receipt"')
    assert 'report_database_revision $report_database_proof $report_database_stage_hash $checkpoint_hash' in prepare
    assert 'existing database preparation' in prepare and 'do not replay' in prepare
    assert 'mv -T' not in prepare and 'up -d' not in prepare
    start = lifecycle.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('invalidate_latest_checkpoint') < start.index('start postgres redis')
