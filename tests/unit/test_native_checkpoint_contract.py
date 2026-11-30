"""Native paired checkpoint must not be accepted by the ENV recovery path."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_native_checkpoint_reuses_quiesced_capture_and_checksums():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-checkpoint)\n', 1)[1].split('  backup)', 1)[0]
    assert 'verify_registration' in action
    assert 'verify_app' in action
    assert 'retired application secret assignments' in action
    assert 'read_protected_material' in action
    assert action.index('stop_writers') < action.index('\n    checkpoint\n')
    assert 'manifest+=(checkpoint-format startup-versions)' in source
    assert 'sha256sum "${manifest[@]}"' in source
    assert 'native checkpoint is not an ENV restore input' in source


def test_native_restore_upgrade_still_refused():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'backup|upgrade|restore) abort "native paired recovery/upgrade' in source
