from pathlib import Path

import pytest

from scripts.devcontainer import fresh_native_custody_public as public


@pytest.fixture
def target(tmp_path):
    binding=public.Binding('kaori-dev-fresh-vscode-'+'a'*16,'12345678-1234-4234-8234-123456789abc','b'*40,'sha256:'+'c'*64)
    state=tmp_path/'state'
    state.mkdir(mode=0o700)
    (state/'startup').mkdir(mode=0o700)
    for name,raw in (
        ('prepared-source',(binding.source+'\n').encode()),('native-preinit',b''),
        ('wizard-bootstrap-attempted',b''),('postgres-runtime.input',b'test-only')):
        path=state/name
        path.write_bytes(raw)
        path.chmod(0o600)
    return state,binding


def test_schema_stage_qualifies_only_virgin_markers(target):
    from scripts.devcontainer import fresh_lifecycle_stage_native as native

    state,binding=target
    native.qualify_markers(state,binding,'virgin-schema',{'db','redis','secret-store'})
    (state/'native-schema-ready').write_text('unexpected')
    with pytest.raises(ValueError):
        native.qualify_markers(state,binding,'virgin-schema',{'db','redis','secret-store'})
    (state/'native-schema-ready').unlink()
    with pytest.raises(ValueError):
        native.qualify_markers(state,binding,'virgin-schema',{'db','redis','secret-store','workspace'})
    with pytest.raises(ValueError):
        native.qualify_markers(state,binding,'internal-workers',{'db','redis','secret-store','workspace'})


def test_native_shell_keeps_existing_guards_and_uses_bound_stage_only():
    source=Path('scripts/devcontainer/lifecycle.sh').read_text()
    schema=source.index('fresh_lifecycle_stage_native "$project" "$cluster_id" virgin-schema')
    provision=source.index('native-startup-provision "$cluster_id" --proxy-installer-stdin')
    workers=source.index('fresh_lifecycle_stage_native "$project" "$cluster_id" internal-workers')
    startup=source.index('stop beat',workers)
    assert schema < provision and workers < startup
    assert 'fresh-lifecycle-exchange' in source[schema-450:schema]
    assert 'fresh-lifecycle-exchange' in source[workers-450:workers]
    assert 'Confirm native startup provisioning and virgin schema bootstrap' in source[schema:provision]
    assert 'Confirm external configuration, job state, source identity and intended worker activation' in source[workers:startup]
