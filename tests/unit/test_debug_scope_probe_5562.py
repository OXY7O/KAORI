"""Disposable challenge-correlated Debug scope reader; no live app or custody."""

import subprocess
import sys

import pytest


def test_fresh_scope_probe_reexecutes_source_and_closes(tmp_path):
    from scripts.devcontainer.debug_scope_probe import DebugScopeProbe, scope_probe_script

    scope = tmp_path / 'scope.json'
    scope.write_text('{"scope":"before"}')
    source = f'from pathlib import Path; print(Path({str(scope)!r}).read_text())'
    process = subprocess.Popen(
        [sys.executable, '-B', '-c', scope_probe_script(source)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    probe = DebugScopeProbe(process)
    try:
        assert probe.read() == {'scope': 'before'}
        scope.write_text('{"scope":"after"}')
        assert probe.read() == {'scope': 'after'}
    finally:
        assert probe.close()
    assert process.returncode == 0
    with pytest.raises(ValueError):
        probe.read()


def test_scope_probe_refuses_wrong_nonce_no_second_read():
    from scripts.devcontainer.debug_scope_probe import DebugScopeProbe

    process = subprocess.Popen(
        [
            sys.executable,
            '-B',
            '-c',
            "import sys,json;sys.stdin.readline();print(json.dumps({'nonce':'0'*64,'scope':{'scope':'fixture'}},sort_keys=True,separators=(',',':')),flush=True);sys.stdin.readline()",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    probe = DebugScopeProbe(process)
    try:
        with pytest.raises(ValueError):
            probe.read()
        with pytest.raises(ValueError):
            probe.read()
    finally:
        probe.close()
    assert process.poll() is not None


def _probe_child(source):
    from scripts.devcontainer.debug_scope_probe import DebugScopeProbe

    process = subprocess.Popen(
        [sys.executable, '-B', '-c', source],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    return DebugScopeProbe(process), process


@pytest.mark.parametrize('bad_output', ('oversize', 'invalid_type', 'wrong_shape', 'eof'))
def test_probe_refuses_invalid_response_and_retires(bad_output):
    source = "import sys,json; n=json.loads(sys.stdin.readline())['nonce'];d={'nonce':n,'scope':{'scope':'x'}};"
    if bad_output == 'eof':
        source += 'sys.exit(0)'
    elif bad_output == 'oversize':
        source += "d['scope']['scope']='x'*2048;"
    elif bad_output == 'invalid_type':
        source += "d['scope']['scope']=7;"
    else:
        source += "d['unexpected']=True;"
    if bad_output != 'eof':
        source += "print(json.dumps(d,sort_keys=True,separators=(',',':')),flush=True);sys.stdin.readline()"
    probe, process = _probe_child(source)
    try:
        with pytest.raises(ValueError):
            probe.read()
        with pytest.raises(ValueError):
            probe.read()
    finally:
        assert probe.close() is False
    assert process.poll() is not None
    assert process.stdin.closed and process.stdout.closed


def test_probe_refuses_unsolicited_second_response_at_cleanup():
    source = (
        "import sys,json; n=json.loads(sys.stdin.readline())['nonce'];"
        "d={'nonce':n,'scope':{'scope':'x'}};"
        "b=json.dumps(d,sort_keys=True,separators=(',',':'))+'\\n';"
        'sys.stdout.write(b+b);sys.stdout.flush();sys.stdin.readline()'
    )
    probe, process = _probe_child(source)
    try:
        assert probe.read() == {'scope': 'x'}
    finally:
        assert probe.close() is False
    assert process.poll() is not None
    assert process.stdin.closed and process.stdout.closed


def test_concurrent_probe_requests_are_unique_and_serialized():
    from concurrent.futures import ThreadPoolExecutor

    source = """import json,sys
seen=set()
for line in sys.stdin:
 n=json.loads(line)['nonce']
 assert n not in seen
 seen.add(n)
 print(json.dumps({'nonce':n,'scope':{'count':str(len(seen))}},sort_keys=True,separators=(',',':')),flush=True)
"""
    probe, process = _probe_child(source)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            observed = list(pool.map(lambda _: probe.read()['count'], range(8)))
        assert sorted(observed) == [str(i) for i in range(1, 9)]
    finally:
        assert probe.close()
    assert process.poll() == 0
