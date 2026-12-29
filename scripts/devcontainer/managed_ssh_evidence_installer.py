"""Installer-only managed SSH identity ceremony adapters.

The trusted installer holds its already-authorized native bootstrap session.
The key-custody writer and provider enrollment process are separate. Only
public DER and pins cross this boundary; no private role key or root token is
carried into the host service or web application.
"""

from __future__ import annotations

import base64
from datetime import timedelta

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.managed_ssh_evidence_install import _public_pin, install_managed_evidence
from scripts.devcontainer.managed_ssh_evidence_plan import managed_evidence_plan
from scripts.devcontainer.managed_ssh_evidence_role_custody import prepare_role_custody


def _deny():
    return ValueError('Managed SSH installer custody refused; preserve target.')


def _public_pair(identities):
    if type(identities) is not dict or set(identities) != {'sign', 'inspect'}:
        raise _deny()
    keys = []
    for purpose in ('sign', 'inspect'):
        entry = identities[purpose]
        if (
            type(entry) is not dict
            or set(entry) != {'public_der', 'public_sha256'}
            or type(entry['public_der']) is not str
            or len(entry['public_der']) > 4096
        ):
            raise _deny()
        raw = base64.b64decode(entry['public_der'], validate=True)
        if base64.b64encode(raw).decode('ascii') != entry['public_der']:
            raise _deny()
        key = serialization.load_der_public_key(raw)
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 3072 or _public_pin(key) != entry['public_sha256']:
            raise _deny()
        keys.append(key)
    if _public_pin(keys[0]) == _public_pin(keys[1]):
        raise _deny()
    return tuple(keys)


def _plan(selection, issuer, now):
    deployment = selection.native.deployment
    if (
        not issuer.issued_at <= now < issuer.expires_at
        or deployment.scope.instance_id != issuer.issuer_instance_id
        or deployment.scope.deployment_ref != issuer.deployment_ref
        or deployment.transit.cluster_id != issuer.cluster_id
        or deployment.transit.key_sha256 != issuer.key_sha256
        or deployment.source_owner_id != issuer.source_owner_id
        or deployment.checker_id != issuer.checker_id
        or deployment.transit.key_version != issuer.key_version
    ):
        raise _deny()
    return managed_evidence_plan(selection, project=issuer.project, connection_id=issuer.connection_id, now=now)


def prepare_installed_role_identities(selection, issuer, project_directory, *, now, allow_create=True):
    """Only the independently qualified installer uses this volume writer."""
    plan = _plan(selection, issuer, now)
    identities = prepare_role_custody(project_directory, plan, allow_create=allow_create)
    _public_pair(identities)
    return {'plan_ref': plan.fingerprint, 'identities': identities}


def installation_payload(selection, issuer, public_bundle, *, now):
    """Exact public statement for the independent host signer, no signing here."""
    try:
        plan = _plan(selection, issuer, now)
        if (
            type(public_bundle) is not dict
            or set(public_bundle) != {'plan_ref', 'identities'}
            or public_bundle['plan_ref'] != plan.fingerprint
        ):
            raise _deny()
        keys = _public_pair(public_bundle['identities'])
        expires = min(issuer.expires_at, selection.native.deployment.expires_at, now + timedelta(days=30))
        if not now + timedelta(minutes=5) < expires:
            raise _deny()
        return dict(
            schema='kaori.local.managed_ssh_evidence_install.v1',
            state='active',
            purpose='publish-typed-public-ssh-evidence',
            project=issuer.project,
            connection_id=issuer.connection_id,
            plan_fingerprint=plan.fingerprint,
            source_sha=issuer.source_sha,
            job_image=issuer.job_image,
            sign_identity_sha256=_public_pin(keys[0]),
            inspect_identity_sha256=_public_pin(keys[1]),
            key_sha256=issuer.key_sha256,
            issued_at=now.isoformat(),
            expires_at=expires.isoformat(),
        )
    except Exception:
        raise _deny() from None


def reconcile_installed_role_metadata(
    selection,
    issuer,
    public_bundle,
    *,
    raw,
    pin,
    transport,
    bootstrap_root,
    authority_current,
    clock,
    require_existing=False,
):
    """Inside existing authorized native installer only, no runtime root fallback."""
    try:
        plan = _plan(selection, issuer, clock())
        if (
            type(public_bundle) is not dict
            or set(public_bundle) != {'plan_ref', 'identities'}
            or public_bundle['plan_ref'] != plan.fingerprint
        ):
            raise _deny()
        keys = _public_pair(public_bundle['identities'])
        return install_managed_evidence(
            selection,
            project=issuer.project,
            connection_id=issuer.connection_id,
            identities=keys,
            raw=raw,
            pin=pin,
            source=issuer.source_sha,
            image=issuer.job_image,
            transport=transport,
            bootstrap_root=bootstrap_root,
            authority_current=authority_current,
            clock=clock,
            require_existing=require_existing,
        )
    except Exception:
        raise _deny() from None
