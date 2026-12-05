"""LDAP administrative form disallows plaintext even under legacy dev override (#2908)."""

import pytest
from flask import Flask
from wtforms.validators import ValidationError

from app.access.identity_providers.forms import IdentityProviderForm, configuration_from_form


@pytest.mark.parametrize(
    ('tls_mode', 'server_uri'),
    [('ldaps', 'ldaps://adds.kaori.cloud:636'), ('starttls', 'ldap://adds.kaori.cloud:389')],
)
def test_encrypted_modes_are_accepted(tls_mode: str, server_uri: str) -> None:
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test-only', WTF_CSRF_ENABLED=False)
    with app.test_request_context():
        form = IdentityProviderForm()
        form.provider_key.data = 'ldap_directory'
        form.server_uri.data = server_uri
        form.tls_mode.data = tls_mode
        form.validate_tls_mode(form.tls_mode)


def test_plaintext_mode_rejected_even_with_development_override() -> None:
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test-only', WTF_CSRF_ENABLED=False, AUTH_LDAP_ALLOW_PLAINTEXT=True)
    with app.test_request_context():
        form = IdentityProviderForm()
        form.provider_key.data = 'ldap_directory'
        form.server_uri.data = 'ldap://adds.kaori.cloud:389'
        form.tls_mode.data = 'plain'
        with pytest.raises(ValidationError, match='supported LDAP TLS mode'):
            form.validate_tls_mode(form.tls_mode)


def test_custom_ca_form_accepts_only_public_certificates() -> None:
    from datetime import UTC, datetime, timedelta
    from io import BytesIO

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Synthetic test CA')])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    app = Flask(__name__)
    app.config.update(SECRET_KEY='test-only', WTF_CSRF_ENABLED=False)
    with app.test_request_context(
        method='POST',
        data={
            'provider_key': 'ldap_directory',
            'ca_trust_mode': 'custom',
            'ca_file': (BytesIO(cert), 'test-ca.pem'),
        },
    ):
        form = IdentityProviderForm()
        form.validate_ca_trust_mode(form.ca_trust_mode)
        assert form.ca_pem.data == cert.decode('ascii')
        configuration = configuration_from_form(form).configuration
        assert configuration['tls_trust_mode'] == 'custom'
        assert configuration['tls_ca_pem'] == cert.decode('ascii')
    with app.test_request_context(
        method='POST',
        data={
            'provider_key': 'ldap_directory',
            'ca_trust_mode': 'custom',
            'ca_file': (BytesIO(b'-----BEGIN PRIVATE KEY-----\nAA==\n-----END PRIVATE KEY-----'), 'bad.pem'),
        },
    ):
        form = IdentityProviderForm()
        with pytest.raises(ValidationError):
            form.validate_ca_trust_mode(form.ca_trust_mode)
        assert not form.ca_pem.data
