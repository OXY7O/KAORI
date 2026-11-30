"""Native schema checkpoint and resume boundaries."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_schema_checkpoint_precedes_admin():
    script = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    native = script.split('  bootstrap)\n', 1)[1].split('  rotate-registration)', 1)[0]
    assert native.index('KAORI_NATIVE_SCHEMA_ONLY=1') < native.index('native-schema-ready.tmp')
    assert native.index('native-schema-ready.tmp') < native.index('bootstrap-admin --prompt-password')
    assert 'require_admin=False' in native
    assert 'partial schema without receipt' in native
    assert 'unexpected running service' in native
    assert 'must_change_password=True' in native
    assert native.index('verify_app\n') < native.index('verify_registration\n')


def test_wizard_resume_requires_real_schema_checkpoint():
    script = (ROOT / 'kaori').read_text()
    assert 'partial bootstrap without verified schema checkpoint' in script
    assert 'life bootstrap "$cluster_id"' in script
