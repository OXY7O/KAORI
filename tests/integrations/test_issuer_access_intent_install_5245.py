"""Synthetic immutable installer intent tests; no deployed custody or files used."""

from datetime import timedelta
from pathlib import Path

import pytest

from app.common.credential_version_proof import canonical_statement
from app.secrets_pki import issuer_access_bootstrap as bootstrap
from scripts.devcontainer.issuer_access_intent import install_access_intent
from tests.integrations.test_issuer_access_bootstrap_preflight_5245 import (
    KEY,
    NOW,
    PIN,
    SCOPE,
    principal,
    signed_payload,
)
from tests.integrations.test_issuer_access_bootstrap_preflight_5245 import deployment as deployment


def fixture_intent(plan, nonce, *, now=NOW):
    import json

    approved = bootstrap.initial_role_intent_statement(plan, nonce, now=now)
    signed = canonical_statement({'payload': json.loads(approved), 'signature': KEY.sign(approved).hex()})
    return approved, signed


def test_distinct_intents_preserve_expired_evidence(tmp_path: Path, deployment):
    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    (tmp_path / 'root.pub').write_bytes(PIN)
    (tmp_path / f'deployment-{SCOPE.deployment_ref}.json').write_bytes(signed_payload())
    approved, signed = fixture_intent(plan, 'd' * 64)
    name = bootstrap.initial_role_intent_filename(plan.authorization_digest, 'd' * 64)
    first = install_access_intent(signed, approved, tmp_path, now=NOW)
    assert install_access_intent(signed, approved, tmp_path, now=NOW) == first
    with pytest.raises(ValueError):
        install_access_intent(signed, approved, tmp_path, now=NOW + timedelta(minutes=6))
    approved2, signed2 = fixture_intent(plan, 'e' * 64, now=NOW + timedelta(minutes=6))
    assert install_access_intent(signed2, approved2, tmp_path, now=NOW + timedelta(minutes=6)) != first
    assert (tmp_path / name).read_bytes() == signed
    assert bootstrap.initial_role_intent_filename(plan.authorization_digest, 'e' * 64) != name


def test_wrong_signature_or_plan_never_installed(tmp_path: Path, deployment):
    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    (tmp_path / 'root.pub').write_bytes(PIN)
    (tmp_path / f'deployment-{SCOPE.deployment_ref}.json').write_bytes(signed_payload())
    approved, signed = fixture_intent(plan, 'd' * 64)
    with pytest.raises(ValueError):
        install_access_intent(signed, approved + b' ', tmp_path, now=NOW)
    assert not list(tmp_path.glob('access-bootstrap-*'))


@pytest.mark.parametrize('approved_by_operator', [False, True])
def test_host_intent_pipeline_never_assigns_or_mounts_key(tmp_path, deployment, monkeypatch, approved_by_operator):
    import base64
    import builtins
    import hashlib
    import importlib.util
    import json
    from types import SimpleNamespace

    plan = bootstrap.build_initial_issuer_access_plan(
        deployment, principal(10), principal(20, super_admin=True), now=NOW
    )
    spec = importlib.util.spec_from_file_location(
        'portable_intent_fixture', Path('.devcontainer/initialize-portable.py')
    )
    assert spec and spec.loader
    host = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(host)
    identity = 'a' * 64
    sha = 'b' * 40
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    custody = tmp_path / '.kaori-deployment-signers' / identity
    custody.mkdir(parents=True)
    (custody / 'root.key').write_bytes(b'fixture-only')
    (custody / 'root.pub').write_bytes(PIN)
    monkeypatch.setattr(host.Path, 'home', lambda: tmp_path)
    monkeypatch.setattr(host, 'preflight', lambda: ('fixture-context', '', identity, sha))
    monkeypatch.setattr(host, 'ensure_deployment_signer', lambda path: PIN)
    monkeypatch.setattr(host.secrets, 'token_hex', lambda _: 'd' * 64)
    monkeypatch.setattr(host.shutil, 'which', lambda _: '/fixture/openssl')
    monkeypatch.setattr(host.sys, 'stdin', SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(
        host.sys, 'stdout', SimpleNamespace(isatty=lambda: True, write=lambda _: None, flush=lambda: None)
    )
    monkeypatch.setattr(
        host.sys, 'stderr', SimpleNamespace(isatty=lambda: True, write=lambda _: None, flush=lambda: None)
    )
    monkeypatch.setattr(
        builtins, 'input', lambda _: 'AUTHORIZE ' + plan.authorization_digest if approved_by_operator else 'NO'
    )
    approved, signed = fixture_intent(plan, 'd' * 64)
    digest = hashlib.sha256(signed).hexdigest()
    commands = []

    def fake_docker(context, args, **kwargs):
        commands.append(args)
        if args[0] == 'ps':
            output = b'c' * 64
        elif args[0] == 'exec' and 'rev-parse' in args:
            assert args[args.index('--user') + 1] == '1000:1000'
            output = sha.encode('ascii')
        elif args[0] == 'exec' and '--verify' in args:
            output = ('INITIAL_ISSUER_ACCESS_INTENT_VERIFIED=' + digest).encode('ascii')
        elif args[0] == 'exec':
            assert 'prepare-initial-issuer-access-intent' in args
            output = approved
        elif args[0] == 'volume':
            output = json.dumps(
                [
                    {
                        'Name': project + '-issuer-authority',
                        'Driver': 'local',
                        'Labels': {'org.kaori.issuer-authority.project': project},
                    }
                ]
            ).encode()
        elif args[0] == 'inspect':
            output = b'sha256:' + b'd' * 64
        else:
            assert args[0] == 'run' and args[args.index('--network') + 1] == 'none'
            assert str(custody) not in ' '.join(args)
            assert base64.b64decode(args[-2]) == approved and base64.b64decode(args[-1]) == signed
            output = ('INITIAL_ISSUER_ACCESS_INTENT_INSTALLED=' + digest).encode('ascii')
        return SimpleNamespace(returncode=0, stdout=output)

    monkeypatch.setattr(host, 'docker', fake_docker)
    monkeypatch.setattr(
        host.subprocess,
        'run',
        lambda args, **kwargs: SimpleNamespace(
            returncode=0, stdout=KEY.sign(approved) if args[0] == '/fixture/openssl' else b'archive'
        ),
    )
    if approved_by_operator:
        assert host.publish_initial_issuer_access_intent(plan.deployment_ref, plan.authorization_digest) == 0
        assert len([command for command in commands if command[0] == 'run']) == 1
    else:
        with pytest.raises(RuntimeError):
            host.publish_initial_issuer_access_intent(plan.deployment_ref, plan.authorization_digest)
        assert not any(command[0] == 'run' for command in commands)
