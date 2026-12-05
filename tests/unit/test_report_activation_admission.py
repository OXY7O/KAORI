"""Synthetic activation admission evidence and independent file contracts."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    'report_activation_admission', ROOT / 'deploy/server/report-activation-admission.py'
)
assert spec and spec.loader
admission = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admission)


def test_receipt_must_match_and_be_current():
    now = datetime(2026, 11, 30, 0, 0, tzinfo=UTC)
    raw = 'binding 2026-11-30T00:00:00Z\n'
    assert admission.receipt_current(raw, 'binding', now)
    assert not admission.receipt_current(raw, 'other', now)
    assert not admission.receipt_current(raw, 'binding', now + timedelta(minutes=11))
    assert not admission.receipt_current(raw, 'binding', now - timedelta(seconds=1))


def test_reader_delivery_must_be_distinct_and_private(tmp_path):
    paths = [tmp_path / str(i) for i in range(4)]
    for i, path in enumerate(paths):
        path.write_text(f'synthetic-{i}\n')
        path.chmod(0o600)
    assert admission.distinct_readers(paths)
    paths[-1].write_bytes(paths[0].read_bytes())
    assert not admission.distinct_readers(paths)
    paths[-1].unlink()
    paths[-1].symlink_to(paths[0])
    with pytest.raises(OSError):
        admission.distinct_readers(paths)


def test_activation_staging_does_not_modify_active_profile():
    source = (
        (ROOT / 'deploy/server/native-report-candidate.sh')
        .read_text()
        .split('stage_native_report_activation() {', 1)[1]
        .split('activate_native_report() {', 1)[0]
    )
    assert 'run --rm' in source
    assert 'report-activation-staged' in source
    assert 'Local remains active' in source
    assert 'mv ' not in source


def test_jwt_readers_compare_public_identity_not_pem_format(tmp_path):
    paths = [tmp_path / str(i) for i in range(4)]
    keys = [rsa.generate_private_key(public_exponent=65537, key_size=3072) for _ in paths]
    for path, key in zip(paths, keys, strict=True):
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        path.chmod(0o600)
    assert admission.distinct_readers(paths, jwt=True)
    paths[-1].write_bytes(paths[0].read_bytes() + b'\n')
    assert not admission.distinct_readers(paths, jwt=True)


def test_active_transition_requires_staged_evidence_and_preserves_old_profile():
    report = (ROOT / 'deploy/server/native-report-candidate.sh').read_text()
    archive = (
        (ROOT / 'deploy/server/native-archive-candidate.sh').read_text().split('activate_native_archive() {', 1)[1]
    )
    report_action, transition = report.split('commit_native_storage_activation() {', 1)
    for action in (report_action.split('activate_native_report() {', 1)[1], archive):
        assert action.index('receipt "$receipt"') < action.index('commit_native_storage_activation ')
    assert transition.index('record "$pending_activation"') < transition.index('  drain')
    assert transition.index('  drain') < transition.index('mv -T -- "$new_profile"')
    assert transition.index('verify_before_beat') < transition.index('--force-recreate beat')
    assert (
        transition.index('verify_all')
        < transition.index('record "$KAORI_STATE_DIR/$domain-activation-committed"')
        < transition.index('rm -- "$pending_activation"')
    )
