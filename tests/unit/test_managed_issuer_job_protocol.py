"""Public-only host/isolated possession transport, no arbitrary signer command."""

from io import BytesIO

import pytest

from app.common.credential_version_proof import canonical_statement

BUNDLE = {
    'possession': {'challenge_sha256': 'a' * 64},
    'public_key_hex': 'b' * 64,
    'key_version': 1,
    'deployment_evidence_ref': 'c' * 64,
    'checker_id': 2,
}


def frame(value):
    return canonical_statement(value) + b'\n'


@pytest.mark.parametrize(
    'fault', [None, 'changed', 'wrong-digest', 'extra', 'wrong-proof', 'multiple', 'oversize', 'premature']
)
def test_host_exchange_requires_current_exact_challenge_and_one_result(fault):
    from scripts.devcontainer import managed_issuer_protocol as job

    req = {'schema': 'kaori.issuer.possession.request.v1', 'challenge_sha256': 'a' * 64}
    sig = 'vault:v1:' + 'A' * 86 + '=='
    result = {'schema': 'kaori.issuer.possession.result.v1', 'challenge_sha256': 'a' * 64, 'signature': sig}
    if fault == 'wrong-digest':
        req['challenge_sha256'] = 'd' * 64
    if fault == 'extra':
        req['arbitrary'] = 'refused'
    if fault == 'wrong-proof':
        result['signature'] = 'vault:v2:invalid'
    frames = frame(req) + frame(result)
    if fault == 'multiple':
        frames += frame(result)
    if fault == 'oversize':
        frames = b'x' * 40000 + b'\n'
    if fault == 'premature':
        frames = frame(result)
    output = BytesIO()

    def pending():
        return BUNDLE | ({'checker_id': 9} if fault == 'changed' else {})

    if fault is None:
        assert job.drive_public_exchange(BytesIO(frames), output, expected=BUNDLE, read_pending=pending) == sig
        assert output.getvalue() == frame({'schema': 'kaori.issuer.possession.pending.v1', 'bundle': BUNDLE})
    else:
        with pytest.raises(ValueError):
            job.drive_public_exchange(BytesIO(frames), output, expected=BUNDLE, read_pending=pending)
