"""The offline helper stages bytes, never grants receipt authority."""

import json
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki.issuer_authority import deployment_identity_ref


def test_operator_can_prepare_and_check_bytes_without_a_signing_key(tmp_path):
    signing_key = Ed25519PrivateKey.generate()
    issuer_key = Ed25519PrivateKey.generate()
    issuer_digest = sha256(issuer_key.public_key().public_bytes_raw()).hexdigest()
    scope = CredentialIssuerScope(11, 'openbao', '', 'lab-kv', '')
    transit = TransitIssuerBinding(
        'openbao',
        'https://lab.invalid:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'transit',
        'lab',
        1,
        issuer_digest,
    )
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': issuer_digest,
        'source_owner_id': 201,
        'checker_id': 202,
        'issued_at': (now - timedelta(seconds=5)).isoformat(),
        'expires_at': (now + timedelta(minutes=1)).isoformat(),
    }
    source, pin, signature = (tmp_path / name for name in ('draft.json', 'root.pub', 'signature.hex'))
    source.write_text(json.dumps(payload, indent=2))
    command = [sys.executable, '-m', 'scripts.devcontainer.issuer_receipt', str(source)]
    statement = subprocess.check_output(command)
    assert json.loads(statement) == payload
    assert not statement.endswith(b'\n')
    verify = [*command, '--root-pin', str(pin), '--signature', str(signature)]
    pin.write_text(signing_key.public_key().public_bytes_raw().hex())
    signature.write_text(signing_key.sign(statement).hex())
    envelope = json.loads(subprocess.check_output(verify))
    assert envelope == {'payload': payload, 'signature': signature.read_text()}
    for key in (issuer_key, Ed25519PrivateKey.generate()):
        pin.write_text((key if key is issuer_key else signing_key).public_key().public_bytes_raw().hex())
        signature.write_text(key.sign(statement).hex())
        result = subprocess.run(verify, capture_output=True, check=False)
        assert result.returncode == 1
        assert result.stdout == b''


