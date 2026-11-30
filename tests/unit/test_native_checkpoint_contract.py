"""Native paired checkpoint must not be accepted by the ENV recovery path."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def test_native_checkpoint_reuses_quiesced_capture_and_checksums():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-checkpoint)\n', 1)[1].split('  backup)', 1)[0]
    assert 'verify_registration' in action
    assert 'verify_app' in action
    assert 'retired application secret assignments' in action
    assert 'read_protected_material' in action
    assert action.index('stop_writers') < action.index('\n    checkpoint\n')
    assert 'manifest+=(checkpoint-format startup-versions web-port)' in source
    assert 'sha256sum "${manifest[@]}"' in source
    assert 'native checkpoint is not an ENV restore input' in source


def test_native_restore_upgrade_still_refused():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'backup|upgrade|restore) abort "native paired recovery/upgrade' in source


def test_lifecycle_shell_syntax():
    result = subprocess.run(
        ['bash', '-n', str(ROOT / 'scripts/devcontainer/lifecycle.sh')],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_native_manifest_excludes_raw_env_and_validates_before_receipt():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    checkpoint = source.split('checkpoint() {', 1)[1].split('validate_backup() {', 1)[0]
    native, legacy = checkpoint.split('  else\n', 1)
    assert 'cp "$root/.env"' not in native
    assert 'cp "$root/.env" "$backup_dir/application.env"' in legacy
    assert 'manifest=(application.env "${manifest[@]}")' in legacy
    assert checkpoint.index('sha256sum -c --status SHA256SUMS') < checkpoint.index('mv -T -- "$pointer"')
    assert 'checkpoint file is incomplete or not private' in checkpoint
    assert source.count('\n  native-checkpoint)\n') == 1
    assert source.count('\n  backup)\n') == 1
    assert source.count('\n  upgrade)\n') == 1
    assert source.count('\n  restore)\n') == 1
