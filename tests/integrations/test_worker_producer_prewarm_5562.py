"""Fixed producer readiness and original deadline, no second input or fallback."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.bootstrap.result_transaction_operator import LaunchIdentity
from scripts.devcontainer.worker_producer_prewarm import FixedProducerPool, producer_commands
from tests.integrations.test_worker_result_connected_5562 import binding
from tests.unit.test_worker_authority_principals_6460 import fixture


def test_exact_eight_fixed_roles_have_separated_mounts():
    p, _ = fixture()
    b = binding(p)
    launch = LaunchIdentity(str(uuid4()), 'a' * 64, 'b' * 64)
    jobs = producer_commands(b, launch, 'c' * 64, 'd' * 64, 'e' * 64)
    assert len(jobs) == 8
    for role, args in jobs.items():
        assert args[0] == 'create' and '--rm' not in args
        assert args[-2:] == ['--prewarm', launch.launch_nonce]
        assert not any('postgresql-runtime' in a or 'docker.sock' in a for a in args)
        assert (args[args.index('--user') + 1] == '0:0') == role.endswith('-writer')
        assert ('--cap-add' in args) == role.endswith('-writer')
        expected_network = (
            p.project + '_default'
            if role in ('measurement-custody', 'decision-admission', 'decision-transition')
            else 'none'
        )
        assert args[args.index('--network') + 1] == expected_network
        assert ('kaori.result.producer-role=' + role) in args
        if role.startswith('measurement-'):
            from scripts.devcontainer.worker_result_identity import RELEASE_FILES, identity_volume_name

            for file in RELEASE_FILES:
                target = '/workspace/kaori/.devcontainer/' + file
                assert (
                    f'type=volume,source={identity_volume_name(p.project, launch.launch_nonce)},target={target},volume-subpath={file},volume-nocopy,readonly'
                    in args
                )
                assert not any(a.startswith('type=bind,') and target in a for a in args)

        assert (any('identities/measurement.pem' in a for a in args)) == (role == 'measurement-custody')
        for purpose in ('admission', 'transition'):
            assert (any('identities/' + purpose + '.pem' in a for a in args)) == (role == 'decision-' + purpose)
    with pytest.raises(ValueError):
        producer_commands(b, launch, 'c' * 64, 'c' * 64, 'e' * 64)


def test_pool_one_use_and_original_deadline():
    p, _ = fixture()
    pool = FixedProducerPool(
        binding(p), LaunchIdentity(str(uuid4()), 'a' * 64, 'b' * 64), 'c' * 64, 'd' * 64, 'e' * 64, current=lambda: True
    )
    calls = []
    proc = SimpleNamespace(
        returncode=0, communicate=lambda body, timeout: calls.append((body, timeout)) or (b'{}', b'')
    )
    pool.ready = set(pool.commands)
    from typing import Any, cast

    pool.processes = {'measurement-reviewer': cast(Any, proc)}
    deadline = datetime.now(UTC) + timedelta(seconds=20)
    assert pool.run('measurement-reviewer', b'{}', deadline) == b'{}'
    assert len(calls) == 1 and 0 < calls[0][1] <= 20
    with pytest.raises(ValueError):
        pool.run('measurement-reviewer', b'{}', deadline)
    with pytest.raises(ValueError):
        pool.run('measurement-observer', b'{}', datetime.now(UTC) + timedelta(seconds=61))
    with pytest.raises(ValueError):
        pool.run('decision-writer', b'{}', deadline)
    assert len(calls) == 1


@pytest.mark.parametrize('fault', ('none', 'drift', 'missing', 'duplicate', 'remove', 'residual'))
def test_close_batch_preserves_exact_identity_and_absence(monkeypatch, fault):
    import json
    from threading import Lock

    from scripts.devcontainer import worker_producer_prewarm as module

    p, _ = fixture()
    launch = LaunchIdentity(str(uuid4()), 'a' * 64, 'b' * 64)
    pool = FixedProducerPool(binding(p), launch, 'c' * 64, 'd' * 64, 'e' * 64, current=lambda: True)
    pool.ids = {role: f'{i + 1:064x}' for i, role in enumerate(pool.commands)}
    identifiers = {ident: role for role, ident in pool.ids.items()}
    first = next(iter(identifiers))
    removed = set()
    lock = Lock()

    def docker(*args):
        if args[0] == 'inspect':
            rows = [
                {
                    'Id': cid,
                    'Config': {
                        'Labels': {
                            'kaori.result.launch-nonce': launch.launch_nonce,
                            'kaori.result.producer-role': 'foreign'
                            if fault == 'drift' and cid == first
                            else identifiers[cid],
                        }
                    },
                }
                for cid in args[3:]
                if not (fault == 'missing' and cid == first)
            ]
            if fault == 'duplicate':
                rows.append(rows[0])
            return json.dumps(rows)
        if args[0] == 'rm':
            cid = args[-1]
            with lock:
                if not (fault == 'remove' and cid == first):
                    removed.add(cid)
            return '' if fault == 'remove' and cid == first else cid
        if args[0] == 'ps':
            remaining = set(identifiers) - removed
            if fault == 'residual':
                remaining.add(first)
            return '\n'.join(sorted(remaining))
        raise AssertionError(args)

    monkeypatch.setattr(module, '_docker', docker)
    assert pool.close() is (fault == 'none')
    expected = set(identifiers) - ({first} if fault in ('drift', 'missing', 'duplicate', 'remove') else set())
    assert removed == expected
    assert not pool.close()


def test_close_exact_batch_avoids_repeated_daemon_read_round_trips(monkeypatch):
    import json

    from scripts.devcontainer import worker_producer_prewarm as module

    p, _ = fixture()
    launch = LaunchIdentity(str(uuid4()), 'a' * 64, 'b' * 64)
    pool = FixedProducerPool(binding(p), launch, 'c' * 64, 'd' * 64, 'e' * 64, current=lambda: True)
    pool.ids = {role: f'{i + 1:064x}' for i, role in enumerate(pool.commands)}
    identifiers = {ident: role for role, ident in pool.ids.items()}
    removed = set()
    calls = []

    def docker(*args):
        calls.append(args)
        if args[0] == 'inspect':
            return json.dumps(
                [
                    {
                        'Id': cid,
                        'Config': {
                            'Labels': {
                                'kaori.result.launch-nonce': launch.launch_nonce,
                                'kaori.result.producer-role': identifiers[cid],
                            }
                        },
                    }
                    for cid in args[3:]
                ]
            )
        if args[0] == 'rm':
            removed.update(args[2:])
            return '\n'.join(args[2:])
        if args[0] == 'ps':
            return '\n'.join(sorted(set(identifiers) - removed))
        raise AssertionError(args)

    monkeypatch.setattr(module, '_docker', docker)
    assert pool.close()
    assert removed == set(identifiers)
    assert sum(c[0] == 'inspect' for c in calls) == 1
    assert sum(c[0] == 'ps' for c in calls) == 1
