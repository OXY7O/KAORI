import pytest

from scripts.devcontainer import inventory_editor_reviewer_credential as credential


def test_enrollment_stores_only_verifier_and_never_overwrites(tmp_path):
    tmp_path.chmod(0o700)
    secret = b'local-only-test-password-1234'
    assert not credential.reviewer_credential_enrolled(tmp_path)
    credential.enroll_reviewer_credential(tmp_path, secret, secret)
    assert credential.reviewer_credential_enrolled(tmp_path)
    assert credential.verify_reviewer_credential(tmp_path, secret)
    assert not credential.verify_reviewer_credential(tmp_path, b'wrong-password-long-enough')
    data = (tmp_path / 'reviewer-credential.json').read_bytes()
    assert secret not in data
    assert (tmp_path / 'reviewer-credential.json').stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match='already enrolled'):
        credential.enroll_reviewer_credential(tmp_path, secret, secret)
    assert (tmp_path / 'reviewer-credential.json').read_bytes() == data


def test_enrollment_rejects_mismatch_and_unsafe_custody(tmp_path):
    tmp_path.chmod(0o700)
    with pytest.raises(ValueError, match='match'):
        credential.enroll_reviewer_credential(tmp_path, b'local-only-test-password-1234', b'different-password-1234')
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match='protected'):
        credential.enroll_reviewer_credential(
            tmp_path, b'local-only-test-password-1234', b'local-only-test-password-1234'
        )
    assert not (tmp_path / 'reviewer-credential.json').exists()
