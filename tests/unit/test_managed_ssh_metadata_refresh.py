"""Metadata refresh before 24-hour freshness expiry, no retry for same generation."""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.mark.parametrize('hours,expected_due', [(1, False), (12, True), (25, True)])
def test_metadata_generation_due_before_existing_24h_limit(authority, hours, expected_due):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_status import collection_status

    issuer, receipt, now, _ = authority
    observed = now - timedelta(hours=hours)
    collection = SimpleNamespace(
        status='ready',
        observed_count=1,
        last_observed_at=observed,
        last_committed_at=observed,
        integration_instance_id=issuer.issuer_instance_id,
        provider_namespace='',
        mount='kaori-automation',
    )
    representation = SimpleNamespace(
        id=1,
        integration_instance_id=issuer.issuer_instance_id,
        provider_namespace='',
        mount='kaori-automation',
        current_version=1,
        last_observed_at=observed,
        observation_status='observed',
        path='ssh-enrollment/' + receipt.record,
    )
    version = SimpleNamespace(
        representation_id=1,
        version=1,
        last_observed_at=observed,
        destroyed=False,
        provider_deletion_time=None,
        provider_created_time=receipt.created_at,
    )
    result = collection_status(issuer, receipt, collection, representation, version, rows=[representation], now=now)
    assert result['due'] is expected_due and len(result['generation']) == 64
    assert (
        collection_status(
            issuer, receipt, collection, representation, version, rows=[representation], now=now + timedelta(minutes=1)
        )['generation']
        == result['generation']
    )

    # Complete inventory qualification and refresh must agree; an unrelated
    # missing or differently observed record invalidates a fresh generation.
    if hours == 1:
        other = SimpleNamespace(
            id=2, last_observed_at=observed, path='other', current_version=1, observation_status='observed'
        )
        collection.observed_count = 2
        incomplete = collection_status(
            issuer, receipt, collection, representation, version, rows=[representation], now=now
        )
        complete = collection_status(
            issuer, receipt, collection, representation, version, rows=[representation, other], now=now
        )
        reordered = collection_status(
            issuer, receipt, collection, representation, version, rows=[other, representation], now=now
        )
        assert incomplete['due'] and not complete['due']
        assert incomplete['generation'] != complete['generation'] == reordered['generation']
        other.last_observed_at -= timedelta(seconds=1)
        drift = collection_status(
            issuer, receipt, collection, representation, version, rows=[representation, other], now=now
        )
        assert drift['due'] and drift['generation'] != complete['generation']


def test_refresh_generation_is_consumed_even_without_completion(tmp_path):
    from scripts.devcontainer.managed_ssh_metadata_refresh_ledger import complete_refresh, reserve_refresh

    tmp_path.chmod(0o700)
    plan = 'a' * 64
    first = reserve_refresh(tmp_path, plan, 'b' * 64)
    with pytest.raises(ValueError, match='Managed SSH metadata'):
        reserve_refresh(tmp_path, plan, 'b' * 64)
    complete_refresh(tmp_path, first, 'c' * 64)
    with pytest.raises(ValueError, match='Managed SSH metadata'):
        reserve_refresh(tmp_path, plan, 'b' * 64)
    assert reserve_refresh(tmp_path, plan, 'c' * 64) != first


def test_status_serializes_snapshot_with_canonical_provider_lock(monkeypatch, authority):  # noqa: F811
    from dataclasses import asdict

    from scripts.devcontainer import managed_ssh_metadata_status as module

    issuer, receipt, now, root = authority
    identity = object()
    scope = object()
    calls = []

    class Session:
        def get(self, model, identifier, *, populate_existing, with_for_update):
            assert model.__name__ == 'IntegrationInstance'
            assert identifier == issuer.issuer_instance_id and populate_existing and with_for_update
            calls.append('provider-lock')
            return identity

        def scalar(self, query):
            calls.append('collection')
            return None

        def scalars(self, query):
            calls.append('rows')
            return SimpleNamespace(all=lambda: [])

        def rollback(self):
            calls.append('rollback')

    monkeypatch.setattr(module, 'db', SimpleNamespace(session=Session()))
    monkeypatch.setattr(module, '_read_authority_file', lambda _: root.public_key().public_bytes_raw().hex().encode())
    monkeypatch.setattr(module, 'verify_install_permit', lambda *a, **k: issuer)
    monkeypatch.setattr(module, 'verify_metadata_permit', lambda *a, **k: object())
    monkeypatch.setattr(module, 'decode', lambda *a: b'fixture')
    monkeypatch.setattr(module, 'resolve_local_inventory_scope', lambda *a: scope)
    monkeypatch.setattr(module, 'require_enrolled_scope', lambda *a: calls.append('scope'))

    def lock_scope(value, *, identity, lock):
        assert value is scope and identity is not None and lock
        calls.append('native-lock')

    monkeypatch.setattr(module, 'require_local_inventory_source', lock_scope, raising=False)
    result = module.status(
        dict(
            schema=module.SCHEMA,
            project=issuer.project,
            source=issuer.source_sha,
            issuer_install='fixture',
            receipt=asdict(receipt),
            permit='fixture',
            identity_pin='a' * 64,
        ),
        now=now,
    )
    assert result['due'] is True
    assert calls == ['provider-lock', 'native-lock', 'scope', 'collection', 'rows', 'rollback']


