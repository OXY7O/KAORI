"""Minimal local nft gate artifact exact source, base and package qualification."""

from copy import deepcopy

import pytest


def test_gate_image_build_is_exact_and_scope_only():
    from scripts.devcontainer.result_gate_artifact import BASE, NFT_VERSION, GateArtifactPlan, build_args

    plan = GateArtifactPlan('a' * 40)
    args = build_args(plan)
    assert args[0] == 'build' and '--pull=false' in args and args[-1] == '-'
    assert plan.labels['org.kaori.result-gate.base'] == BASE
    assert plan.labels['org.kaori.result-gate.nftables'] == NFT_VERSION
    assert plan.labels['org.kaori.result-gate.scope'] == 'development-fixture-only'
    assert args[args.index('--tag') + 1] == plan.tag
    with pytest.raises(ValueError):
        build_args(GateArtifactPlan('main'))


def test_gate_qualifies_only_exact_base_and_one_package_layer():
    from scripts.devcontainer.result_gate_artifact import BASE, GateArtifactPlan, qualify_gate_image

    plan = GateArtifactPlan('a' * 40)
    base = {
        'Id': BASE.split('@')[1],
        'RootFS': {'Layers': ['sha256:' + 'b' * 64]},
        'Os': 'linux',
        'Architecture': 'amd64',
    }
    image = {
        'Id': 'sha256:' + 'c' * 64,
        'RootFS': {'Layers': [*base['RootFS']['Layers'], 'sha256:' + 'd' * 64]},
        'Os': 'linux',
        'Architecture': 'amd64',
        'Config': {'Labels': plan.labels, 'Entrypoint': ['/bin/sh'], 'Cmd': ['-c', 'exec sleep 120']},
    }
    assert qualify_gate_image(plan, base, image)
    wrong = deepcopy(image)
    wrong['Config']['Labels']['org.kaori.result-gate.nftables'] = 'other'
    assert not qualify_gate_image(plan, base, wrong)
    wrong = deepcopy(image)
    wrong['RootFS']['Layers'][0] = 'sha256:' + '9' * 64
    assert not qualify_gate_image(plan, base, wrong)
    wrong = deepcopy(image)
    wrong['Config']['Labels']['com.docker.compose.service'] = 'workspace'
    assert not qualify_gate_image(plan, base, wrong)
