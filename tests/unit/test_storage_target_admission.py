"""Independent S3 origin approval is not application ENV configuration."""

import hashlib
import json
from unittest.mock import Mock

import pytest

from app.artifact_storage import target_admission as admission


def _manifest(trust='system'):
    return json.dumps(
        {
            'schema_version': 1,
            'origins': [
                {'origin': 'https://objects.example.invalid:9000', 'trust': trust},
            ],
        }
    ).encode()


def test_exact_origin_approved_without_domain_env(monkeypatch):
    monkeypatch.setattr(admission, 'read_authority_file', Mock(return_value=_manifest()))
    assert admission.require_new_target_trust('https://objects.example.invalid:9000') is None
    with pytest.raises(ValueError, match='outside approved'):
        admission.require_new_target_trust('https://objects.example.invalid')


def test_missing_readonly_authority_denies(monkeypatch):
    monkeypatch.setattr(admission, 'read_authority_file', Mock(return_value=None))
    with pytest.raises(ValueError, match='unavailable'):
        admission.require_new_target_trust('https://objects.example.invalid:9000')


def test_bound_public_ca_matches_authority(monkeypatch):
    ca = b'synthetic-public-ca'
    raw = _manifest({'file': 'objects.pem', 'sha256': hashlib.sha256(ca).hexdigest()})
    monkeypatch.setattr(admission, 'read_authority_file', Mock(side_effect=[raw, ca, raw]))
    assert admission.require_new_target_trust('https://objects.example.invalid:9000') == ca


def test_mismatched_public_ca_denied(monkeypatch):
    raw = _manifest({'file': 'objects.pem', 'sha256': 'a' * 64})
    monkeypatch.setattr(admission, 'read_authority_file', Mock(side_effect=[raw, b'wrong']))
    with pytest.raises(ValueError, match='differs'):
        admission.require_new_target_trust('https://objects.example.invalid:9000')


def test_missing_mount_is_distinct_from_unreadable_existing_mount(monkeypatch, tmp_path):
    monkeypatch.setattr(admission, 'read_authority_file', Mock(return_value=None))
    monkeypatch.setattr(admission, '_AUTHORITY', tmp_path / 'missing')
    with pytest.raises(admission.StorageOutboundPolicyAbsent):
        admission.require_new_target_trust('https://objects.example.invalid:9000')
    (tmp_path / 'missing').mkdir()
    with pytest.raises(ValueError) as error:
        admission.require_new_target_trust('https://objects.example.invalid:9000')
    assert not isinstance(error.value, admission.StorageOutboundPolicyAbsent)