@pytest.mark.parametrize('failure', ['lost-retirement', 'completion-write'])
def test_refresh_holds_new_fresh_generation_after_uncertainty(tmp_path, monkeypatch, failure):
    from scripts.devcontainer import managed_ssh_metadata_refresh_ledger as ledger
    from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost

    tmp_path.chmod(0o700)
    state = {'generation': 'b' * 64, 'due': True}
    collected = []

    def collect(_prepared):
        collected.append(True)
        # Collection commits before native retirement is acknowledged.
        state.update(generation='c' * 64, due=False)
        if failure == 'lost-retirement':
            raise RuntimeError('synthetic retirement acknowledgement lost')
        return 1

    original_write = ledger._write

    def write(fd, name, raw):
        if failure == 'completion-write' and name.endswith('.complete'):
            raise OSError('synthetic completion write failed')
        return original_write(fd, name, raw)

    monkeypatch.setattr(ledger, '_write', write)
    host = SimpleNamespace(
        plan=SimpleNamespace(fingerprint='a' * 64),
        host=SimpleNamespace(directory=tmp_path),
        status=lambda _: dict(state),
        collect=collect,
    )
    with pytest.raises(ValueError, match='Managed SSH metadata'):
        MetadataHost.maybe_refresh(host, object())
    assert not state['due'] and collected == [True]
    with pytest.raises(ValueError, match='Managed SSH metadata'):
        MetadataHost.maybe_refresh(host, object())
    state.update(generation='d' * 64, due=True)
    with pytest.raises(ValueError, match='Managed SSH metadata'):
        MetadataHost.maybe_refresh(host, object())
    assert collected == [True]


def test_refresh_reservation_is_atomic_across_generations(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from scripts.devcontainer.managed_ssh_metadata_refresh_ledger import reserve_refresh

    tmp_path.chmod(0o700)
    barrier = Barrier(2)

    def reserve(generation):
        barrier.wait(timeout=5)
        try:
            return reserve_refresh(tmp_path, 'a' * 64, generation)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, ['b' * 64, 'c' * 64]))
    assert sum(result is not None for result in results) == 1


@pytest.mark.parametrize('malformation', ['invalid-completion', 'orphan-completion', 'mismatched-claim'])
def test_refresh_refuses_malformed_ledger_even_when_metadata_fresh(tmp_path, malformation):
    from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost
    from scripts.devcontainer.managed_ssh_metadata_refresh_ledger import complete_refresh, reserve_refresh

    tmp_path.chmod(0o700)
    plan = 'a' * 64
    claim = reserve_refresh(tmp_path, plan, 'b' * 64)
    complete_refresh(tmp_path, claim, 'c' * 64)
    claim_file = tmp_path / ('managed-ssh-metadata-refresh-' + claim.ref + '.claim')
    complete_file = tmp_path / ('managed-ssh-metadata-refresh-' + claim.ref + '.complete')
    if malformation == 'invalid-completion':
        complete_file.write_bytes(b'{}')
    elif malformation == 'orphan-completion':
        claim_file.unlink()
    else:
        claim_file.write_bytes(claim_file.read_bytes().replace(b'b' * 64, b'd' * 64))
    host = SimpleNamespace(
        plan=SimpleNamespace(fingerprint=plan),
        host=SimpleNamespace(directory=tmp_path),
        status=lambda _: {'generation': 'c' * 64, 'due': False},
    )
    with pytest.raises(ValueError, match='Managed SSH metadata'):
        MetadataHost.maybe_refresh(host, object())


def test_completed_refresh_and_other_plan_pending_do_not_hold_current_plan(tmp_path):
    from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost
    from scripts.devcontainer.managed_ssh_metadata_refresh_ledger import complete_refresh, reserve_refresh

    tmp_path.chmod(0o700)
    plan = 'a' * 64
    claim = reserve_refresh(tmp_path, plan, 'b' * 64)
    complete_refresh(tmp_path, claim, 'c' * 64)
    reserve_refresh(tmp_path, 'd' * 64, 'b' * 64)
    host = SimpleNamespace(
        plan=SimpleNamespace(fingerprint=plan),
        host=SimpleNamespace(directory=tmp_path),
        status=lambda _: {'generation': 'c' * 64, 'due': False},
    )
    assert MetadataHost.maybe_refresh(host, object()) is None
