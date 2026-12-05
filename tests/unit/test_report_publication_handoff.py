"""Synthetic one-shot handoff boundaries; no actual provider or socket."""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from app.reports.storage import publication_handoff as handoff


def authority():
    return {
        'operation': '12345678-1234-1234-1234-123456789abc',
        'cluster': '12345678-1234-1234-1234-123456789abd',
        'actor': 1,
        'web_uid': 1000,
        'writer_uid': 1001,
        'expires': (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
    }


def test_exact_authority_and_distinct_peer():
    data = authority()
    with patch.object(handoff, 'read_authority_file', return_value=json.dumps(data).encode()):
        assert handoff.intent() is not None
    data['writer_uid'] = data['web_uid']
    with patch.object(handoff, 'read_authority_file', return_value=json.dumps(data).encode()):
        assert handoff.intent() is None


def test_expired_or_extended_authority_is_denied():
    for minutes in (-1, 6):
        data = authority()
        data['expires'] = (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat()
        with patch.object(handoff, 'read_authority_file', return_value=json.dumps(data).encode()):
            assert handoff.intent() is None
