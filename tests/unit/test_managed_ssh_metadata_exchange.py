"""One private child handoff; public count only, exactly once."""

from io import BytesIO

import pytest

from scripts.devcontainer.managed_issuer_protocol import canonical_statement


@pytest.mark.parametrize(
    'variant', ['valid', 'wrong-ref', 'extra', 'duplicate', 'lost-current', 'wrong-count', 'refused']
)
def test_private_metadata_exchange(variant):
    from scripts.devcontainer.managed_ssh_metadata_exchange import CHILD, RESULT, drive_collection

    ref = 'a' * 64
    child = {'schema': CHILD, 'permit_ref': ref, 'token': 'fixture-child'}
    result = {'schema': RESULT, 'permit_ref': ref, 'count': 2, 'retired': True}
    if variant == 'wrong-ref':
        child['permit_ref'] = 'b' * 64
    if variant == 'extra':
        child['root'] = 'forbidden'
    if variant == 'wrong-count':
        result['count'] = 3
    if variant == 'refused':
        result['retired'] = False
    responses = [child, result]
    if variant == 'duplicate':
        responses.insert(1, child)
    read = BytesIO(b''.join(canonical_statement(v) + b'\n' for v in responses))
    write = BytesIO()
    calls = []
    checks = 0

    def current():
        nonlocal checks
        checks += 1
        return variant != 'lost-current' or checks < 2

    def collect(token):
        calls.append(token)
        return 2

    request = {'schema': 'fixture'}
    if variant == 'valid':
        assert drive_collection(read, write, request=request, permit_ref=ref, current=current, collect=collect) == 2
        assert calls == ['fixture-child']
        assert b'fixture-child' not in write.getvalue()
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            drive_collection(read, write, request=request, permit_ref=ref, current=current, collect=collect)
        assert len(calls) <= 1
