"""One private native admin cohort for the exact provider metadata and signer roles.

The installed native bootstrap owns the temporary administrator and retirement.
Only two separately signed, already approved role plans may be provisioned.
Readback and registration remain separate; no provider key or execution grant
is created by this operation.
"""

from __future__ import annotations

import os

from scripts.devcontainer import native_provider_metadata_cohort as metadata
from scripts.devcontainer import native_provider_source_signer as signer
from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_provider_metadata_cohort_public import (
    qualify_admin_approval,
    qualify_enrollment_receipt,
)


def _deny():
    return ValueError('Protected native provider role administration refused; preserve attempt')


def provision_approved_provider_roles(packet, *, transport, root, read_current, read_owner_pin, clock):
    """Preflight both cohorts before any create-only native write.

    The caller is an independently authenticated protected native admin
    consumer. It supplies its current exact journal read port and existing
    temporary authority privately; no root acquisition or arbitrary operation
    is offered here. An incomplete cohort is never automatically replayed.
    """
    try:
        if type(packet) is not dict or set(packet) != {'signer', 'metadata_approval', 'signer_approval'}:
            raise _deny()
        frozen = canonical(packet)
        signer_packet = packet['signer']
        metadata_packet = signer_packet['metadata']
        now = clock()
        signer_plan = signer.derive_signer_cohort(signer_packet, now=now)
        meta = metadata.derive_metadata_cohort(metadata_packet, now=now)
        scope = signer_plan.public['scope']
        owner = read_owner_pin()
        metadata_wire = bytes.fromhex(packet['metadata_approval'])
        signer_wire = bytes.fromhex(packet['signer_approval'])
        if (
            meta.public != signer_packet['metadata_presentation']
            or meta.request['scope'] != scope
            or signer_plan.public['metadata_cohort_fingerprint'] != meta.fingerprint
            or type(owner) is not bytes
            or owner.hex() != signer_plan.public['owner_public_key']
            or qualify_admin_approval(metadata_packet, meta.public, metadata_wire, owner, now=now) != meta.fingerprint
            or signer._verify_envelope(signer_wire, owner)
            != signer.signer_admin_approval(signer_packet, signer_plan, now=now)
        ):
            raise _deny()

        def current():
            if (
                canonical(packet) != frozen
                or canonical(read_current()) != frozen
                or read_owner_pin() != owner
                or os.getenv('APP_ENV') != 'development'
                or os.getenv('KAORI_LOCAL_RECOVERY_TARGET') != scope['project']
                or os.getenv('KAORI_SERVER_NATIVE_TARGET')
                or transport.endpoint != signer.bootstrap.ENDPOINT
                or transport.namespace
                or canonical(packet) != frozen
                or not _time(meta.request['issued_at']) <= clock() < _time(meta.request['expires_at'])
            ):
                raise _deny()
            return packet

        current()
        signer._require_current_cluster(transport, cluster_id=scope['cluster'])
        signer.require_native_audit(transport, root)
        authority = signer.bootstrap._data(transport, root, '/v1/auth/token/lookup-self')
        if (
            type(authority) is not dict
            or authority.get('policies') != ['root']
            or authority.get('identity_policies') not in (None, [])
        ):
            raise _deny()
        # Ensure either entire role cohort is absent or nothing is created.
        entries = [(p.policy, p.enrollment.mount) for p in meta.plans]
        entries += [(row['policy'], row['jwt_mount']) for row in signer_plan.public['roles'].values()]
        if len({p for p, _ in entries}) != len(entries) or len({m for _, m in entries}) != len(entries):
            raise _deny()
        auth = signer.bootstrap._read_metadata(transport, root, '/v1/sys/auth')
        if type(auth) is not dict:
            raise _deny()
        for policy, mount in entries:
            if (
                mount + '/' in auth
                or signer.bootstrap._data(transport, root, '/v1/sys/policies/acl/' + policy) is not None
            ):
                raise _deny()
        current()
        # The signer provisioner independently qualifies every preexisting
        # native key, role, policy and signed approval before its first write.
        signed = signer.provision_approved_signer_cohort(
            signer_packet,
            transport=transport,
            root=root,
            read_current_packet=lambda: current()['signer'],
            read_owner_pin=lambda: (current(), owner)[1],
            read_approval_wire=lambda: bytes.fromhex(current()['signer_approval']),
            clock=clock,
        )
        current()
        read_only = metadata.provision_approved_metadata_cohort(
            metadata_packet,
            transport=transport,
            root=root,
            read_owner_pin=lambda: (current(), owner)[1],
            read_approval_wire=lambda: bytes.fromhex(current()['metadata_approval']),
            clock=clock,
        )
        current()
        if signed != dict(
            cohort_fingerprint=signer_plan.fingerprint, roles=signer_plan.public['roles'], **signer.FLAGS
        ):
            raise _deny()
        qualify_enrollment_receipt(meta.public, read_only)
        return dict(metadata=read_only, signer=signed)
    except Exception:
        raise _deny() from None
