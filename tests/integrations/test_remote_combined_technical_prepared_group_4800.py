"""Host supervisor exact role-group construction and failure boundaries."""

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_remote_combined_technical_prepared_launch_4800 import expected as expected
from test_remote_combined_technical_prepared_launch_4800 import inspection

from scripts.devcontainer import worker_combined_technical_prepared_group as group

ROLES = ('owner', 'reviewer', 'key-reviewer', 'measurement-custody')


class Daemon:
    def __init__(self, expected, fault=None):
        self.bound, self.reservation, self.fp = expected
        self.rows = {}
        self.commands = []
        self.fault = fault

    def __call__(self, *args):
        self.commands.append(args)
        if args[0] == 'ps':
            return '\n'.join(self.rows)
        if args[:2] == ('image', 'inspect'):
            return json.dumps([{'Id': self.bound.image, 'Config': {'Env': ['PATH=/usr/bin', 'TZ=UTC']}}])
        if args[0] == 'create':
            role = ROLES[len(self.rows)]
            row, _ = inspection(self.bound, self.reservation, self.fp, role, 'created')
            ident = str(len(self.rows) + 1) * 64
            row['Id'] = ident
            self.rows[ident] = row
            if role == 'reviewer' and self.fault == 'drift':
                row['HostConfig']['Privileged'] = True
            return 'unexpected' if role == 'reviewer' and self.fault == 'ambiguous' else ident
        if args[:3] == ('inspect', '--type', 'container'):
            return json.dumps([self.rows[x] for x in args[3:]])
        if args[0] == 'rm':
            assert self.rows[args[1]]['State']['Running'] is False
            del self.rows[args[1]]
            return args[1]
        raise AssertionError(args)


def deadline():
    return datetime.now(UTC) + timedelta(seconds=30)


def test_create_four_exact_roles_without_start_and_cleanup(expected):
    daemon = Daemon(expected)
    value = group.PreparedCombinedRoleGroup(*expected, docker=daemon)
    value.create(deadline())
    assert value.created and not value.started and set(value.ids) == set(ROLES)
    assert all(row['State']['Status'] == 'created' for row in daemon.rows.values())
    assert value.close(deadline())
    assert not daemon.rows
    assert not any(cmd[0] in ('start', 'run') for cmd in daemon.commands)


@pytest.mark.parametrize('fault', ['drift', 'ambiguous'])
def test_partial_create_refuses_and_preserves_unqualified_namespace(expected, fault):
    daemon = Daemon(expected, fault)
    value = group.PreparedCombinedRoleGroup(*expected, docker=daemon)
    with pytest.raises(ValueError):
        value.create(deadline())
    assert not value.created and not value.started
    assert not value.close(deadline())
    assert len(daemon.rows) == 1  # first exact role removed, unknown/refused role preserved
    assert not any(cmd[0] == 'start' for cmd in daemon.commands)
    with pytest.raises(ValueError):
        value.create(deadline())


def test_duplicate_reservation_refuses_before_creation(expected):
    daemon = Daemon(expected)
    daemon.rows['9' * 64] = {}
    value = group.PreparedCombinedRoleGroup(*expected, docker=daemon)
    with pytest.raises(ValueError):
        value.create(deadline())
    assert not value.close(deadline())
    assert not any(cmd[0] in ('create', 'rm') for cmd in daemon.commands)


def test_unknown_role_added_after_creation_never_removed(expected):
    daemon = Daemon(expected)
    value = group.PreparedCombinedRoleGroup(*expected, docker=daemon)
    value.create(deadline())
    daemon.rows['9' * 64] = {}
    assert not value.close(deadline())
    assert set(daemon.rows) == {'9' * 64}


def test_mutated_current_role_not_removed(expected):
    daemon = Daemon(expected)
    value = group.PreparedCombinedRoleGroup(*expected, docker=daemon)
    value.create(deadline())
    ident = value.ids['owner']
    daemon.rows[ident] = deepcopy(daemon.rows[ident])
    daemon.rows[ident]['Config']['Cmd'].append('extra')
    assert not value.close(deadline())
    assert set(daemon.rows) == {ident}


@pytest.mark.parametrize(
    'module',
    [
        'scripts.devcontainer.worker_authority_principals',
        'scripts.devcontainer.worker_combined_technical_owner_session',
        'scripts.devcontainer.worker_combined_technical_key_transport',
        'scripts.devcontainer.worker_combined_technical_prepared_group',
        'scripts.devcontainer.worker_combined_technical_decision_role',
        'scripts.devcontainer.worker_combined_technical_decision_group',
        'scripts.devcontainer.worker_combined_technical_publication_role',
        'scripts.devcontainer.worker_combined_technical_publication_group',
        'scripts.devcontainer.worker_combined_technical_lifecycle_role',
        'scripts.devcontainer.worker_combined_technical_native_parent',
        'scripts.devcontainer.worker_combined_technical_native_worker',
        'scripts.devcontainer.worker_combined_technical_registry_role',
        'scripts.devcontainer.worker_combined_technical_observation_transport',
    ],
)
def test_native_entrypoint_imports_in_fresh_interpreter(module):
    import subprocess
    import sys

    result = subprocess.run([sys.executable, '-B', '-c', 'import ' + module], capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr.decode()[-1200:]


def test_owner_exchange_never_exceeds_original_handshake_deadline(expected):
    from types import SimpleNamespace

    from scripts.devcontainer.worker_combined_technical_owner_session_client import PreparedCombinedOwnerExchange

    _, reservation, fp = expected
    now = datetime.now(UTC)
    limit = now + timedelta(seconds=2)
    calls = []

    def call(operation, nonce, raw, deadline):
        calls.append(deadline)
        return b'proof'

    reviewer = SimpleNamespace(role='reviewer', reservation=reservation, request_fingerprint=fp, call=call)
    owner = SimpleNamespace(role='owner', reservation=reservation, request_fingerprint=fp)
    exchange = PreparedCombinedOwnerExchange(
        reviewer, owner, binding_current=lambda: True, clock=lambda: now, deadline_limit=lambda: limit
    )
    assert exchange.exchange('combined-request-prove', b'fixture', 30, '1' * 64) == b'proof'
    assert calls == [limit]
    exchange.deadline_limit = lambda: now
    with pytest.raises(ValueError):
        exchange.exchange('combined-request-prove', b'fixture', 30, '2' * 64)
    assert calls == [limit]


@pytest.mark.parametrize('fault', ['read-error', 'role-drift'])
def test_native_readback_failure_never_falls_back(expected, fault):
    daemon = Daemon(expected)
    value = group.PreparedCombinedRoleGroup(*expected, docker=daemon)
    value.create(deadline())
    for role, ident in value.ids.items():
        row, _ = inspection(*expected, role, 'running')
        row['Id'] = ident
        daemon.rows[ident] = row

    class Readback:
        def snapshot(self, ids):
            assert ids == tuple(value.ids.values())
            if fault == 'read-error':
                raise ValueError('readback refused')
            rows = deepcopy(daemon.rows)
            rows[value.ids['owner']]['HostConfig']['Privileged'] = True
            return rows

    value.started = True
    value.native_readback = Readback()
    before = len(daemon.commands)
    assert not value.binding_current() and value.failed
    assert len(daemon.commands) == before
    assert not value.binding_current()
    assert len(daemon.commands) == before
