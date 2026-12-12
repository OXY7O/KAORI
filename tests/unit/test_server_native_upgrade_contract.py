"""Source contracts for bounded native server upgrade and independent rollback."""

from pathlib import Path

SERVER = Path(__file__).resolve().parents[2] / 'deploy/server'


def test_upgrade_checkpoints_before_schema_and_retains_prior_identity():
    source = (SERVER / 'native-upgrade.sh').read_text()
    assert source.index('NATIVE_SERVER_MIGRATION_GRAPH=PASS') < source.index('capture_native_checkpoint')
    upgrade = source.split('upgrade_native_candidate() {', 1)[1]
    assert upgrade.index('verify_native_upgrade_candidate') < upgrade.index('capture_native_checkpoint')
    assert source.index('capture_native_checkpoint') < source.index('record "$KAORI_STATE_DIR/native-upgrade-pending"')
    assert source.index('native-upgrade-pending') < source.index('run --rm --no-deps --pull never -T migrate')
    assert 'native-upgrade-previous' in source
    assert 'native-upgrade-checkpoint' in source
    assert 'infrastructure container identity changed' in source
    assert 'operator init' not in source


def test_rollback_is_independent_and_pending_fences_ordinary_actions():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    recovery = (SERVER / 'native-recovery.sh').read_text()
    assert '--native-rollback) restore_native_checkpoint' in lifecycle
    assert 'pending upgrade; no ordinary lifecycle action' in lifecycle
    assert 'source_receipt="$source_state/native-upgrade-previous"' in recovery
    assert 'source_pointer="$source_state/native-upgrade-checkpoint"' in recovery
    assert 'check_virgin' in recovery
    start = lifecycle.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('invalidate_latest_checkpoint') < start.index('start postgres redis')


def test_cloud_upgrade_preflight_reuses_guard_without_deployment_authority():
    source = (SERVER / 'native-upgrade.sh').read_text()
    preflight = source.split('preflight_native_cloud_upgrade() {', 1)[1].split('\n}\n', 1)[0]
    assert preflight.index('require_qualified') < preflight.index('verify_native_upgrade_candidate')
    assert preflight.index('verify_container_identity') < preflight.index('verify_native_upgrade_candidate')
    assert 'UPGRADE_ELIGIBILITY=NOT_ADMITTED' in preflight
    for forbidden in ('capture_native_checkpoint', 'record ', 'git -C "$ROOT_DIR" switch', ' migrate', ' unseal'):
        assert forbidden not in preflight
    guard = source.split('verify_native_upgrade_candidate() {', 1)[1].split('\n}\n', 1)[0]
    assert 'refs/tags/$next_version^{commit}' in guard
    assert 'org.opencontainers.image.version' in guard
    assert 'candidate changes startup or infrastructure authority' in guard
    assert 'existing migration history changed' in guard
    assert 'docker run --rm --pull never --network none' in guard
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert '--native-cloud-upgrade-preflight) preflight_native_cloud_upgrade' in lifecycle
    assert 'existing lifecycle lock required for Cloud upgrade preflight' in lifecycle
    cloud = lifecycle.split('# First-party Cloud is a permanent bundled target', 1)[1].split('# Finalization', 1)[0]
    assert '--native-cloud-upgrade-preflight' in cloud
    assert '--native-upgrade)' not in cloud
