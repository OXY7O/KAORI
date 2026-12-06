"""Source and host-only qualification for the disposable proxy fixture (#5756)."""

import shutil
from copy import deepcopy

import pytest

from scripts.devcontainer import qualify_native_proxy as fixture


@pytest.mark.skipif(not shutil.which('openssl'), reason='host OpenSSL unavailable')
def test_synthetic_certificate_generation(tmp_path):
    fixture.generate_certificates(tmp_path)
    assert (tmp_path / 'reader.crt').read_bytes() != (tmp_path / 'wrong.crt').read_bytes()
    assert (tmp_path / 'reader.key').read_bytes() != (tmp_path / 'wrong.key').read_bytes()
    assert (tmp_path / 'reader.crt').read_bytes() != (tmp_path / 'replacement.crt').read_bytes()
    assert (tmp_path / 'reader.key').read_bytes() != (tmp_path / 'replacement.key').read_bytes()
    assert all((tmp_path / name).is_file() for name in ('ca.crt', 'server.crt', 'server.key'))
    names = ('reader', 'replacement', 'registration-old', 'registration-new')
    assert len({(tmp_path / f'{name}.crt').read_bytes() for name in names}) == 4
    assert len({(tmp_path / f'{name}.key').read_bytes() for name in names}) == 4


@pytest.mark.parametrize(
    'changes',
    [
        {'NetworkMode': 'bridge'},
        {'Privileged': True},
        {'ReadonlyRootfs': False},
        {'PortBindings': {'8200/tcp': [{'HostPort': '8200'}]}},
    ],
)
def test_fixture_container_isolation(changes):
    row = {'HostConfig': {'NetworkMode': 'none', 'Privileged': False, 'ReadonlyRootfs': True}, 'Mounts': []}
    assert fixture.qualified_container(row)
    row['HostConfig'].update(changes)
    assert not fixture.qualified_container(row)


def test_bind_mount_denied():
    row = {'HostConfig': {'NetworkMode': 'none', 'Privileged': False, 'ReadonlyRootfs': True}, 'Mounts': []}
    changed = deepcopy(row)
    changed['Mounts'].append({'Type': 'bind'})
    assert not fixture.qualified_container(changed)


@pytest.mark.parametrize(
    'raw,expected',
    [
        (b'Error parsing configuration: private material', ('CONFIG',)),
        (b'error authenticating: Code: 403 token=private', ('AUTH', 'HTTP_403')),
        (b'x509: unknown issuer; connection refused', ('TLS', 'CONNECTION')),
        (b'permission denied; Code: 400', ('PERMISSION', 'HTTP_400')),
        (b'unknown secret content', ('UNCLASSIFIED',)),
    ],
)
def test_sanitized_diagnostic(raw, expected):
    assert fixture.diagnostic_codes(raw) == expected


def valid_token():
    return {
        'ttl': 29,
        'renewable': True,
        'policies': ['fixture-reader'],
        'accessor': 'synthetic',
        'type': 'service',
        'creation_ttl': fixture.TTL,
        'explicit_max_ttl': fixture.MAX_TTL,
    }


@pytest.mark.parametrize(
    'change,expected',
    [
        ({'ttl': 0}, 'REMAINING_TTL'),
        ({'ttl': 31}, 'REMAINING_TTL'),
        ({'ttl': True}, 'REMAINING_TTL'),
        ({'renewable': False}, 'RENEWABLE'),
        ({'policies': ['root']}, 'POLICIES'),
        ({'policies': ['default', 'fixture-reader']}, 'POLICIES'),
        ({'accessor': ''}, 'ACCESSOR'),
        ({'type': 'batch'}, 'TOKEN_TYPE'),
        ({'creation_ttl': 90}, 'CREATION_TTL'),
        ({'explicit_max_ttl': 0}, 'EXPLICIT_MAX_TTL'),
        ({'explicit_max_ttl': 91}, 'EXPLICIT_MAX_TTL'),
    ],
)
def test_token_contract(change, expected):
    valid = valid_token()
    assert fixture.token_contract(valid)
    invalid = {**valid, **change}
    assert not fixture.token_contract(invalid)
    assert fixture.token_contract_failures(invalid) == (expected,)


@pytest.mark.parametrize('ttl', [1, 30, 31, 90])
def test_auto_auth_remaining_ttl_within_explicit_maximum(ttl):
    assert fixture.token_contract({**valid_token(), 'ttl': ttl}, auto_auth=True)


