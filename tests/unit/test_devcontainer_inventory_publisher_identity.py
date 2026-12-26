"""Dedicated writer custody generates once and refuses unsafe identity drift."""

import shutil

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


@pytest.mark.skipif(shutil.which('openssl') is None, reason='OpenSSL is unavailable')
def test_identity_reuses_the_same_key_and_never_repairs_a_foreign_pin(tmp_path):
    from scripts.devcontainer.inventory_publisher_identity import ensure_publisher_identity

    custody = tmp_path / 'publisher'
    public = ensure_publisher_identity(custody)
    key = serialization.load_pem_public_key(public)
    assert isinstance(key, rsa.RSAPublicKey) and key.key_size == 3072
    assert (custody.stat().st_mode & 0o777) == 0o700
    assert ((custody / 'publisher.pem').stat().st_mode & 0o777) == 0o600
    inode = (custody / 'publisher.pem').stat().st_ino
    assert ensure_publisher_identity(custody) == public
    assert (custody / 'publisher.pem').stat().st_ino == inode
    (custody / 'publisher.pub').write_bytes(b'wrong')
    with pytest.raises(ValueError):
        ensure_publisher_identity(custody)
    assert (custody / 'publisher.pem').stat().st_ino == inode


def test_publisher_refuses_public_without_private_and_symlink_directory(tmp_path):
    from scripts.devcontainer.inventory_publisher_identity import ensure_publisher_identity

    custody = tmp_path / 'publisher'
    custody.mkdir(mode=0o700)
    (custody / 'publisher.pub').write_bytes(b'orphan')
    with pytest.raises(ValueError):
        ensure_publisher_identity(custody)
    assert not (custody / 'publisher.pem').exists()
    link = tmp_path / 'link'
    link.symlink_to(custody)
    with pytest.raises(ValueError):
        ensure_publisher_identity(link)
