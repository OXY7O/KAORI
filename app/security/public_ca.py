"""Bounded certificate-only public CA material shared by connection domains."""

from __future__ import annotations

import re
import ssl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

MAX_PUBLIC_CA_BYTES = 1024 * 1024
_CA_CERTIFICATES = re.compile(
    rb'\s*(?:-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*)+'
)


def validate_public_ca(content: bytes, *, label: str = 'Public CA bundle') -> None:
    """Reject arbitrary PEM objects and require actual trusted CA certificates."""
    if not content or len(content) > MAX_PUBLIC_CA_BYTES or _CA_CERTIFICATES.fullmatch(content) is None:
        raise ValueError(f'{label} must contain only PEM certificates.')
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=content.decode('ascii'))
        if not context.get_ca_certs():
            raise ValueError('No trusted CA certificates.')
    except (OSError, UnicodeError, ValueError) as exc:
        raise ValueError(f'{label} is unqualified.') from exc


@contextmanager
def scoped_public_ca(pem: str | None) -> Iterator[bool | str]:
    """Materialize only qualified per-instance public CA bytes for one operation."""
    if pem is None:
        yield True
        return
    raw = pem.encode('ascii')
    validate_public_ca(raw)
    with TemporaryDirectory(prefix='kaori-provider-ca-') as directory:
        path = Path(directory) / 'ca.pem'
        path.write_bytes(raw)
        yield str(path)

