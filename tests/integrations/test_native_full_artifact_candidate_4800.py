"""Actual artifact reader delegates exact existing Docker validators, with no implicit build."""

from types import SimpleNamespace

import pytest

from scripts.devcontainer import native_full_artifact_candidate as subject
from scripts.devcontainer import result_controller_tooling as tooling
from scripts.devcontainer import result_gate_artifact as gate


@pytest.mark.parametrize('mode', ['existing', 'missing', 'foreign', 'drift'])
def test_existing_artifact_candidate_protected_read_missing_or_foreign_hold(tmp_path, monkeypatch, mode):
    identity = 'a' * 64
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    source = 'b' * 40
    workspace = 'sha256:' + 'c' * 64
    operator = 'sha256:' + 'd' * 64
    gate_image = 'sha256:' + 'e' * 64
    controller = 'sha256:' + 'f' * 64
    scope = dict(
        project=project,
        cluster='11111111-1111-4111-8111-111111111111',
        source=source,
        image=workspace,
        connection_id=2,
        source_review_fingerprint='1' * 64,
        ee_digest='sha256:' + '2' * 64,
    )
    gate_tag = gate.GateArtifactPlan(source).tag
    tool_plan = tooling.ControllerToolingPlan(
        source, project + '-workspace:latest', workspace, 'kaori-dev-portable-operator:' + source, operator
    )
    images = {tool_plan.workspace_ref: workspace, tool_plan.portable_ref: operator, gate.BASE: 'sha256:' + '3' * 64}
    if mode != 'missing':
        images.update({gate_tag: gate_image, tool_plan.tag: controller})
    actions = []
    monkeypatch.setattr(
        subject.runpy, 'run_path', lambda path: {'preflight': lambda: ('fixture-context', 'socket', identity, source)}
    )

    def output(args, **kw):
        if args[0] == 'git':
            return source if 'rev-parse' in args else ''
        if args[1:3] == ['context', 'show']:
            return 'fixture-context'
        if args[1] == 'ps':
            return '4' * 64
        if args[1] == 'inspect':
            return workspace
        if args[1:3] == ['image', 'ls']:
            tag = args[args.index('--filter') + 1].split('=', 1)[1]
            return tag + '|' + images[tag] if tag in images else ''
        pytest.fail(str(args))

    monkeypatch.setattr(subject.subprocess, 'check_output', output)

    def inspect(reference):
        if reference not in images:
            raise ValueError('missing')
        return {'Id': images[reference]}

    monkeypatch.setattr(gate, '_inspect', inspect)
    monkeypatch.setattr(tooling, '_inspect', inspect)

    def gate_read(plan, root):
        actions.append('read-gate')
        if gate_tag not in images or mode == 'foreign':
            raise ValueError('missing/foreign')
        return SimpleNamespace(image=images[gate_tag], package_inventory_sha256='5' * 64)

    def tool_read(plan, root):
        actions.append('read-tooling')
        if tool_plan.tag not in images:
            raise ValueError('missing')
        return images[tool_plan.tag]

    def gate_prepare(*a):
        pytest.fail('review cannot build gate')

    def tool_prepare(*a):
        pytest.fail('review cannot build tooling')

    monkeypatch.setattr(gate, 'read_exact_gate_candidate', gate_read)
    monkeypatch.setattr(tooling, 'read_exact_tooling', tool_read)
    monkeypatch.setattr(gate, 'prepare_exact_gate_candidate', gate_prepare)
    monkeypatch.setattr(tooling, 'prepare_exact_tooling', tool_prepare)
    monkeypatch.setattr(gate, 'qualify_gate_image', lambda *a: True)
    monkeypatch.setattr(tooling, 'qualify_image', lambda *a: True)
    if mode in ('missing', 'foreign'):
        with pytest.raises(ValueError):
            subject.bind_existing_full_artifact_candidate(scope, checkout=tmp_path)
        assert actions == ['read-gate']
    else:
        read = subject.bind_existing_full_artifact_candidate(scope, checkout=tmp_path)
        assert read().artifact.controller_image == controller
        assert actions == ['read-gate', 'read-tooling']
        if mode == 'drift':
            images[tool_plan.tag] = 'sha256:' + '0' * 64
            with pytest.raises(ValueError):
                read()
