"""Retirement ACL regression for remaining file credential consumers."""

import pytest

from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_retirement as retirement


@pytest.mark.parametrize('scope', ['report', 'archive', 'ldap-1'])
def test_retirement_acl_cannot_issue(scope):
    name, policy = retirement.candidate_retirement_policy(scope)
    assert name == f'kaori-runtime-{scope}-retirement-candidate'
    assert 'secret-id-accessor/destroy' in policy
    assert 'capabilities = ["list"]' in policy
    assert '*' not in policy and 'sys/policies' not in policy


def test_retired_registration_retirement_is_denied():
    with pytest.raises(ValueError):
        retirement.candidate_retirement_policy('registration')