def test_signed_payload_requires_exact_independent_pin_and_accepts_one_envelope(tmp_path):
    import os

    import pytest
    from cryptography.hazmat.primitives import serialization

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import issuer_receipt

    deployment = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    digest = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        digest,
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': digest,
        'source_owner_id': 1,
        'checker_id': 2,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=5)).isoformat(),
    }
    key_path = tmp_path / 'root.key'
    key_path.write_bytes(
        deployment.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    pin = deployment.public_key().public_bytes_raw().hex()
    receipt = issuer_receipt.sign_deployment_evidence(canonical_statement(payload), key_path, pin, now=now)
    assert json.loads(receipt)['payload'] == payload
    assert b'PRIVATE KEY' not in receipt
    for wrong in (issuer.public_key().public_bytes_raw().hex(), '0' * 64):
        with pytest.raises(ValueError):
            issuer_receipt.sign_deployment_evidence(canonical_statement(payload), key_path, wrong, now=now)
    with pytest.raises(ValueError):
        issuer_receipt.sign_deployment_evidence(
            canonical_statement({**payload, 'checker_id': 1}),
            key_path,
            pin,
            now=now,
        )
    os.chmod(key_path, 0o644)
    with pytest.raises(ValueError):
        issuer_receipt.sign_deployment_evidence(canonical_statement(payload), key_path, pin, now=now)


def test_signing_input_is_bound_to_current_approved_actors_and_provider(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    import pytest

    from app.infrastructure_automation import issuer_setup_review as review
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerObservation
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint
    from app.secrets_pki import issuer_web
    from scripts.devcontainer import issuer_receipt

    now = datetime.now(UTC)
    public = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        sha256(public).hexdigest(),
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    expires = (now + timedelta(minutes=5)).isoformat()
    record = {'state': 'approved', 'requester_id': 201, 'reviewer_id': 202, 'expires_at': expires}
    event = SimpleNamespace(id=10, actor_user_id=202, action=review._ACTIONS['approved'], metadata_json=record)
    monkeypatch.setattr(review.db, 'session', SimpleNamespace(get=lambda *_a, **_kw: object()))
    monkeypatch.setattr(review, 'local_connection', lambda _: True)
    monkeypatch.setattr(review, '_latest', lambda *_: event)
    monkeypatch.setattr(review, '_participants_current', lambda _: True)
    selection = Mock(return_value=(scope, transit.endpoint, transit.cluster_id))
    monkeypatch.setattr(issuer_web, '_native_setup_deployment', selection)
    read = Mock(return_value=TransitIssuerObservation(transit, public.hex(), now))
    monkeypatch.setattr(native_checkpoint, 'read_local_deployment_issuer', read)
    payload = json.loads(issuer_receipt.prepare_approved_deployment_evidence(2))
    assert (payload['source_owner_id'], payload['checker_id'], payload['expires_at']) == (201, 202, expires)
    read.assert_called_once_with(transit.cluster_id)
    read.reset_mock()
    monkeypatch.setattr(review, '_participants_current', lambda _: False)
    with pytest.raises(ValueError, match='approval required'):
        issuer_receipt.prepare_approved_deployment_evidence(2)
    read.assert_not_called()
    monkeypatch.setattr(review, '_participants_current', lambda _: True)
    selection.side_effect = [(scope, transit.endpoint, transit.cluster_id), None]
    with pytest.raises(ValueError, match='scope changed'):
        issuer_receipt.prepare_approved_deployment_evidence(2)


def test_publisher_installs_only_exact_signed_evidence_and_reads_it_back(tmp_path, monkeypatch):
    from pathlib import Path

    import pytest

    from app.common.credential_version_proof import canonical_statement
    from app.secrets_pki import issuer_authority
    from scripts.devcontainer import issuer_receipt

    signing = Ed25519PrivateKey.generate()
    public = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    digest = sha256(public).hexdigest()
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        digest,
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': digest,
        'source_owner_id': 201,
        'checker_id': 202,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=5)).isoformat(),
    }
    statement = canonical_statement(payload)
    signed = canonical_statement({'payload': payload, 'signature': signing.sign(statement).hex()})
    pin = tmp_path / 'root.pub'
    pin.write_bytes(signing.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    name = f'deployment-{scope.deployment_ref}.json'
    with pytest.raises(ValueError):
        issuer_receipt.install_signed_deployment_evidence(signed + b'x', statement, tmp_path, now=now)
    with pytest.raises(ValueError):
        issuer_receipt.install_signed_deployment_evidence(
            signed,
            canonical_statement({**payload, 'checker_id': 203}),
            tmp_path,
            now=now,
        )
    assert not (tmp_path / name).exists()
    receipt = issuer_receipt.install_signed_deployment_evidence(signed, statement, tmp_path, now=now)
    assert receipt == sha256(signed).hexdigest()
    assert issuer_receipt.install_signed_deployment_evidence(signed, statement, tmp_path, now=now) == receipt
    monkeypatch.setattr(issuer_authority, '_read_authority_file', lambda name: (Path(tmp_path) / name).read_bytes())
    resolved = issuer_authority.resolve_deployment_authority(scope, now=now)
    assert resolved is not None
    assert resolved.evidence_ref == receipt
    assert resolved.checker_id == 202
    existing = tmp_path / name
    assert existing.stat().st_mode & 0o777 == 0o444
    existing.unlink()
    (tmp_path / name).symlink_to(pin)
    with pytest.raises((ValueError, OSError)):
        issuer_receipt.install_signed_deployment_evidence(signed, statement, tmp_path, now=now)


def test_receipt_publication_on_real_read_only_runtime_mount(monkeypatch):
    import os
    from pathlib import Path

    import pytest

    from app.common.credential_version_proof import (
        CredentialVersionSelector,
        ProviderCredentialVersionSelector,
        canonical_statement,
        provider_credential_version_statement,
    )
    from app.secrets_pki import credential_evidence_publication
    from app.secrets_pki.issuer_authority import resolve_deployment_authority, resolve_typed_credential_evidence
    from scripts.devcontainer.issuer_receipt import (
        install_openbao_credential_evidence,
        install_signed_deployment_evidence,
    )

    if os.getenv('KAORI_TEST_ISOLATED_ISSUER_PUBLICATION') != '1':
        pytest.skip('requires disposable dual-mount issuer volume')
    publisher = Path('/publisher')
    runtime = Path('/run/kaori/issuer-authority')
    assert os.statvfs(runtime).f_flag & os.ST_RDONLY
    assert not os.statvfs(publisher).f_flag & os.ST_RDONLY
    assert not list(publisher.iterdir())
    signing = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    digest = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        digest,
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': digest,
        'source_owner_id': 201,
        'checker_id': 202,
        'issued_at': now.isoformat(),
        'expires_at': (now + timedelta(minutes=2)).isoformat(),
    }
    pin = publisher / 'root.pub'
    pin.write_text(signing.public_key().public_bytes_raw().hex())
    pin.chmod(0o444)
    statement = canonical_statement(payload)
    signed = canonical_statement({'payload': payload, 'signature': signing.sign(statement).hex()})
    assert resolve_deployment_authority(scope, now=now) is None
    receipt = install_signed_deployment_evidence(signed, statement, publisher, now=now)
    installed = resolve_deployment_authority(scope, now=now)
    assert installed is not None and installed.evidence_ref == receipt
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        1,
        '11111111-2222-4333-8444-555555555555',
        1,
        CredentialVersionSelector(scope.instance_id, '', scope.mount, 'a' * 64, 1, now.isoformat()),
    )
    ref = 'b' * 64
    monkeypatch.setattr(credential_evidence_publication, '_current_publication_issuer', lambda *a, **k: ref)
    expires = now + timedelta(minutes=1)
    version_statement = provider_credential_version_statement(selector, issued_at=now, expires_at=expires)
    assert version_statement is not None
    proof_args = dict(
        deployment=installed,
        verification_key=issuer.public_key(),
        issued_at=now,
        expires_at=expires,
        now=now,
    )
    credential_payload = credential_evidence_publication.prepare_credential_evidence_payload(
        selector,
        issuer_evidence_ref=ref,
        issuer_signature=issuer.sign(version_statement),
        **proof_args,
    )
    assert credential_payload is not None
    credential_ref = install_openbao_credential_evidence(
        publisher,
        selector=selector,
        payload=credential_payload,
        independent_signature=signing.sign(credential_payload),
        **proof_args,
    )
    proof = resolve_typed_credential_evidence(
        selector,
        deployment=installed,
        issuer_evidence_ref=ref,
        verification_key=issuer.public_key(),
        now=now,
    )
    assert proof is not None and proof.evidence_ref == credential_ref
    assert (
        resolve_typed_credential_evidence(
            selector,
            deployment=installed,
            issuer_evidence_ref=ref,
            verification_key=issuer.public_key(),
            now=expires,
        )
        is None
    )

    # Renew the same exact version only after its initial proof expires.
    from app.secrets_pki.issuer_authority import credential_evidence_name

    first_path = publisher / credential_evidence_name(selector)
    original = first_path.read_bytes()
    next_time = expires
    next_expiry = next_time + timedelta(seconds=30)
    next_statement = provider_credential_version_statement(selector, issued_at=next_time, expires_at=next_expiry)
    assert next_statement is not None
    next_args = dict(proof_args, issued_at=next_time, expires_at=next_expiry, now=next_time)
    next_payload = credential_evidence_publication.prepare_credential_evidence_payload(
        selector, issuer_evidence_ref=ref, issuer_signature=issuer.sign(next_statement), **next_args
    )
    assert next_payload is not None
    next_ref = install_openbao_credential_evidence(
        publisher,
        selector=selector,
        payload=next_payload,
        independent_signature=signing.sign(next_payload),
        **next_args,
    )
    assert next_ref != credential_ref
    assert first_path.read_bytes() == original
    next_path = publisher / credential_evidence_name(selector, 1)
    assert next_path.is_file()
    latest = resolve_typed_credential_evidence(
        selector, deployment=installed, issuer_evidence_ref=ref, verification_key=issuer.public_key(), now=next_time
    )
    assert latest is not None and latest.evidence_ref == next_ref and latest.expires_at == next_expiry
    assert (
        install_openbao_credential_evidence(
            publisher,
            selector=selector,
            payload=next_payload,
            independent_signature=signing.sign(next_payload),
            **next_args,
        )
        == next_ref
    )

    renewed_at = now + timedelta(minutes=3)
    assert resolve_deployment_authority(scope, now=renewed_at) is None
    renewed_payload = {
        **payload,
        'issued_at': renewed_at.isoformat(),
        'expires_at': (renewed_at + timedelta(minutes=5)).isoformat(),
    }
    renewed_statement = canonical_statement(renewed_payload)
    renewed_signed = canonical_statement(
        {
            'payload': renewed_payload,
            'signature': signing.sign(renewed_statement).hex(),
        }
    )
    renewed_ref = install_signed_deployment_evidence(renewed_signed, renewed_statement, publisher, now=renewed_at)
    resolved = resolve_deployment_authority(scope, now=renewed_at)
    assert resolved is not None and resolved.evidence_ref == renewed_ref
    archived = runtime / f'.expired-deployment-{scope.deployment_ref}.json-{sha256(signed).hexdigest()}'
    assert archived.read_bytes() == signed
    assert (
        resolve_typed_credential_evidence(
            selector,
            deployment=resolved,
            issuer_evidence_ref=ref,
            verification_key=issuer.public_key(),
            now=renewed_at,
        )
        is None
    )
    with pytest.raises(OSError):
        (runtime / 'cannot-write').write_text('denied')


