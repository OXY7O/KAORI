"""Source contracts for bounded native server upgrade and independent rollback."""

from pathlib import Path

SERVER = Path(__file__).resolve().parents[2] / 'deploy/server'


def test_upgrade_checkpoints_before_schema_and_retains_prior_identity():
    source = (SERVER / 'native-upgrade.sh').read_text()
    assert source.index('NATIVE_SERVER_MIGRATION_GRAPH=PASS') < source.index('capture_native_checkpoint')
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
