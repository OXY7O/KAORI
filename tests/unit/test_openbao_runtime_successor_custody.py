"""Create-only successor custody candidate with synthetic adapters."""

import errno
import json
import os
import stat
from asyncio import CancelledError
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_successor_custody as custody
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import RuntimeExpiryObservation
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import ConsumerExpiry
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    IssuedDelivery,
    SuccessorStagingEvidence,
    stage_file_successors,
)

CLUSTER = '12345678-1234-4234-9234-123456789abc'
CONSUMER = 'ldap-workspace'
REF = 'a' * 64


@pytest.fixture
def candidate(tmp_path):
    tmp_path.chmod(0o700)
    now = datetime.now(UTC)
    prior = ConsumerExpiry(
        CONSUMER,
        'ldap-1',
        CLUSTER,
        REF,
        RuntimeExpiryObservation('ldap-1', CLUSTER, REF, now, now + timedelta(hours=6, minutes=30)),
    )

    def issue(consumer, ref):
        assert (tmp_path / 'ldap-1.pending' / f'{consumer}.requested.json').is_file()
        return IssuedDelivery('synthetic-successor', 'synthetic-accessor')

    def verify(consumer, ref, delivery):
        assert delivery.accessor == 'synthetic-accessor'
        observed = datetime.now(UTC)
        return RuntimeExpiryObservation('ldap-1', CLUSTER, ref, observed, observed + timedelta(hours=24))

    return {
        'root': tmp_path,
        'scope': 'ldap-1',
        'cluster_id': CLUSTER,
        'evidence': SuccessorStagingEvidence(
            expected={CONSUMER: REF},
            prior=(prior,),
            prior_accessors={CONSUMER: 'old-accessor'},
            execution_budget=timedelta(hours=1),
        ),
        'issue': Mock(side_effect=issue),
        'verify': Mock(side_effect=verify),
    }


def test_create_only_staged_generation(candidate):
    assert 'old-accessor' not in repr(candidate['evidence'])
    result = stage_file_successors(**candidate)
    pending = candidate['root'] / 'ldap-1.pending'
    receipt = json.loads((pending / 'staged.json').read_text())
    assert receipt['generation_ref'] == result.generation_ref
    assert 'synthetic-successor' not in (pending / 'staged.json').read_text()
    assert 'synthetic' not in repr(result)
    assert (pending / f'{CONSUMER}.secret-id').stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match='preserve pending custody'):
        stage_file_successors(**candidate)
    assert candidate['issue'].call_count == 1


def test_ambiguous_issue_is_not_retried(candidate):
    candidate['issue'].side_effect = RuntimeError('private response')
    for _ in range(2):
        with pytest.raises(ValueError, match='preserve pending custody') as exc:
            stage_file_successors(**candidate)
        assert 'private response' not in str(exc.value)
    pending = candidate['root'] / 'ldap-1.pending'
    assert (pending / f'{CONSUMER}.requested.json').is_file()
    assert not (pending / 'staged.json').exists()
    assert candidate['issue'].call_count == 1


def test_failed_native_verification_preserves_private_custody(candidate):
    candidate['verify'].side_effect = RuntimeError('private error')
    with pytest.raises(ValueError, match='preserve pending custody'):
        stage_file_successors(**candidate)
    pending = candidate['root'] / 'ldap-1.pending'
    assert (pending / f'{CONSUMER}.private.json').is_file()
    assert (pending / f'{CONSUMER}.secret-id').is_file()
    assert not (pending / 'staged.json').exists()


def test_insecure_root_denied_before_issuance(candidate):
    candidate['root'].chmod(0o755)
    with pytest.raises(ValueError, match='preserve pending custody'):
        stage_file_successors(**candidate)
    candidate['issue'].assert_not_called()


def test_registration_not_file_staged(candidate):
    candidate['scope'] = 'registration'
    with pytest.raises(ValueError, match='preserve pending custody'):
        stage_file_successors(**candidate)
    candidate['issue'].assert_not_called()


@pytest.mark.parametrize('failure_type', [ValueError, CancelledError])
def test_open_root_closes_unreturned_descriptor(tmp_path, monkeypatch, failure_type):
    tmp_path.chmod(0o700)
    interrupted = failure_type('synthetic verification failure')
    opened = []

    def fail_validation(fd):
        assert stat.S_ISDIR(os.fstat(fd).st_mode)
        opened.append(fd)
        raise interrupted

    monkeypatch.setattr(custody, '_private_directory', fail_validation)
    try:
        with pytest.raises(failure_type) as raised:
            custody._open_root(tmp_path, CLUSTER)
        assert raised.value is interrupted
        assert len(opened) == 1
        with pytest.raises(OSError) as closed:
            os.fstat(opened[0])
        assert closed.value.errno == errno.EBADF
    finally:
        for fd in opened:
            try:
                os.close(fd)
            except OSError as exc:
                if exc.errno != errno.EBADF:
                    raise


def test_open_root_transfers_descriptor_to_caller_only_after_validation(tmp_path):
    tmp_path.chmod(0o700)
    fd = custody._open_root(tmp_path, CLUSTER)
    try:
        assert os.fstat(fd).st_ino == tmp_path.stat().st_ino
    finally:
        os.close(fd)
