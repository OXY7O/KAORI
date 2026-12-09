"""Native Dev Container binding contracts; no Docker or provider mutation."""

import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BINDING = runpy.run_path(str(ROOT / '.devcontainer/render-native-compose.py'))
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
IMAGE = 'registry.invalid/openbao@sha256:' + 'b' * 64


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / 'checkout'
    state = tmp_path / PROJECT
    (root / '.devcontainer').mkdir(parents=True)
    (root / 'secrets/devcontainer').mkdir(parents=True)
    state.mkdir()
    for name, value in {'checkout': str(root), 'web-port': '5000', 'install-mode': 'native'}.items():
        (state / name).write_text(value + '\n')
    (root / '.env').write_text(
        '\n'.join(scope + '_OPENBAO_VERSION=1' for scope in BINDING['SELECTORS']) + '\n'
        'TEST_PRIVATE_VALUE=must-not-appear-in-rendered-compose\n'
    )
    for name, _output in BINDING['FRAGMENTS']:
        (root / '.devcontainer' / name).write_text((ROOT / '.devcontainer' / name).read_text())
    return root, state


def test_render_exact_native_fragments_without_secret_values(checkout):
    root, state = checkout
    BINDING['main'](root, state, PROJECT, IMAGE)
    target = root / 'secrets/devcontainer'
    for _name, output in BINDING['FRAGMENTS']:
        path = target / output
        text = path.read_text()
        assert 'must-not-appear-in-rendered-compose' not in text
        assert '${KAORI_FRESH_' not in text and '${KAORI_SECRET_STORE_' not in text
        assert path.stat().st_mode & 0o777 == 0o600
    native = target / 'compose.vscode-native.yml'
    assert native.read_text().startswith('name: ' + PROJECT + '\n')
    assert 'KAORI_DEV_VSCODE_NATIVE: "1"' in native.read_text()
    inode = native.stat().st_ino
    BINDING['main'](root, state, PROJECT, IMAGE)
    assert native.stat().st_ino == inode


def test_reject_foreign_receipt(checkout):
    root, state = checkout
    (state / 'checkout').write_text('/another/checkout\n')
    with pytest.raises(ValueError, match='receipt mismatch'):
        BINDING['main'](root, state, PROJECT, IMAGE)


def test_reject_duplicate_selector(checkout):
    root, state = checkout
    with (root / '.env').open('a') as stream:
        stream.write('FLASK_OPENBAO_VERSION=2\n')
    with pytest.raises(ValueError, match='version selector'):
        BINDING['main'](root, state, PROJECT, IMAGE)


def test_reject_symlinked_output(checkout):
    root, state = checkout
    BINDING['main'](root, state, PROJECT, IMAGE)
    path = root / 'secrets/devcontainer/compose.vscode-native.yml'
    path.unlink()
    path.symlink_to(root / '.env')
    with pytest.raises(ValueError, match='custody'):
        BINDING['main'](root, state, PROJECT, IMAGE)


@pytest.mark.parametrize('value', ['unsafe # comment', 'unsafe\nname: other', '$OTHER', ''])
def test_refuse_interpolation_injection(value):
    with pytest.raises(ValueError, match='selector'):
        BINDING['render']('source: ${KAORI_FRESH_PROJECT:?required}', {'KAORI_FRESH_PROJECT': value})
