"""TLS pair validation compares public key evidence and remains fail-closed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
from cryptography.x509.oid import NameOID

from app.kubernetes.governance.tls_certificates import certificate


def _pair(key, *, expired=False, encrypted=False):
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'api.example.invalid')])
    algorithm = None if isinstance(key, (ed25519.Ed25519PrivateKey, ed448.Ed448PrivateKey)) else hashes.SHA256()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now + timedelta(days=-1 if expired else 20))
        .sign(key, algorithm)
    )
    encryption = serialization.BestAvailableEncryption(b'test-only') if encrypted else serialization.NoEncryption()
    return (
        cert.public_bytes(serialization.Encoding.PEM),
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption),
    )


def _rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.mark.parametrize(
    'make_key',
    [
        _rsa,
        lambda: ec.generate_private_key(ec.SECP256R1()),
        ed25519.Ed25519PrivateKey.generate,
        ed448.Ed448PrivateKey.generate,
    ],
)
def test_matching_supported_pairs_remain_valid(make_key):
    result = certificate.validate_certificate_pair(*_pair(make_key()))
    assert result.is_valid
    assert result.errors == []
    assert result.parsed_certificate.common_name == 'api.example.invalid'


@pytest.mark.parametrize('same_family', [True, False])
def test_mismatched_keys_are_rejected(same_family):
    cert, _ = _pair(ed25519.Ed25519PrivateKey.generate())
    _, key = _pair(ed25519.Ed25519PrivateKey.generate() if same_family else _rsa())
    result = certificate.validate_certificate_pair(cert, key)
    assert not result.is_valid
    assert result.errors == ['Certificate and private key do not match.']


def test_unsupported_key_family_does_not_gain_acceptance():
    cert, key = _pair(dsa.generate_private_key(key_size=2048))
    assert not certificate.validate_certificate_pair(cert, key).is_valid


@pytest.mark.parametrize('case', ['bad_certificate', 'bad_private_key', 'encrypted_key', 'expired'])
def test_expected_input_failures_are_bounded(case):
    cert, key = _pair(_rsa(), encrypted=case == 'encrypted_key', expired=case == 'expired')
    expected = 'Private key cannot be parsed as an unencrypted PEM key.'
    if case == 'bad_certificate':
        cert = b'marker_not_a_certificate'
        expected = 'Certificate cannot be parsed as a valid PEM X.509 certificate.'
    elif case == 'bad_private_key':
        key = b'marker_not_a_key'
    elif case == 'expired':
        expected = 'Certificate is already expired.'
    result = certificate.validate_certificate_pair(cert, key)
    assert not result.is_valid
    assert result.errors == [expected]


def test_unexpected_crypto_failure_is_rejected_without_pem_details(monkeypatch, caplog):
    cert, key = _pair(ed25519.Ed25519PrivateKey.generate())
    matcher = Mock(side_effect=LookupError('pem-detail-marker'))
    monkeypatch.setattr(certificate, '_public_key_matches_certificate', matcher)
    result = certificate.validate_certificate_pair(cert, key)
    matcher.assert_called_once()
    assert not result.is_valid
    assert result.parsed_certificate is None
    assert result.errors == ['Certificate/key match validation failed due to an internal validation error.']
    assert 'pem-detail-marker' not in repr(result) + caplog.text


def test_bulk_rotation_does_not_reach_kubernetes_on_internal_validation_fault(monkeypatch):
    from flask import Flask

    from app.kubernetes.governance.tls_certificates import updates

    pair = _pair(ed25519.Ed25519PrivateKey.generate())
    monkeypatch.setattr(updates, 'read_uploaded_pair', lambda _files: pair)
    monkeypatch.setattr(certificate, '_public_key_matches_certificate', Mock(side_effect=RuntimeError('internal')))
    patch = Mock()
    resolve = Mock()
    monkeypatch.setattr(updates, 'patch_tls_secret', patch)
    monkeypatch.setattr(updates, '_selected_tls_targets', resolve)
    with Flask(__name__).app_context():
        result = updates.apply_bulk_update({}, [1])
    assert result['status'] == 'failed'
    assert result['provider_updated_count'] == 0
    patch.assert_not_called()
    resolve.assert_not_called()