@pytest.mark.parametrize(
    'change,expected',
    [
        ({'ttl': 91}, 'REMAINING_TTL'),
        ({'ttl': 0}, 'REMAINING_TTL'),
        ({'ttl': True}, 'REMAINING_TTL'),
        ({'creation_ttl': 90}, 'CREATION_TTL'),
        ({'explicit_max_ttl': 0}, 'EXPLICIT_MAX_TTL'),
        ({'explicit_max_ttl': 91}, 'EXPLICIT_MAX_TTL'),
        ({'policies': ['root']}, 'POLICIES'),
        ({'renewable': False}, 'RENEWABLE'),
        ({'type': 'batch'}, 'TOKEN_TYPE'),
        ({'accessor': ''}, 'ACCESSOR'),
    ],
)
def test_auto_auth_cannot_bypass_token_contract(change, expected):
    invalid = {**valid_token(), **change}
    assert not fixture.token_contract(invalid, auto_auth=True)
    assert fixture.token_contract_failures(invalid, auto_auth=True) == (expected,)


def test_token_contract_diagnostic_never_emits_values(capsys):
    invalid = {
        **valid_token(),
        'ttl': 91,
        'policies': ['private-policy'],
        'id': 'private-token',
        'accessor': 'private-accessor',
    }
    with pytest.raises(ValueError, match='PROXY_TOKEN_LOOKUP_TOKEN_CONTRACT'):
        fixture.require_token_contract(invalid, 'PROXY_TOKEN_LOOKUP_TOKEN_CONTRACT', auto_auth=True)
    assert capsys.readouterr().out == 'TOKEN_CONTRACT_DIAGNOSTIC=POLICIES,REMAINING_TTL\n'


@pytest.mark.parametrize('hidden', [None, ''])
def test_proxy_view_requires_operator_evidence_for_hidden_accessor(hidden):
    data = {**valid_token(), 'accessor': hidden}
    assert fixture.token_contract(data, auto_auth=True, proxy_view=True)
    assert not fixture.token_contract(data, auto_auth=True)
    assert fixture.proxy_accessor_matches(data, 'operator-accessor')


def test_proxy_visible_accessor_must_match_operator():
    assert fixture.proxy_accessor_matches({'accessor': 'a'}, 'a')
    assert not fixture.proxy_accessor_matches({'accessor': 'b'}, 'a')
    assert not fixture.proxy_accessor_matches({'accessor': False}, 'a')


@pytest.mark.parametrize(
    'change,expected',
    [
        ({'policies': ['root']}, 'POLICIES'),
        ({'renewable': False}, 'RENEWABLE'),
        ({'type': 'batch'}, 'TOKEN_TYPE'),
        ({'creation_ttl': 90}, 'CREATION_TTL'),
        ({'explicit_max_ttl': 0}, 'EXPLICIT_MAX_TTL'),
        ({'ttl': 91}, 'REMAINING_TTL'),
    ],
)
def test_proxy_view_does_not_relax_other_contract_fields(change, expected):
    data = {**valid_token(), 'accessor': '', **change}
    assert fixture.token_contract_failures(data, auto_auth=True, proxy_view=True) == (expected,)


def test_operator_accessor_list_shapes():
    assert fixture.accessor_set(['root', 'reader']) == {'root', 'reader'}
    assert fixture.accessor_set({'data': {'keys': ['root', 'reader']}}) == {'root', 'reader'}


@pytest.mark.parametrize('response', [None, {}, [], [''], ['a', 'a'], [123]])
def test_invalid_operator_accessor_list(response):
    if response == []:
        assert fixture.accessor_set(response) == set()
    else:
        with pytest.raises(ValueError, match='OPERATOR_ACCESSOR_LIST'):
            fixture.accessor_set(response)


def test_operator_accessor_is_unique_and_preserves_baseline():
    baseline = {'root'}
    assert fixture.observed_accessor(baseline, {'root'}) is None
    assert fixture.observed_accessor(baseline, {'root', 'first'}) == 'first'
    assert fixture.observed_accessor(baseline, {'root', 'second'}) == 'second'
    with pytest.raises(ValueError, match='OPERATOR_ACCESSOR_BASELINE'):
        fixture.observed_accessor(baseline, {'first'})
    with pytest.raises(ValueError, match='OPERATOR_ACCESSOR_AMBIGUOUS'):
        fixture.observed_accessor(baseline, {'root', 'first', 'second'})


