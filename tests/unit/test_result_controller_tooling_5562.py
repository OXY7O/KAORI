"""Exact, local-only dependency tool preparation; no runtime or authority action."""

from copy import deepcopy

import pytest


@pytest.fixture
def plan():
    from scripts.devcontainer.result_controller_tooling import ControllerToolingPlan

    return ControllerToolingPlan(
        'a' * 40,
        'kaori-dev-fresh-vscode-' + 'b' * 16 + '-workspace:latest',
        'sha256:' + 'c' * 64,
        'kaori-dev-portable-operator:' + 'a' * 40,
        'sha256:' + 'd' * 64,
    )


def test_tooling_build_is_local_only_bound_to_exact_inputs(plan):
    from scripts.devcontainer.result_controller_tooling import build_args

    args = build_args(plan)
    assert args[:3] == ['build', '--network', 'none']
    assert '--pull=false' in args and args[-1] == '-'
    assert 'WORKSPACE_IMAGE=' + plan.workspace_ref in args
    assert 'PORTABLE_IMAGE=' + plan.portable_ref in args
    assert plan.workspace_id in ' '.join(args) and plan.portable_id in ' '.join(args)
    assert plan.source in ' '.join(args)
    assert args[args.index('--tag') + 1] == plan.tag


def test_tooling_output_requires_exact_base_layers_and_labels(plan):
    from scripts.devcontainer.result_controller_tooling import qualify_image

    base = {
        'Id': plan.workspace_id,
        'RootFS': {'Layers': ['sha256:' + 'e' * 64]},
        'Os': 'linux',
        'Architecture': 'amd64',
    }
    result = {
        'Id': 'sha256:' + 'f' * 64,
        'RootFS': {'Layers': [*base['RootFS']['Layers'], 'sha256:' + '9' * 64, 'sha256:' + '8' * 64]},
        'Os': 'linux',
        'Architecture': 'amd64',
        'Config': {'User': 'vscode', 'Entrypoint': ['python'], 'WorkingDir': '/workspace/kaori', 'Labels': plan.labels, 'Env': ['HOME=/home/vscode']},
    }
    assert qualify_image(plan, base, result)
    for env in ([], ['HOME=/root'], ['HOME=/home/vscode', 'HOME=/root']):
        changed = deepcopy(result)
        changed['Config']['Env'] = env
        assert not qualify_image(plan, base, changed)
    impostor = deepcopy(result)
    impostor['Config']['Labels']['com.docker.compose.service'] = 'workspace'
    assert not qualify_image(plan, base, impostor)
    changed = deepcopy(result)
    changed['RootFS']['Layers'][0] = 'sha256:' + 'a' * 64
    assert not qualify_image(plan, base, changed)
    changed = deepcopy(result)
    changed['Config']['Labels']['org.kaori.result-controller.portable-id'] = 'sha256:' + '8' * 64
    assert not qualify_image(plan, base, changed)


def test_tooling_rejects_mutable_foreign_image_references(plan):
    from dataclasses import replace

    from scripts.devcontainer.result_controller_tooling import build_args

    for changed in (
        replace(plan, workspace_ref='ubuntu:latest'),
        replace(plan, portable_ref='docker:latest'),
        replace(plan, source='main'),
        replace(plan, portable_id='docker:latest'),
    ):
        with pytest.raises(ValueError):
            build_args(changed)


@pytest.mark.parametrize('fault', ['dirty', 'wrong_head', 'different_bytes'])
def test_exact_tooling_refuses_dirty_or_mismatched_source(plan, monkeypatch, tmp_path, fault):
    import subprocess

    from scripts.devcontainer import result_controller_tooling as tooling

    file = tmp_path / '.devcontainer' / 'Dockerfile.result-controller'
    file.parent.mkdir()
    file.write_bytes(b'wrong' if fault == 'different_bytes' else b'expected')

    def git(args, **kwargs):
        if 'rev-parse' in args:
            return ('f' * 40 if fault == 'wrong_head' else plan.source).encode()
        if 'status' in args:
            return b' M test' if fault == 'dirty' else b''
        return b'expected'

    monkeypatch.setattr(subprocess, 'check_output', git)
    monkeypatch.setattr(tooling, 'prepare_tooling', lambda *a, **k: pytest.fail('build must not start'))
    with pytest.raises(ValueError):
        tooling.prepare_exact_tooling(plan, tmp_path)


def test_controller_image_sets_home_for_root_to_vscode_transition():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    dockerfile = (root / '.devcontainer/Dockerfile.result-controller').read_text()
    # The protected operator launches as root, then drops to UID 1000.
    # HOME must be explicit instead of depending on Docker's root default.
    assert 'ENV HOME=/home/vscode' in dockerfile.splitlines()
