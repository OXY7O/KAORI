import os
import runpy
import subprocess
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[2] / '.vscode/automation-review.py'
SCOPE = (
    b'KAORI_LOCAL_INVENTORY_PROVIDER_ID=7\n'
    b'KAORI_LOCAL_INVENTORY_KV_MOUNT=kaori-automation\n'
    b'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID=7\n'
    b'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT=kaori-automation\n'
    b'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT=development\n'
)


@pytest.fixture
def bundle(tmp_path):
    launcher = runpy.run_path(str(LAUNCHER))
    tls_path = tmp_path / '.config' / 'kaori' / 'dev-tls'
    cert, key = launcher['ensure_local_https_pair'](tmp_path)
    assert tls_path == cert.parent == key.parent
    root = tmp_path / 'review-assets'
    root.mkdir(mode=0o700)
    cert.rename(root / 'localhost.crt')
    key.rename(root / 'localhost.key')
    scope = root / 'inventory.env'
    scope.write_bytes(SCOPE)
    scope.chmod(0o600)
    return launcher, root


@pytest.mark.parametrize('defect', [None, 'writable', 'missing_scope', 'partial_scope', 'symlink', 'open_key'])
def test_installer_bundle_reuses_existing_certificate_and_exact_scope(bundle, monkeypatch, defect):
    launcher, root = bundle
    function = launcher.get('load_immutable_review_bundle')
    assert callable(function), 'publisher HTTPS needs the installer-owned read-only inputs'
    original_stat = os.statvfs(root)
    readonly = 0 if defect == 'writable' else os.ST_RDONLY
    monkeypatch.setattr(os, 'statvfs', lambda _: original_stat.__class__((*original_stat[:8], readonly, original_stat[9])))
    if defect == 'missing_scope':
        (root / 'inventory.env').unlink()
    if defect == 'partial_scope':
        (root / 'inventory.env').write_bytes(SCOPE.splitlines()[0] + b'\n')
    if defect == 'symlink':
        (root / 'localhost.key').rename(root / 'original.key')
        (root / 'localhost.key').symlink_to('original.key')
    if defect == 'open_key':
        (root / 'localhost.key').chmod(0o644)
    monkeypatch.setattr(subprocess, 'run', lambda *_a, **_kw: pytest.fail('the immutable path must not rotate TLS'))
    if defect is not None:
        with pytest.raises((ValueError, OSError)):
            function(root)
        return
    cert, key, scope = function(root)
    assert (cert, key) == (root / 'localhost.crt', root / 'localhost.key')
    assert scope['KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID'] == '7'
    assert not (root / '.lock').exists()


def test_publisher_entrypoints_use_protected_scope_after_editor_bind_is_removed(bundle, monkeypatch):
    from scripts.devcontainer import inventory_enrollment_intake, inventory_publisher_handoff

    launcher, root = bundle
    resolver = launcher.get('publisher_review_scope')
    assert callable(resolver)
    namespace = resolver.__globals__
    monkeypatch.setitem(namespace, '_IMMUTABLE_REVIEW_BUNDLE', root)
    monkeypatch.setenv('KAORI_LOCAL_REVIEW_IMMUTABLE', '1')
    monkeypatch.setitem(namespace, 'load_immutable_review_bundle', lambda path: (None, None, {'protected': str(path)}))
    monkeypatch.setitem(namespace, 'read_inventory_scope', lambda _: pytest.fail('must not use editable review scope'))
    assert resolver() == {'protected': str(root)}
    for module in (inventory_enrollment_intake, inventory_publisher_handoff):
        source = Path(module.__file__).read_text()
        assert "['publisher_review_scope']()" in source
        assert "['read_inventory_scope']" not in source