def test_expired_deployment_receipt_renewal_preserves_history(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    import pytest

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import issuer_receipt

    signing = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    digest = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        digest,
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    base = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': digest,
        'source_owner_id': 201,
        'checker_id': 202,
    }

    def pair(issued, expires, **changes):
        payload = {**base, **changes, 'issued_at': issued.isoformat(), 'expires_at': expires.isoformat()}
        approved = canonical_statement(payload)
        return canonical_statement({'payload': payload, 'signature': signing.sign(approved).hex()}), approved

    old_now = now - timedelta(hours=2)
    original, approval = pair(old_now, now - timedelta(hours=1))
    renewed, next_approval = pair(now, now + timedelta(minutes=5))
    competitor, competitor_approval = pair(now, now + timedelta(minutes=6))
    pin = tmp_path / 'root.pub'
    pin.write_bytes(signing.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    target = tmp_path / f'deployment-{scope.deployment_ref}.json'
    archive = tmp_path / f'.expired-{target.name}-{sha256(original).hexdigest()}'
    install = issuer_receipt.install_signed_deployment_evidence
    install(original, approval, tmp_path, now=old_now)
    with pytest.raises(ValueError):
        install(renewed, next_approval, tmp_path, now=old_now)
    assert target.read_bytes() == original
    assert not archive.exists()

    wrong, wrong_approval = pair(now, now + timedelta(minutes=5), checker_id=203)
    with pytest.raises(ValueError):
        install(wrong, wrong_approval, tmp_path, now=now)
    assert target.read_bytes() == original
    assert not archive.exists()

    def attempt(args):
        try:
            return install(*args, tmp_path, now=now)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, [(renewed, next_approval), (competitor, competitor_approval)]))
    assert sum(result is not None for result in results) == 1
    installed = target.read_bytes()
    assert installed in (renewed, competitor)
    assert archive.read_bytes() == original
    assert archive.stat().st_mode & 0o777 == 0o444
    assert target.stat().st_mode & 0o777 == 0o444
    chosen = next_approval if installed == renewed else competitor_approval
    assert install(installed, chosen, tmp_path, now=now) == sha256(installed).hexdigest()
    assert archive.read_bytes() == original
    with pytest.raises(ValueError):
        install(original, approval, tmp_path, now=now)


