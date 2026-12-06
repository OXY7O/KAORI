from __future__ import annotations

import base64
import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple

from app.kubernetes.governance.tls_certificates.constants import (
    TLS_DEFAULT_CRITICAL_WINDOW_DAYS,
    TLS_DEFAULT_RENEWAL_WINDOW_DAYS,
    TLS_STATUS_CRITICAL,
    TLS_STATUS_EXPIRED,
    TLS_STATUS_HEALTHY,
    TLS_STATUS_WARNING,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TLSValidityPolicy:
    renewal_window_days: int = TLS_DEFAULT_RENEWAL_WINDOW_DAYS
    critical_window_days: int = TLS_DEFAULT_CRITICAL_WINDOW_DAYS

    def __post_init__(self) -> None:
        renewal = max(int(self.renewal_window_days), 1)
        critical = max(min(int(self.critical_window_days), renewal), 1)
        object.__setattr__(self, 'renewal_window_days', renewal)
        object.__setattr__(self, 'critical_window_days', critical)


@dataclass(frozen=True)
class ParsedCertificate:
    common_name: str | None
    issuer: str | None
    serial_number: str
    fingerprint_sha256: str
    dns_names: list[str]
    not_before: datetime
    not_after: datetime
    days_remaining: int
    status: str
    risk_level: str


@dataclass(frozen=True)
class CertificatePairValidation:
    is_valid: bool
    parsed_certificate: ParsedCertificate | None
    errors: list[str]
    warnings: list[str]


class _CryptoModules(NamedTuple):
    x509: Any
    unsupported_algorithm: type[Exception]
    hashes: Any
    serialization: Any
    ec: Any
    ed25519: Any
    ed448: Any
    rsa: Any


def validity_policy_from_config(config: Mapping[str, Any] | None = None) -> TLSValidityPolicy:
    source = config or {}
    return TLSValidityPolicy(
        renewal_window_days=int(source.get('TLS_CERTIFICATE_RENEWAL_WINDOW_DAYS', TLS_DEFAULT_RENEWAL_WINDOW_DAYS)),
        critical_window_days=int(source.get('TLS_CERTIFICATE_CRITICAL_WINDOW_DAYS', TLS_DEFAULT_CRITICAL_WINDOW_DAYS)),
    )


def _load_crypto() -> _CryptoModules:
    """Import cryptography lazily so Flask can boot and migrations can run."""
    try:
        from cryptography import x509
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, ed448, ed25519, rsa
    except ModuleNotFoundError as exc:
        if exc.name == 'cryptography':
            raise RuntimeError(
                "TLS Certificates requires the 'cryptography' package. Install it with: pip install cryptography"
            ) from exc
        raise
    return _CryptoModules(
        x509=x509,
        unsupported_algorithm=UnsupportedAlgorithm,
        hashes=hashes,
        serialization=serialization,
        ec=ec,
        ed25519=ed25519,
        ed448=ed448,
        rsa=rsa,
    )


def _ensure_aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def classify_certificate_validity(
    not_after: datetime,
    *,
    now: datetime | None = None,
    policy: TLSValidityPolicy | None = None,
) -> tuple[int, str, str]:
    policy = policy or TLSValidityPolicy()
    expires_at = _ensure_aware(not_after)
    evaluated_at = _ensure_aware(now or datetime.now(UTC))
    remaining_seconds = (expires_at - evaluated_at).total_seconds()
    days_remaining = math.ceil(remaining_seconds / 86400)

    if expires_at <= evaluated_at:
        return days_remaining, TLS_STATUS_EXPIRED, 'critical'
    if remaining_seconds <= policy.critical_window_days * 86400:
        return days_remaining, TLS_STATUS_CRITICAL, 'critical'
    if remaining_seconds <= policy.renewal_window_days * 86400:
        return days_remaining, TLS_STATUS_WARNING, 'warning'
    return days_remaining, TLS_STATUS_HEALTHY, 'healthy'


def parse_certificate(
    cert_bytes: bytes,
    *,
    policy: TLSValidityPolicy | None = None,
    now: datetime | None = None,
) -> ParsedCertificate:
    crypto = _load_crypto()
    certificate = crypto.x509.load_pem_x509_certificate(cert_bytes)
    return _describe_certificate(certificate, crypto=crypto, policy=policy, now=now)


def _describe_certificate(
    certificate: Any,
    *,
    crypto: _CryptoModules,
    policy: TLSValidityPolicy | None = None,
    now: datetime | None = None,
) -> ParsedCertificate:
    policy = policy or TLSValidityPolicy()

    common_name = None
    common_name_attributes = certificate.subject.get_attributes_for_oid(crypto.x509.NameOID.COMMON_NAME)
    if common_name_attributes:
        common_name = common_name_attributes[0].value

    issuer = ', '.join(attribute.rfc4514_string() for attribute in certificate.issuer)

    dns_names: list[str] = []
    try:
        san = certificate.extensions.get_extension_for_class(crypto.x509.SubjectAlternativeName)
        dns_names = list(san.value.get_values_for_type(crypto.x509.DNSName))
    except crypto.x509.ExtensionNotFound:
        dns_names = []

    not_before_value = getattr(certificate, 'not_valid_before_utc', None) or certificate.not_valid_before
    not_after_value = getattr(certificate, 'not_valid_after_utc', None) or certificate.not_valid_after
    not_before = _ensure_aware(not_before_value)
    not_after = _ensure_aware(not_after_value)
    days_remaining, status, risk_level = classify_certificate_validity(
        not_after,
        now=now,
        policy=policy,
    )

    return ParsedCertificate(
        common_name=common_name,
        issuer=issuer or None,
        serial_number=format(certificate.serial_number, 'x'),
        fingerprint_sha256=certificate.fingerprint(crypto.hashes.SHA256()).hex(),
        dns_names=dns_names,
        not_before=not_before,
        not_after=not_after,
        days_remaining=days_remaining,
        status=status,
        risk_level=risk_level,
    )


class ObservedCertificateFormatError(ValueError):
    """A public certificate value from provider evidence cannot be parsed."""


def parse_observed_certificate(value: str, *, policy: TLSValidityPolicy | None = None) -> ParsedCertificate:
    if not isinstance(value, str):
        raise ObservedCertificateFormatError('Secret tls.crt is not base64-encoded certificate text.')
    try:
        cert_bytes = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ObservedCertificateFormatError('Secret tls.crt is not valid base64.') from exc

    crypto = _load_crypto()
    try:
        return parse_certificate(cert_bytes, policy=policy)
    except (ValueError, crypto.x509.DuplicateExtension, crypto.x509.UnsupportedGeneralNameType) as exc:
        raise ObservedCertificateFormatError('Secret tls.crt is not a valid PEM X.509 certificate.') from exc


def _public_key_matches_certificate(certificate: Any, private_key: Any, *, crypto: _CryptoModules) -> bool:
    supported_keys = (
        crypto.rsa.RSAPrivateKey,
        crypto.ec.EllipticCurvePrivateKey,
        crypto.ed25519.Ed25519PrivateKey,
        crypto.ed448.Ed448PrivateKey,
    )
    if not isinstance(private_key, supported_keys):
        return False
    encoding = crypto.serialization.Encoding.DER
    public_format = crypto.serialization.PublicFormat.SubjectPublicKeyInfo
    actual = private_key.public_key().public_bytes(encoding, public_format)
    expected = certificate.public_key().public_bytes(encoding, public_format)
    return actual == expected


def _validate_certificate_pair(
    cert_bytes: bytes,
    key_bytes: bytes,
    *,
    policy: TLSValidityPolicy | None,
) -> CertificatePairValidation:
    errors: list[str] = []
    warnings: list[str] = []
    parsed: ParsedCertificate | None = None
    cert = private_key = None

    if not cert_bytes:
        errors.append('Certificate file is required.')
    if not key_bytes:
        errors.append('Private key file is required.')
    if errors:
        return CertificatePairValidation(False, None, errors, warnings)

    crypto = _load_crypto()
    try:
        cert = crypto.x509.load_pem_x509_certificate(cert_bytes)
        parsed = _describe_certificate(cert, crypto=crypto, policy=policy)
    except (ValueError, crypto.x509.DuplicateExtension, crypto.x509.UnsupportedGeneralNameType):
        errors.append('Certificate cannot be parsed as a valid PEM X.509 certificate.')

    try:
        private_key = crypto.serialization.load_pem_private_key(key_bytes, password=None)
    except (ValueError, TypeError, crypto.unsupported_algorithm):
        errors.append('Private key cannot be parsed as an unencrypted PEM key.')

    if not errors:
        try:
            if not _public_key_matches_certificate(cert, private_key, crypto=crypto):
                errors.append('Certificate and private key do not match.')
        except (ValueError, crypto.unsupported_algorithm):
            errors.append('Certificate and private key cannot be matched using a supported public key.')

    if parsed and parsed.status == TLS_STATUS_EXPIRED:
        errors.append('Certificate is already expired.')

    if parsed and not parsed.dns_names and not parsed.common_name:
        warnings.append('Certificate does not expose SAN DNS names or a Common Name.')

    return CertificatePairValidation(not errors, parsed, errors, warnings)


def validate_certificate_pair(
    cert_bytes: bytes,
    key_bytes: bytes,
    *,
    policy: TLSValidityPolicy | None = None,
) -> CertificatePairValidation:
    try:
        return _validate_certificate_pair(cert_bytes, key_bytes, policy=policy)
    except Exception as exc:
        # Intentional final fail-closed boundary shared by preview, create,
        # and rotation. Never forward an exception that could embed PEM data.
        logger.error('TLS certificate pair validation could not complete (%s).', type(exc).__name__)
        return CertificatePairValidation(
            False, None, ['Certificate/key match validation failed due to an internal validation error.'], []
        )


def hostname_matches_pattern(hostname: str, pattern: str) -> bool:
    hostname = hostname.lower().strip()
    pattern = pattern.lower().strip()

    if not hostname or not pattern:
        return False

    if pattern == hostname:
        return True

    if pattern.startswith('*.'):
        suffix = pattern[1:]
        if not hostname.endswith(suffix):
            return False
        wildcard_label = hostname[: -len(suffix)]
        return bool(wildcard_label) and '.' not in wildcard_label

    return False


def certificate_identity_patterns(
    dns_names: Iterable[str] | None,
    common_name: str | None,
) -> list[str]:
    patterns = [item for item in (dns_names or []) if item]
    if not patterns and common_name:
        patterns.append(common_name)
    return patterns


def matching_certificate_pattern(
    hostname: str,
    dns_names: Iterable[str] | None,
    common_name: str | None,
) -> str | None:
    for pattern in certificate_identity_patterns(dns_names, common_name):
        if hostname_matches_pattern(hostname, pattern):
            return pattern
    return None


def find_uncovered_hosts(hosts: Iterable[str], parsed_certificate: ParsedCertificate) -> list[str]:
    uncovered: list[str] = []
    for host in sorted({item for item in hosts if item}):
        if matching_certificate_pattern(host, parsed_certificate.dns_names, parsed_certificate.common_name) is None:
            uncovered.append(host)
    return uncovered
