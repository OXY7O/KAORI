"""MinIO per-operation trust; no environment CA authority."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from urllib.parse import urlsplit

from app.integrations.storage.object_storage.providers.minio.contracts import MinioConnectionError
from app.security.public_ca import scoped_public_ca


@contextmanager
def minio_tls_verify(endpoint: str, verify_ssl: bool, tls_ca_pem: str | None = None) -> Iterator[bool | str]:
    """Use only the exact submitted or committed CA for this operation."""
    if tls_ca_pem is None:
        yield verify_ssl
        return
    if not verify_ssl or urlsplit(endpoint).scheme != 'https':
        raise MinioConnectionError('Custom CA requires verified HTTPS.')
    with ExitStack() as stack:
        try:
            verify = stack.enter_context(scoped_public_ca(tls_ca_pem))
        except (OSError, UnicodeError, ValueError) as exc:
            raise MinioConnectionError('Configured MinIO public CA is invalid or unavailable.') from exc
        # Provider I/O errors retain their original transport classification.
        yield verify
