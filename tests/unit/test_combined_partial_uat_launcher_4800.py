"""Development-only combined partial launcher, no host execution in tests."""

import runpy
from pathlib import Path

import pytest

from scripts.devcontainer import worker_combined_technical_native_controller as controller
from scripts.devcontainer import worker_public_evidence_host as host
from scripts.devcontainer.worker_combined_technical_parent import CombinedParentOutcome

ROOT = Path(__file__).resolve().parents[2]
HOST = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'), run_name='kaori_test')
PROJECT = 'kaori-dev-fresh-vscode-' + 'a' * 16
REQ = '5' * 64


def test_fixed_combined_action_has_exact_connection_and_request_no_legacy_fallback():
    args = HOST['operator_args'](
        '/var/run/docker.sock',
        'a' * 64,
        'controller:sha',
        'worker-combined-partial-preflight',
        '2',
        combined_request_fingerprint=REQ,
    )
    assert args[-3:] == ['worker-combined-partial-preflight', '2', REQ]
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' not in args
    assert (
        f'type=volume,source={PROJECT}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly'
        in args
    )
    for action, request in [
        ('worker-remote-preflight', REQ),
        ('worker-combined-partial-preflight', None),
        ('worker-combined-partial-preflight', 'malformed'),
    ]:
        with pytest.raises(RuntimeError):
            HOST['operator_args'](
                '/var/run/docker.sock', 'a' * 64, 'controller:sha', action, '2', combined_request_fingerprint=request
            )


def test_plan_mount_is_separate_from_exact_public_tool_directory():
    assert controller._PLAN_DIR == Path('/run/kaori/combined-deployment')
    assert host.COMBINED_PLAN_TARGET == '/run/kaori/combined-deployment'
    assert host.COMBINED_TOOLS_TARGET == '/run/kaori/evidence-tools'


@pytest.mark.parametrize(
    'outcome,expected',
    [
        (CombinedParentOutcome('partial_recorded', 'complete', True, 'b' * 64), 0),
        (CombinedParentOutcome('refused', 'deployment'), 1),
        (CombinedParentOutcome('partial_recorded', 'complete', False, 'b' * 64), 1),
        (CombinedParentOutcome('reconciliation_required', 'controller-cleanup'), 1),
    ],
)
def test_cli_reports_only_bounded_sanitized_partial_outcome(monkeypatch, capsys, outcome, expected):
    calls = []

    def run(project, connection, fingerprint):
        calls.append((project, connection, fingerprint))
        return outcome

    monkeypatch.setattr(controller, 'run_combined_controller', run)
    assert controller.cli([PROJECT, '2', REQ]) == expected
    assert calls == [(PROJECT, 2, REQ)]
    out = capsys.readouterr().out
    assert 'COMBINED_PARTIAL_OUTCOME=' in out
    assert 'b' * 64 not in out
    assert controller.cli([PROJECT, '2', 'wrong']) == 1
    assert len(calls) == 1
