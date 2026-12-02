"""MinIO-only optional private CA; never changes global provider trust."""

from __future__ import annotations

import os
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from app.integrations.storage.object_storage.providers.minio.contracts import MinioConnectionError


def minio_tls_verify(endpoint: str, verify_ssl: bool) -> bool | str:
    """Preserve existing legacy selectors; qualify an explicitly configured CA."""
    configured = os.getenv('INTEGRATION_MINIO_CA_BUNDLE', '').strip()
    if not configured or not verify_ssl or urlsplit(endpoint).scheme != 'https':
        return verify_ssl
    path = Path(configured)
    try:
        if not path.is_absolute() or not path.is_file():
            raise ValueError('invalid CA path')
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cafile=str(path))
        if not context.get_ca_certs():
            raise ValueError('no CA certificates')
    except (OSError, ValueError) as exc:
        raise MinioConnectionError('Configured MinIO CA bundle is unavailable or invalid.') from exc
    return str(path)
