"""Exact external origin contract (#5948); no outbound request."""

import pytest

from app.integrations.origin_approval import canonical_external_origin, require_origin_revision


@pytest.mark.parametrize(
    ('value', 'expected'),
    [
        ('https://Harbor.example.internal:443/', 'https://harbor.example.internal'),
        ('https://192.168.10.20:8200', 'https://192.168.10.20:8200'),
    ],
)
def test_canonical_origin(value, expected):
    assert canonical_external_origin(value) == expected


@pytest.mark.parametrize(
    'value',
    [
        'http://host.example',
        'https://user@host.example',
        'https://host.example/path',
        'https://host.example?x=1',
        'https://host.example:0',
        'https://127.0.0.1',
        'https://169.254.169.254',
        'https://secret-store:8200',
        'https://localhost',
        'https://2130706433',
        'https://0x7f000001',
        'https://host.example.',
    ],
)
def test_unsafe_origin_denied(value):
    with pytest.raises(ValueError):
        canonical_external_origin(value)


def test_no_environment_fallback_outside_application(monkeypatch):
    monkeypatch.setenv('INTEGRATION_HARBOR_ALLOWED_ORIGINS', 'https://harbor.example.test')
    with pytest.raises(ValueError, match='Independent'):
        require_origin_revision('harbor', 'https://harbor.example.test')