@pytest.mark.parametrize(
    'returncode,stderr,expected',
    [
        (2, b'Code: 403. Errors:', True),
        (2, b'Code: 503. Errors:', True),
        (2, b'Code: 400. Errors:', True),
        (2, b'Code: 500. Errors:', True),
        (0, b'Code: 403. Errors:', False),
        (2, b'Code: 4030. Errors:', False),
        (2, b'Code: 404. Errors:', False),
        (2, b'connection refused', False),
        (2, b'unknown flag', False),
    ],
)
def test_interrupted_replacement_requires_http_failure(returncode, stderr, expected):
    assert fixture.interrupted_replacement_denied(returncode, stderr) is expected


@pytest.mark.parametrize(
    ('kind', 'code', 'stderr', 'expected'),
    [
        ('certificate', 2, b'Code: 400. invalid certificate or no client certificate supplied', True),
        (
            'certificate',
            2,
            b'Code: 400. no chain matching all constraints could be found for this login certificate',
            True,
        ),
        ('certificate', 2, b'Code: 400. Errors:', False),
        ('certificate', 2, b'Code: 403. Errors:', False),
        ('certificate', 2, b'Code: 503. Errors:', False),
        ('certificate', 2, b'x509: unknown issuer', False),
        ('certificate', 0, b'Code: 400. Errors:', False),
        ('token', 2, b'Code: 403. Errors:', True),
        ('token', 2, b'Code: 400. Errors:', False),
        ('token', 2, b'Code: 503. Errors:', False),
        ('token', 2, b'Code: 4030. Errors:', False),
        ('token', 2, b'Code: 403. Code: 500.', False),
        ('accessor', 2, b'Code: 400. Errors: invalid accessor', True),
        ('accessor', 2, b'Code: 400. Errors: other error', False),
        ('accessor', 2, b'Code: 403. Errors: invalid accessor', False),
        ('accessor', 0, b'Code: 400. Errors: invalid accessor', False),
        ('unknown', 2, b'Code: 403. Errors:', False),
    ],
)
def test_recovery_negative_proof_requires_specific_provider_denial(kind, code, stderr, expected):
    assert fixture.retired_credential_denied(code, stderr, kind=kind) is expected


def test_disposable_negative_proof_uses_two_native_prefixes_and_positive_controls():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/qualify_native_proxy.py').read_text()
    proof = source.split("stage = 'RECOVERY_NEGATIVE_CREDENTIAL_PROOF'", 1)[1]
    assert "('kaori-checkpoint-cert', 'checkpoint', 'reader', 'replacement')" in proof
    assert "('kaori-registration-cert', 'registration', 'registration-old', 'registration-new')" in proof
    assert proof.index('proof_login(mount, role, original)') < proof.index('proof_enroll(mount, role, replacement)')
    assert proof.index('proof_enroll(mount, role, replacement)') < proof.index('sys/leases/revoke-prefix/auth/{mount}/')
    assert proof.index('sys/leases/revoke-prefix/auth/{mount}/') < proof.index("kind='token'")
    assert "kind='accessor'" in proof
    assert 'other_token, other_accessor = old[1] if index == 0 else fresh[0]' in proof
    assert proof.index('proof_login(mount, role, replacement)') < proof.index(
        'DISPOSABLE_RECOVERY_NEGATIVE_PROOF=PASS 2/2'
    )


@pytest.mark.parametrize(
    ('ttl', 'elapsed', 'accepted'),
    [
        (300, 1, True),
        (16, 10, True),
        (16, 11, False),
        (15, 0, False),
        (0, 0, False),
        (301, 0, False),
        (True, 0, False),
        ('300', 0, False),
        (300, -1, False),
        (300, float('nan'), False),
    ],
)
def test_previous_token_denial_must_precede_natural_expiry(ttl, elapsed, accepted):
    assert fixture.within_previous_token_lifetime(ttl, elapsed) is accepted


def test_negative_proof_marker_requires_disposable_cleanup():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'scripts/devcontainer/qualify_native_proxy.py').read_text()
    proof = source.split("stage = 'RECOVERY_NEGATIVE_CREDENTIAL_PROOF'", 1)[1]
    assert proof.index('within_previous_token_lifetime(previous_ttl') < proof.index("kind='accessor'")
    assert proof.index("checked(['docker', 'rm', '-f', cid], stage)") < proof.index(
        'DISPOSABLE_RECOVERY_NEGATIVE_PROOF=PASS 2/2'
    )
