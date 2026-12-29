"""Installer public-key custody and exact native enrollment adapters."""

from datetime import timedelta
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize('variant', ['valid', 'wrong-plan', 'wrong-key', 'private-field', 'same-role', 'expired'])
def test_installer_builds_exact_permit_and_root_enrollment_only(tmp_path, monkeypatch, variant):
    from cryptography.hazmat.primitives.asymmetric import rsa

    from scripts.devcontainer import managed_ssh_evidence_installer as installer
    from tests.unit.test_managed_ssh_evidence_plan import PROJECT, selection

    value, now = selection()
    dep = value.native.deployment
    issuer = SimpleNamespace(
        project=PROJECT,
        connection_id=2,
        issuer_instance_id=dep.scope.instance_id,
        deployment_ref=dep.scope.deployment_ref,
        cluster_id=dep.transit.cluster_id,
        key_sha256=dep.transit.key_sha256,
        source_owner_id=dep.source_owner_id,
        checker_id=dep.checker_id,
        key_version=1,
        source_sha='a' * 40,
        job_image='sha256:' + 'b' * 64,
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=30),
    )
    tmp_path.chmod(0o700)
    bundle = installer.prepare_installed_role_identities(value, issuer, tmp_path, now=now)
    if variant == 'wrong-plan':
        bundle['plan_ref'] = '0' * 64
    if variant == 'wrong-key':
        bundle['identities']['sign']['public_sha256'] = '0' * 64
    if variant == 'private-field':
        bundle['identities']['sign']['private_key'] = 'invalid'
    if variant == 'same-role':
        bundle['identities']['inspect'] = bundle['identities']['sign']
    if variant == 'expired':
        issuer.expires_at = now
    calls = []

    def reconcile(selection, **kwargs):
        assert all(isinstance(key, rsa.RSAPublicKey) for key in kwargs['identities'])
        calls.append(kwargs['raw'])
        return 'complete'

    monkeypatch.setattr(installer, 'install_managed_evidence', reconcile)
    if variant == 'valid':
        payload = installer.installation_payload(value, issuer, bundle, now=now)
        assert payload['plan_fingerprint'] == bundle['plan_ref']
        assert payload['sign_identity_sha256'] != payload['inspect_identity_sha256']
        assert (
            installer.reconcile_installed_role_metadata(
                value,
                issuer,
                bundle,
                raw=b'fixture',
                pin=b'fixture',
                transport=object(),
                bootstrap_root='fixture-token',
                authority_current=lambda _: True,
                clock=lambda: now,
            )
            == 'complete'
        )
        assert calls == [b'fixture']
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            installer.installation_payload(value, issuer, bundle, now=now)
        with pytest.raises(Exception, match='Managed SSH'):
            installer.reconcile_installed_role_metadata(
                value,
                issuer,
                bundle,
                raw=b'fixture',
                pin=b'fixture',
                transport=object(),
                bootstrap_root='fixture-token',
                authority_current=lambda _: True,
                clock=lambda: now,
            )
        assert not calls
