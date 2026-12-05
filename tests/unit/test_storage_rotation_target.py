"""Same-destination rotation uses verified previous trust, not credentials."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.artifact_storage import database_cutover as cutover


def test_missing_prior_exact_generation_denied(monkeypatch):
    db = Mock()
    db.session.scalars.return_value.first.return_value = None
    monkeypatch.setattr(cutover, 'db', db)
    row = SimpleNamespace(
        id=2,
        endpoint_url='https://objects.example.invalid',
        bucket='archive-bucket',
        region='us-east-1',
        prefix='archives',
        force_path_style=True,
    )
    with pytest.raises(ValueError, match='No verified identical'):
        cutover._prior_custodied_target('archive', row)


def test_prior_trust_is_requalified_without_loading_credentials(monkeypatch):
    previous = SimpleNamespace(approved_ca_bundle=b'public-ca')
    db = Mock()
    db.session.scalars.return_value.first.return_value = previous
    monkeypatch.setattr(cutover, 'db', db)
    qualify = Mock()
    monkeypatch.setattr(cutover, 'custodied_generation_digest', qualify)
    row = SimpleNamespace(
        id=2,
        endpoint_url='https://objects.example.invalid',
        bucket='archive-bucket',
        region='us-east-1',
        prefix='archives',
        force_path_style=True,
    )
    assert cutover._prior_custodied_target('archive', row) == b'public-ca'
    qualify.assert_called_once_with('archive', previous)
