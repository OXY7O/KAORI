"""Synthetic token-pair retirement; no actual keys or provider calls."""

from datetime import timedelta

import pytest

from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection


@pytest.mark.parametrize(
    'failure',
    ['none', 'first-ambiguous', 'second-ambiguous', 'expired', 'wrong-policy', 'orphan', 'producer', 'cleanup'],
)
def test_pair_is_not_released_until_both_parents_retired(failure, monkeypatch):
    from scripts.devcontainer import managed_ssh_evidence_leases as leases

    value, now = selection()
    plan = managed_evidence_plan(value, project=PROJECT, connection_id=2, now=now)
    active, roles, parents, created, retired = {}, {}, [], [], []
    elapsed = 0

    class Fixture:
        endpoint = leases.native.ENDPOINT
        namespace = ''

        def _request(self, path, *, method='GET', token=None, payload=None):
            nonlocal elapsed
            if path == '/v1/auth/token/revoke-self':
                retired.append(token)
                if failure == 'cleanup' and token == parents[0]:
                    return 503, {}
                active.pop(token, None)
                active.pop(token + '-child', None)
                return 204, {}
            if path == '/v1/auth/token/lookup-self':
                return (200, {'data': active[token]}) if token in active else (403, {})
            if path.startswith('/v1/auth/token/create/'):
                role = roles[token]
                ttl = int(payload['ttl'].removesuffix('s'))
                assert 0 < ttl <= 60
                assert payload['explicit_max_ttl'] == f'{ttl}s'
                child = token + '-child'
                created.append(child)
                active[child] = {
                    'policies': [role.child_policy],
                    'identity_policies': [],
                    'orphan': failure == 'orphan',
                    'renewable': False,
                    'type': 'service',
                    'ttl': ttl,
                    'explicit_max_ttl': ttl,
                }
                if (failure == 'first-ambiguous' and len(created) == 1) or (
                    failure == 'second-ambiguous' and len(created) == 2
                ):
                    raise RuntimeError('simulated response lost after issue')
                return 200, {
                    'auth': {
                        'client_token': child,
                        'token_policies': ['wrong'] if failure == 'wrong-policy' else [role.child_policy],
                        'identity_policies': [],
                        'renewable': False,
                        'lease_duration': ttl,
                    }
                }
            raise AssertionError(path)

    transport = Fixture()

    def login(role):
        token = role.purpose + '-parent'
        parents.append(token)
        roles[token] = role
        active[token] = {
            'policies': [role.parent_policy],
            'identity_policies': [],
            'type': 'service',
            'renewable': True,
            'ttl': 120,
            'explicit_max_ttl': 120,
        }
        return token

    actual_read = leases.native._data

    def data(t, token, path):
        if path.startswith('/v1/sys/policies/acl/'):
            return {'policy': roles[token].parent_acl}
        return actual_read(t, token, path)

    monkeypatch.setattr(leases.native, '_data', data)
    monkeypatch.setattr(leases.native, '_require_current_cluster', lambda *a, **k: None)
    monkeypatch.setattr(leases, '_check_role', lambda *a, **k: None)

    def current():
        nonlocal elapsed
        elapsed += 1
        return failure != 'expired' or elapsed < 3

    def produce(sign, inspect, check):
        assert sign != inspect and check()
        if failure == 'producer':
            raise RuntimeError('simulated producer error')
        return b'public-only-fixture'

    kwargs = dict(
        transport=transport,
        plan=plan,
        cluster=value.native.deployment.transit.cluster_id,
        deadline=now + timedelta(seconds=50),
        authority_current=current,
        login=login,
        produce=produce,
        clock=lambda: now,
    )
    if failure == 'none':
        assert leases._with_managed_evidence_children(**kwargs) == b'public-only-fixture'
    else:
        from scripts.devcontainer.managed_ssh_evidence_failure_context import FailureStage

        with FailureStage('producer') as diagnostic:
            with pytest.raises(Exception, match='Managed SSH'):
                leases._with_managed_evidence_children(**kwargs)
            assert (
                diagnostic.stage
                == {
                    'first-ambiguous': 'child-issue',
                    'second-ambiguous': 'child-issue',
                    'expired': 'attempt-current',
                    'wrong-policy': 'child-issue',
                    'orphan': 'child-readback',
                    'producer': 'transit-prepare',
                    'cleanup': 'parent-retirement',
                }[failure]
            )
    assert set(retired) == set(parents)
    if failure != 'cleanup':
        assert not active
