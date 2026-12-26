from dataclasses import replace

import pytest

from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding, prepare_reviewer_identity

BINDING = ReviewerBinding('kaori-dev-fresh-vscode-' + 'a' * 16, 'c4aaae88-0a9c-49d8-95a3-a38b48f46763', 2, 7)


def test_protected_identity_is_reused_and_cannot_be_rebound(tmp_path):
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    pin = prepare_reviewer_identity(home, BINDING)
    assert len(pin) == 65 and pin.endswith(b'\n')
    assert prepare_reviewer_identity(home, BINDING) == pin
    with pytest.raises(ValueError, match='differs'):
        prepare_reviewer_identity(home, replace(BINDING, reviewer_id=8))
    assert prepare_reviewer_identity(home, BINDING) == pin


def test_identity_rejects_symlink_custody(tmp_path):
    home = tmp_path / 'home'
    home.mkdir(mode=0o700)
    other = tmp_path / 'other'
    other.mkdir(mode=0o700)
    (home / '.kaori-inventory-reviewers').symlink_to(other, target_is_directory=True)
    with pytest.raises((ValueError, RuntimeError)):
        prepare_reviewer_identity(home, BINDING)
    assert not list(other.iterdir())
