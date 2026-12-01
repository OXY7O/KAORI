"""Source-only recovery host custody boundaries."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_recovery_preparation_imports_original_roots_before_writes():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    assert 'hashlib.file_digest' in source
    assert 'Original application configuration fingerprint differs' in source
    assert 'runtime = root(' in source and 'redis = root(' in source
    assert source.index('application, runtime, redis, recovery_hash = recovery_inputs(args)') < source.index('    directory(cfg)')
    assert 'host-recovery-intent' in source


def test_recovery_intent_is_required_and_fences_fresh_install():
    lifecycle = (ROOT / 'deploy/server/native-lifecycle.sh').read_text()
    recovery = (ROOT / 'deploy/server/native-recovery.sh').read_text()
    assert 'recovery-prepared target cannot initialize a new provider' in lifecycle
    assert 'prepared recovery intent differs from checkpoint' in recovery
    assert 'prepare-recovery' in (ROOT / 'scripts/setup/environment.sh').read_text()


def test_active_report_recovery_imports_original_identity_before_target_writes():
    source = (ROOT / 'deploy/server/prepare-native-host.py').read_text()
    assert source.index('report_materials = report_recovery_custody') < source.index('    directory(cfg)')
    assert "'active-authority'" in source and "'active-verify'" in source
    assert 'Report reader custody cluster differs from checkpoint' in source
    assert 'write(cfg / \'report-candidate\' / name, report_materials[name], app_owner)' in source
    assert 'publisher.pem' not in source
