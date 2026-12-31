"""Runtime prerequisites of the selected portable fresh installer."""
from pathlib import Path


def test_portable_native_operator_bundles_public_packet_inspector():
    root = Path(__file__).resolve().parents[2]
    recipe = (root / '.devcontainer/Dockerfile.portable-operator').read_text()
    installs = next(line for line in recipe.splitlines() if 'apt-get install ' in line)
    # Native custody calls /usr/bin/gpg in its own empty temporary key home,
    # before publishing encrypted packet receipts. Host GPG is not enough.
    assert 'gpg' in installs.split()
