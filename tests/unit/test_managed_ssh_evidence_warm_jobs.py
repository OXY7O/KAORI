"""Prewarm only process imports and protocol readiness, not authority."""

import sys
import time

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


@pytest.mark.parametrize('variant', ['valid', 'wrong-ready', 'extra-ready', 'early-exit'])
def test_warm_job_pool_does_not_send_input_before_exact_readiness(variant):
    from scripts.devcontainer import managed_ssh_evidence_warm_jobs as warm

    expected = {'schema': warm.READY, 'job': 'fixture'}
    output = {**expected}
    if variant == 'wrong-ready':
        output['job'] = 'wrong'
    if variant == 'extra-ready':
        output['token'] = 'forbidden'
    code = f'import sys; sys.stdout.buffer.write({canonical_statement(output) + bytes([10])!r}); sys.stdout.flush(); raw=sys.stdin.buffer.readline(); sys.stdout.buffer.write(raw); sys.stdout.flush()'
    if variant == 'early-exit':
        code = 'pass'
    command = [sys.executable, '-c', code]
    cleaned = []
    if variant == 'valid':
        with warm.warm_jobs({'fixture': (command, expected, lambda: cleaned.append(True))}, timeout=5) as pool:
            result = pool['fixture'].execute({'public': 'fixture'}, deadline=time.monotonic() + 3)
            assert result == {'public': 'fixture'}
            with pytest.raises(Exception, match='Managed SSH'):
                pool['fixture'].execute({'public': 'fixture'}, deadline=time.monotonic() + 3)
        assert cleaned == []
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            with warm.warm_jobs({'fixture': (command, expected, lambda: cleaned.append(True))}, timeout=5):
                pytest.fail('Unqualified job was admitted')
        assert cleaned == [True]


def test_warm_pool_reports_fixed_start_and_ready_boundaries():
    from scripts.devcontainer import managed_ssh_evidence_warm_jobs as warm

    expected = {'schema': warm.READY, 'job': 'sign-login'}
    code = f'import sys; sys.stdout.buffer.write({canonical_statement(expected) + bytes([10])!r}); sys.stdout.flush(); sys.stdin.buffer.readline()'
    stages = []
    with warm.warm_jobs(
        {'sign-login': ([sys.executable, '-c', code], expected, lambda: None)},
        timeout=5,
        report=stages.append,
    ):
        assert stages == ['warm-start-sign-login', 'warm-ready-sign-login']
