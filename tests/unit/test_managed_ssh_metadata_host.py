"""Host metadata installer validates exact public return before signing."""

import base64
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_ssh_metadata_plan import metadata_payload, metadata_plan
from tests.unit.test_managed_ssh_metadata_plan import authority  # noqa: F401,F811


@pytest.fixture(scope='module')
def public():
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return {'public_der': base64.b64encode(der).decode(), 'public_sha256': sha256(der).hexdigest()}


@pytest.mark.parametrize('variant', ['valid', 'wrong-pin', 'tampered-payload', 'wrong-plan', 'extra'])
def test_metadata_preparation_validation(authority, public, variant):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_host import validate_prepared

    issuer, receipt, now, _ = authority
    plan = metadata_plan(issuer, receipt, now=now)
    result = {
        'schema': 'kaori.local.managed_ssh_metadata.prepared.v1',
        'plan_ref': plan.fingerprint,
        'public': dict(public),
        'payload': metadata_payload(issuer, receipt, public['public_sha256'], now=now),
    }
    if variant == 'wrong-pin':
        result['public']['public_sha256'] = '9' * 64
    if variant == 'tampered-payload':
        result['payload']['source_sha'] = '9' * 40
    if variant == 'wrong-plan':
        result['plan_ref'] = '9' * 64
    if variant == 'extra':
        result['token'] = 'forbidden'
    if variant == 'valid':
        payload, pin = validate_prepared(result, issuer, receipt, now=now)
        assert payload == result['payload'] and pin == public['public_sha256']
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            validate_prepared(result, issuer, receipt, now=now)


def test_workspace_collection_command_has_no_token_and_exact_receipt(authority):  # noqa: F811
    from scripts.devcontainer.managed_ssh_metadata_host import parse_collection, workspace_collect_args

    issuer, receipt, _, _ = authority
    args = workspace_collect_args('fixture-workspace', issuer, receipt)
    assert args[:3] == ['exec', '-i', '--user']
    assert 'collect-enrolled-openbao-ssh' in args and receipt.record in args
    assert args[args.index('--instance-id') + 1] == str(issuer.issuer_instance_id)
    assert (
        parse_collection(
            b'Committed metadata: 2 records, including the verified enrolled version.\nMetadata only; access grants, trust, and execution unchanged.\n'
        )
        == 2
    )
    for output in (
        b'garbage',
        b'Committed metadata: 0 records, including the verified enrolled version.\n',
        b'Committed metadata: 201 records, including the verified enrolled version.\n',
    ):
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            parse_collection(output)


@pytest.mark.parametrize('variant', ['fresh', 'due', 'same-generation', 'uncertain'])
def test_host_refresh_once_per_generation(monkeypatch, tmp_path, variant):
    from types import SimpleNamespace

    from scripts.devcontainer.managed_ssh_metadata_host import MetadataHost

    meta = object.__new__(MetadataHost)
    meta.host = SimpleNamespace(directory=tmp_path)
    meta.plan = SimpleNamespace(fingerprint='a' * 64)
    tmp_path.chmod(0o700)
    calls = []
    meta.status = lambda _: {
        'due': variant == 'due' and not calls or variant in ('same-generation', 'uncertain'),
        'generation': 'c' * 64 if calls and variant == 'due' else 'b' * 64,
    }

    def collect(_):
        calls.append('collect')
        if variant == 'uncertain':
            raise ValueError('fixture')
        return 2

    meta.collect = collect
    if variant in ('fresh', 'due'):
        assert meta.maybe_refresh(object()) == (2 if variant == 'due' else None)
        assert calls == (['collect'] if variant == 'due' else [])
    else:
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            meta.maybe_refresh(object())
        with pytest.raises(ValueError, match='Managed SSH metadata'):
            meta.maybe_refresh(object())
        assert calls == ['collect']
