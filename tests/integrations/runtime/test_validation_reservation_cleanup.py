"""Exercise pre-dispatch validation reservation ownership without live services."""

from asyncio import CancelledError
from unittest.mock import Mock

import pytest

from app.integrations.validation import state


@pytest.mark.parametrize('outcome', ('ready', 'ordinary-failure', 'cancelled', 'cancelled-after-owner-change'))
def test_pre_dispatch_reservation_metadata_boundary(monkeypatch: pytest.MonkeyPatch, outcome: str) -> None:
    task_id = 'fixture-task'
    replacement = 'fixture-replacement'
    lock_key = f'{state.VALIDATION_LOCK_PREFIX}fixture:validate:7:3'
    conflict_key = f'{state.VALIDATION_LOCK_PREFIX}fixture:refresh:7'
    owners: dict[str, str] = {}
    release_attempts: list[tuple[str, str]] = []

    def evaluate(script: str, key_count: int, key: str, *args: str) -> int:
        if script == state._CLAIM_SCRIPT:
            assert key_count == 2
            assert (key, *args) == (lock_key, conflict_key, task_id, '300')
            owners[key] = task_id
            return 1
        assert script == state._COMPARE_DELETE_SCRIPT
        assert key_count == 1
        (owner,) = args
        release_attempts.append((key, owner))
        if owners.get(key) != owner:
            return 0
        del owners[key]
        return 1

    client = Mock()
    client.eval.side_effect = evaluate
    client.get.side_effect = owners.get
    metadata = {'fixture': True}
    failure = RuntimeError('synthetic metadata failure') if outcome == 'ordinary-failure' else CancelledError()

    def persist_metadata(**kwargs) -> None:
        assert kwargs == {'task_id': task_id, 'metadata': metadata}
        assert owners == {lock_key: task_id}
        if outcome == 'ready':
            return
        if outcome == 'cancelled-after-owner-change':
            owners[lock_key] = replacement
        raise failure

    monkeypatch.setattr(state, '_redis_client', lambda: client)
    monkeypatch.setattr(state, '_lock_ttl_seconds', lambda: 300)
    monkeypatch.setattr(state, 'store_validation_metadata', persist_metadata)

    def claim() -> bool:
        return state.claim_validation_job(
            task_id=task_id,
            integration_type='fixture',
            operation='validate',
            integration_instance_id=7,
            binding_id=3,
            metadata=metadata,
            conflicting_operations=('refresh',),
        )

    if outcome == 'ready':
        assert claim()
        assert owners == {lock_key: task_id}
        assert release_attempts == []
        return

    with pytest.raises(type(failure)) as raised:
        claim()
    assert raised.value is failure
    assert release_attempts == [(lock_key, task_id)]
    assert owners == ({lock_key: replacement} if outcome == 'cancelled-after-owner-change' else {})
