"""Source regression for independent native operator authority; no live provider."""
import base64
from unittest.mock import Mock

import pytest

from scripts import openbao_native_recovery as recovery


def test_operator_policy_is_exact_and_does_not_grant_root_or_workload_access():
    assert {path for path, _ in recovery.RULES} == {
        'auth/token/lookup-self', 'auth/token/revoke-self',
        'sys/generate-root-token/attempt', 'sys/generate-root-token/update',
    }
    assert '*' not in recovery.POLICY_TEXT and 'sudo' not in recovery.POLICY_TEXT
    assert recovery.USER_SETTINGS['token_no_default_policy'] is True
    assert recovery.USER_SETTINGS['token_explicit_max_ttl'] == recovery.MAX_TTL


@pytest.mark.parametrize('scenario', ['valid', 'wrong-length', 'invalid-base64', 'legacy-otp'])
def test_native_encoded_token_modern_format(scenario):
    token, otp = 'x' * 24, 'A' * 24
    encoded = base64.b64encode(bytes(a ^ b for a, b in zip(token.encode(), otp.encode(), strict=True))).decode().rstrip('=')
    if scenario == 'wrong-length':
        otp = 'A' * 25
    elif scenario == 'invalid-base64':
        encoded = 'invalid!'
    elif scenario == 'legacy-otp':
        otp = ''
    if scenario == 'valid':
        assert recovery.decode_native_token(encoded, otp) == token
    else:
        with pytest.raises(ValueError):
            recovery.decode_native_token(encoded, otp)


@pytest.mark.parametrize('scenario', ['valid', 'started', 'threshold', 'progress', 'legacy-otp'])
def test_quorum_status_requires_idle_three_share_attempt(scenario):
    status = {'started': False, 'complete': False, 'progress': 0, 'required': 3, 'otp_length': 24}
    if scenario == 'started':
        status['started'] = True
    elif scenario == 'threshold':
        status['required'] = 2
    elif scenario == 'progress':
        status['progress'] = 1
    elif scenario == 'legacy-otp':
        status['otp_length'] = 0
    transport = Mock()
    transport._request.return_value = (200, {'data': status})
    if scenario == 'valid':
        assert recovery.require_idle(transport, 'synthetic') == status
    else:
        with pytest.raises(ValueError):
            recovery.require_idle(transport, 'synthetic')


def test_revoke_requires_authoritative_denial():
    transport = Mock()
    transport._request.side_effect = [(204, {}), (200, {})]
    with pytest.raises(ValueError):
        recovery.revoke(transport, 'synthetic')
