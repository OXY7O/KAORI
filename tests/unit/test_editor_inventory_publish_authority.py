from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes import editor_inventory_publish_authority as authority
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import (
    PublicationDispatch,
    PublicationIntent,
    PublisherScope,
)

NOW = datetime(2026, 12, 20, 12, 50, tzinfo=UTC)
SCOPE = PublisherScope('c4aaae88-0a9c-49d8-95a3-a38b48f46763', 2, 1, 1000, 1201)
INTENT = PublicationIntent(
    'df78984f-e604-4c61-b339-3f5e5a5fc190', PublicationDispatch(SCOPE, 7, 125), 'a' * 64, NOW + timedelta(minutes=4)
)


@pytest.mark.parametrize(
    'case',
    [
        'valid',
        'wrong_signature',
        'actor',
        'connection',
        'cluster',
        'review',
        'fingerprint',
        'provider',
        'operation',
        'expired',
        'too_long',
        'future',
        'wrong_schema',
        'noncanonical',
        'missing',
        'review_expiry',
    ],
)
def test_editor_grant_binds_exact_current_inventory(case, monkeypatch):
    key = Ed25519PrivateKey.generate()
    signed_key = Ed25519PrivateKey.generate() if case == 'wrong_signature' else key
    payload = {
        'schema': 'kaori.inventory.editor_publication_grant.v1',
        'actor': 7,
        'connection': 2,
        'provider': 1,
        'cluster': SCOPE.cluster,
        'review_event': 125,
        'fingerprint': INTENT.fingerprint,
        'operation': INTENT.operation,
        'issued_at': (NOW - timedelta(seconds=15)).isoformat(),
        'expires_at': (NOW + timedelta(minutes=2)).isoformat(),
    }
    replacements = {
        'actor': 8,
        'connection': 3,
        'cluster': '7c4777dc-ce2c-4bde-be74-a14cdc013218',
        'review': 126,
        'fingerprint': 'b' * 64,
        'provider': 2,
        'operation': 'fed23294-e3fb-4736-8a2a-469e449919eb',
        'wrong_schema': 'kaori.inventory.enroll.v1',
        'expired': NOW.isoformat(),
        'too_long': (NOW + timedelta(minutes=8)).isoformat(),
        'future': (NOW + timedelta(seconds=10)).isoformat(),
    }
    if case in replacements:
        field = {
            'review': 'review_event',
            'wrong_schema': 'schema',
            'expired': 'expires_at',
            'too_long': 'expires_at',
            'future': 'issued_at',
        }.get(case, case)
        payload[field] = replacements[case]
    raw = canonical_statement(
        {
            'payload': payload,
            'signature': signed_key.sign(canonical_statement(payload)).hex(),
        }
    )
    if case == 'noncanonical':
        raw += b'\n'
    files = {
        'editor-publish-reviewer.pub': key.public_key().public_bytes_raw().hex().encode(),
        f'editor-publish-{INTENT.operation}.json': raw,
    }
    if case == 'missing':
        del files[f'editor-publish-{INTENT.operation}.json']
    monkeypatch.setattr(authority, 'read_authority_file', lambda root, name, **kwargs: files.get(name))
    intent = replace(INTENT, expires=NOW + timedelta(seconds=30)) if case == 'review_expiry' else INTENT
    assert (authority.editor_publication_deadline(intent, now=NOW, directory=Path('/independent')) is not None) == (
        case == 'valid'
    )


@pytest.mark.parametrize('mode', ['native', 'editor_refused', 'editor_signed'])
def test_writer_checks_editor_grant_before_reserving_or_publishing(mode, monkeypatch):
    from scripts import inventory_native_publish as writer

    called = []
    deadline = NOW + timedelta(seconds=30)
    monkeypatch.setattr(writer, 'resolve_operation', lambda dispatch: (INTENT, object()))
    monkeypatch.setattr(
        writer, 'editor_publication_deadline', lambda intent, **kwargs: deadline if mode == 'editor_signed' else None
    )
    monkeypatch.setattr(writer, '_reserve', lambda path, operation: called.append(('reserve', operation)))
    monkeypatch.setattr(
        writer, 'publish_once', lambda intent, scope, transport: called.append(('publish', intent.expires))
    )
    args = (INTENT.dispatch, Path('/writer'), object())
    if mode == 'editor_refused':
        with pytest.raises(ValueError, match='Independent inventory publication grant'):
            writer.process_dispatch(*args, require_editor_grant=True)
        assert not called
    else:
        writer.process_dispatch(*args, require_editor_grant=mode == 'editor_signed')
        assert called == [
            ('reserve', INTENT.operation),
            ('publish', deadline if mode == 'editor_signed' else INTENT.expires),
        ]


@pytest.mark.parametrize('case', ['ready', 'expired', 'attempted', 'invalid-review'])
def test_status_is_readonly_and_requires_current_grant(monkeypatch, tmp_path, case):
    from scripts import inventory_native_publish as writer

    def resolve(_):
        if case == 'invalid-review':
            raise ValueError('review expired')
        return INTENT, object()

    monkeypatch.setattr(writer, 'resolve_operation', resolve)
    monkeypatch.setattr(writer, 'editor_publication_deadline', lambda *a, **kw: None if case == 'expired' else NOW)
    monkeypatch.setattr(writer, '_reserve', lambda *a: pytest.fail('status may not reserve'))
    monkeypatch.setattr(writer, 'publish_once', lambda *a: pytest.fail('status may not write'))
    if case == 'attempted':
        (tmp_path / (INTENT.operation + '.attempted')).write_text('attempted')
    assert writer.dispatch_ready(INTENT.dispatch, tmp_path, require_editor_grant=True) is (case == 'ready')
    assert len(list(tmp_path.iterdir())) == (1 if case == 'attempted' else 0)