def test_expired_receipt_renewal_denies_invalid_history_and_archive_collision(tmp_path, monkeypatch):
    import pytest

    from app.common.credential_version_proof import canonical_statement
    from scripts.devcontainer import issuer_receipt

    signing = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    digest = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding(
        'openbao',
        'https://secret-store:8200',
        '00000000-0000-0000-0000-000000000011',
        '',
        'kaori-x300-issuer',
        'kubespray-issuer',
        1,
        digest,
    )
    scope = CredentialIssuerScope(11, 'openbao', '', 'kaori-automation', '')
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    now = datetime.now(UTC)
    base = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': digest,
        'source_owner_id': 201,
        'checker_id': 202,
    }

    def pair(issued, expires):
        payload = {**base, 'issued_at': issued.isoformat(), 'expires_at': expires.isoformat()}
        approved = canonical_statement(payload)
        return canonical_statement({'payload': payload, 'signature': signing.sign(approved).hex()}), approved

    old_now = now - timedelta(hours=2)
    original, approval = pair(old_now, now - timedelta(hours=1))
    renewed, next_approval = pair(now, now + timedelta(minutes=5))
    pin = tmp_path / 'root.pub'
    pin.write_bytes(signing.public_key().public_bytes_raw().hex().encode())
    pin.chmod(0o444)
    target = tmp_path / f'deployment-{scope.deployment_ref}.json'
    archive = tmp_path / f'.expired-{target.name}-{sha256(original).hexdigest()}'
    install = issuer_receipt.install_signed_deployment_evidence
    install(original, approval, tmp_path, now=old_now)
    target.chmod(0o644)
    target.write_bytes(original + b'x')
    target.chmod(0o444)
    with pytest.raises(ValueError):
        install(renewed, next_approval, tmp_path, now=now)
    assert target.read_bytes() == original + b'x'
    target.chmod(0o644)
    target.write_bytes(original)
    target.chmod(0o444)
    archive.write_bytes(b'conflicting evidence')
    archive.chmod(0o444)
    with pytest.raises(ValueError):
        install(renewed, next_approval, tmp_path, now=now)
    assert target.read_bytes() == original
    assert archive.read_bytes() == b'conflicting evidence'
    archive.unlink()  # Disposable fixture only.

    def interrupted(*args, **kwargs):
        raise OSError('simulated installer interruption')

    with monkeypatch.context() as patch:
        patch.setattr(issuer_receipt.os, 'replace', interrupted)
        with pytest.raises(OSError):
            install(renewed, next_approval, tmp_path, now=now)
    assert target.read_bytes() == original
    assert archive.read_bytes() == original
    assert install(renewed, next_approval, tmp_path, now=now) == sha256(renewed).hexdigest()
    assert archive.read_bytes() == original
