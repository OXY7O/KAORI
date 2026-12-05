"""Exact HTTPS S3 origin guard for candidate and committed transport.

Check every Botocore prepared request, including redirect/retry requests.
This constrains URL origin; deployment DNS and network egress are separate
authority and must exclude aliasing and unapproved destinations.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit


def https_origin(value: str, *, endpoint: bool = False) -> tuple[str, int]:
    if not isinstance(value, str) or not value or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value):
        raise ValueError('Storage HTTPS origin is unqualified.')
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise ValueError('Storage HTTPS origin is unqualified.') from exc
    if (
        parsed.scheme != 'https'
        or not hostname
        or not hostname.isascii()
        or hostname == 'localhost'
        or hostname.endswith('.localhost')
        or hostname.endswith('.')
        or '%' in hostname
        or '\\' in parsed.netloc
        or '@' in parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or (endpoint and (parsed.path not in ('', '/') or parsed.query))
        or port == 0
    ):
        raise ValueError('Storage HTTPS origin is unqualified.')
    _require_qualified_hostname(hostname)
    return hostname.lower(), port or 443


def _require_qualified_hostname(hostname: str) -> None:
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        if not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in hostname.split('.')):
            raise ValueError('Storage HTTPS hostname is unqualified.') from None
        # Reject alternate numeric IPv4 encodings accepted by some resolvers.
        if re.fullmatch(r'[0-9.]+', hostname) or any(label.startswith('0x') for label in hostname.split('.')):
            raise ValueError('Storage HTTPS hostname is unqualified.')
    else:
        if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast:
            raise ValueError('Storage HTTPS address is unqualified.')
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            raise ValueError('Storage HTTPS address is unqualified.')


class ExactS3Origin:
    def __init__(self, endpoint: str, bucket: str, *, path_style: bool) -> None:
        host, port = https_origin(endpoint, endpoint=True)
        if not re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]', bucket):
            raise ValueError('Storage bucket is unqualified.')
        self._origins = {(host, port)}
        if not path_style:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                # SDK can use the bucket host or fall back to path addressing
                # for dotted bucket names; both are within the approved origin.
                self._origins.add(https_origin(f'https://{bucket}.{host}:{port}', endpoint=True))

    def before_send(self, request: Any, **kwargs: object) -> None:
        if https_origin(request.url) not in self._origins:
            raise ValueError('Storage request differs from the approved HTTPS origin.')
