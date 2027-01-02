"""The host must see stock Docker process identity before private custody starts."""

from copy import deepcopy

import pytest

from scripts.devcontainer import native_five_key_installer_dispatch as installer

CID = 'a' * 64
IMAGE = 'sha256:' + 'b' * 64
NAME = 'kaori-portable-operator-fixture'
NONCE = 'c' * 32


def candidate():
    return {
        'Id': CID,
        'Name': '/' + NAME,
        'Image': IMAGE,
        'State': {'Pid': 4321, 'Running': True},
        'Config': {'Labels': {installer.LABEL: NONCE}},
        'HostConfig': {'PidMode': ''},
    }


@pytest.mark.parametrize('cgroup', [f'0::/system.slice/docker-{CID}.scope\n', f'0::/docker/{CID}\n'])
def test_visible_daemon_peer_is_bound_to_exact_stock_operator(cgroup):
    reads = []

    def inspect():
        reads.append('inspect')
        return candidate()

    def proc(pid):
        assert pid == 4321
        reads.append('proc')
        return cgroup

    installer.qualify_stock_peer_namespace(
        inspect, proc, name=NAME, image=IMAGE, nonce=NONCE
    )
    assert reads == ['inspect', 'proc', 'inspect', 'proc']


@pytest.mark.parametrize('fault', [
    'absent', 'other-cgroup', 'substring', 'wrong-image', 'wrong-label',
    'wrong-name', 'zero-pid', 'stopped', 'host-pid', 'changed-pid', 'changed-cgroup',
])
def test_unqualified_peer_does_not_reach_private_custody(fault):
    first = candidate()
    second = deepcopy(first)
    if fault == 'wrong-image':
        first['Image'] = 'sha256:' + 'd' * 64
    if fault == 'wrong-label':
        first['Config']['Labels'][installer.LABEL] = 'd' * 32
    if fault == 'wrong-name':
        first['Name'] = '/wrong'
    if fault == 'zero-pid':
        first['State']['Pid'] = 0
    if fault == 'stopped':
        first['State']['Running'] = False
    if fault == 'host-pid':
        first['HostConfig']['PidMode'] = 'host'
    if fault == 'changed-pid':
        second['State']['Pid'] = 4322
    rows = iter([first, second])
    paths = iter([f'0::/docker/{CID}\n', f'0::/docker/{CID}\n' if fault != 'changed-cgroup' else '0::/wrong\n'])

    def proc(pid):
        if fault == 'absent':
            raise FileNotFoundError()
        if fault == 'other-cgroup':
            return '0::/system.slice/unrelated.scope\n'
        if fault == 'substring':
            return f'0::/docker/{CID}bad\n'
        return next(paths)

    calls = []
    with pytest.raises(ValueError, match='peer namespace'):
        installer._open_private_dispatch(
            lambda _: calls.append('factory'),
            {},
            live=lambda: calls.append('live'),
            claim=lambda _: calls.append('claim'),
            require_budget=lambda: calls.append('budget'),
            qualify_peer=lambda: installer.qualify_stock_peer_namespace(
                lambda: next(rows), proc, name=NAME, image=IMAGE, nonce=NONCE
            ),
        )
    assert calls == []


@pytest.mark.parametrize('fault', ['none', 'wrong-challenge', 'changed-pid', 'wrong-label', 'probe-refused'])
def test_direct_daemon_pipe_preclaim_rechecks_exact_stock_container(fault):
    first, second = candidate(), candidate()
    if fault == 'wrong-label':
        first['Config']['Labels'][installer.LABEL] = 'wrong'
    if fault == 'changed-pid':
        second['State']['Pid'] += 1
    rows = iter([first, second])
    calls = []
    def probe(cid, challenge):
        assert cid == CID and len(challenge) == 32
        calls.append('probe')
        if fault == 'probe-refused':
            raise OSError()
        return b'wrong' if fault == 'wrong-challenge' else challenge

    def check():
        installer.qualify_stock_daemon_exec(
            lambda: next(rows), probe, name=NAME, image=IMAGE, nonce=NONCE
        )
    if fault == 'none':
        check()
    else:
        with pytest.raises(ValueError, match='daemon pipe'):
            check()
    assert calls == ([] if fault == 'wrong-label' else ['probe'])
