"""One deferred registry proof epoch: real pipe, one issuance, no early proof."""

import io
import subprocess
import sys

import pytest

from scripts.devcontainer import worker_registry_epoch as epoch


def test_proof_issued_only_after_exact_ready_challenge():
    out = io.BytesIO()
    called = []

    class Input:
        def readline(self, limit):
            assert out.getvalue() == epoch.READY
            assert not called
            return epoch.ISSUE

        def read(self, limit):
            return b''

    def issue():
        called.append(True)
        return b'{"ee":"bb","worker":"aa"}'

    epoch.serve_deferred_registry(Input(), out, issue)
    assert called == [True]
    assert out.getvalue() == epoch.READY + b'{"ee":"bb","worker":"aa"}'


def test_wrong_challenge_does_not_mint_proof():
    out = io.BytesIO()

    def issue():
        pytest.fail('wrong challenge must not issue proof')

    with pytest.raises(ValueError):
        epoch.serve_deferred_registry(io.BytesIO(b'other\n'), out, issue)
    assert out.getvalue() == epoch.READY


@pytest.mark.parametrize('mode', ['valid', 'wrong-ready', 'extra-output', 'nonzero'])
def test_deferred_registry_supervisor_real_pipe(mode):
    body = b'{"public":"fixture"}'
    child = (
        """
import sys
data=sys.stdin.buffer.readline()
assert data==BODY+b'\\n'
sys.stdout.buffer.write(READY if MODE!='wrong-ready' else b'WRONG\\n')
sys.stdout.buffer.flush()
assert sys.stdin.buffer.readline()==ISSUE
sys.stdout.buffer.write(b'{"ee":"bb","worker":"aa"}'+(b'garbage' if MODE=='extra-output' else b''))
sys.stdout.buffer.flush()
raise SystemExit(1 if MODE=='nonzero' else 0)
""".replace('BODY', repr(body))
        .replace('READY', repr(epoch.READY))
        .replace('ISSUE', repr(epoch.ISSUE))
        .replace('MODE', repr(mode))
    )
    process = subprocess.Popen(
        [sys.executable, '-B', '-c', child],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    with epoch.DeferredRegistry(process) as session:
        if mode == 'wrong-ready':
            with pytest.raises(ValueError):
                session.prepare(body, seconds=2)
        else:
            session.prepare(body, seconds=2)
            assert process.poll() is None
            if mode in ('extra-output', 'nonzero'):
                with pytest.raises(ValueError):
                    session.issue(seconds=2)
            else:
                assert session.issue(seconds=2) == b'{"ee":"bb","worker":"aa"}'
                with pytest.raises(ValueError):
                    session.issue(seconds=2)
    assert process.poll() is not None
