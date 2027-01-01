"""Protected installer handoff from an independently observed source to its native signer.

The source producer submits only its exact canonical source-identity statement.
Signer workload selection comes from the installer journal, not the producer
or the UI. This operation never creates a key, role, registration or grant.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from hashlib import sha256

from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer import managed_native_provider_metadata_preparation as preparation
from scripts.devcontainer import native_provider_source_signer_job as signer_job
from scripts.devcontainer import native_provider_source_signer_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical


def _deny():
    return ValueError('Protected registered native source signer unavailable; preserve selection')


def sign_registered_source_receipt(host, selected, purpose, statement, *, readers, clock):
    """Resolve one already-enrolled signer from sealed host journal and live native readback.

    This is a protected installer port, not a generic signing endpoint. The
    source producer independently qualifies its actual bindings before calling
    it. Registration, signer enrollment and source receipt publication remain
    distinct, and neither application nor child chooses the signer identity.
    """
    try:
        if (
            type(selected) is not registration.RegisteredNativeOwner
            or selected.wire is None
            or selected.request['predecessor_fingerprint'] is not None
            or type(readers) is not registration.NativeProviderMetadataReaders
            or readers.host is not host
            or readers.selected != selected
            or type(purpose) is not str
            or purpose not in registration.PURPOSES
            or type(statement) is not bytes
            or not 0 < len(statement) <= 4096
        ):
            raise _deny()
        host.runtime()
        readers.current()
        if registration.read_registered_native_owner(host, now=clock()) != selected:
            raise _deny()
        scope = selected.request['scope']
        catalog = selected.request['catalog_fingerprint']
        prefix = preparation.SIGNER_PREFIX + catalog
        suffixes = ('.pending', '.json', '.verified', '.admin.pending', '.admin.approval', '.admin.verified')
        fd = issuer._directory_fd(host.directory)
        try:
            if issuer._pin(fd) != host.pin:
                raise _deny()
            snapshot = {s: issuer._read(fd, prefix + s, journal.LIMIT) for s in suffixes}
        finally:
            os.close(fd)
        recorded = json.loads(snapshot['.json'])
        if (
            type(recorded) is not dict
            or set(recorded) != {'packet', 'presentation'}
            or canonical(recorded) != snapshot['.json']
            or snapshot['.verified'] != sha256(snapshot['.json']).hexdigest().encode('ascii')
        ):
            raise _deny()
        packet = recorded['packet']
        presentation = public.derive_signer_public(packet, now=clock())
        if (
            presentation != recorded['presentation']
            or packet['metadata']['request'] != selected.request
            or presentation['owner_public_key'] != host.pin.hex()
            or presentation['scope'] != scope
            or presentation['catalog_fingerprint'] != catalog
            or set(presentation['roles'])
            != {p for p, row in selected.catalog['sources'].items() if row['state'] == 'registered'}
        ):
            raise _deny()
        for p, role in presentation['roles'].items():
            source = selected.catalog['sources'][p]
            if any(
                role[k] != source[k] for k in ('public_key', 'authority_ref', 'source_fingerprint')
            ) or selected.payload['readers'][p] != {
                'state': 'registered',
                'workload_public_sha256': role['metadata_workload_sha256'],
            }:
                raise _deny()
        selection = dict(selected.payload, schema=preparation.SCHEMA)
        del selection['readers']
        prepared = preparation.PreparedMetadata(
            selection, packet['metadata'], packet['metadata_presentation'], selected.payload
        )
        claim = canonical(
            dict(
                schema='kaori.automation.native_source_signer_preparation.v1',
                approval=preparation.signer_preparation_fingerprint(prepared),
                metadata_cohort_fingerprint=presentation['metadata_cohort_fingerprint'],
            )
        )
        approved = public.signer_admin_payload(packet, presentation, now=clock())
        admin_claim = canonical(
            dict(
                approval=sha256(canonical(approved)).hexdigest(), cohort_fingerprint=presentation['cohort_fingerprint']
            )
        )
        admin_wire = snapshot['.admin.approval']
        if (
            snapshot['.pending'] != claim
            or snapshot['.admin.pending'] != admin_claim
            or snapshot['.admin.verified'] != sha256(admin_wire).hexdigest().encode('ascii')
            or _verify_envelope(admin_wire, host.pin) != approved
            or purpose not in presentation['roles']
        ):
            raise _deny()
        role = presentation['roles'][purpose]
        payload = json.loads(statement)
        issued, expires = _time(payload['issued_at']), _time(payload['expires_at'])
        context = public.SourceSignerContext(
            scope,
            purpose,
            role['signer_workload_sha256'],
            role['public_key'],
            role['authority_ref'],
            role['source_fingerprint'],
            catalog,
            issued,
            expires,
        )
        expected = canonical(public.source_receipt_statement(context))
        if statement != expected:
            raise _deny()

        def current():
            host.runtime()
            readers.current()
            fd = issuer._directory_fd(host.directory)
            try:
                if issuer._pin(fd) != host.pin or any(
                    issuer._read(fd, prefix + s, journal.LIMIT) != raw for s, raw in snapshot.items()
                ):
                    raise _deny()
            finally:
                os.close(fd)
            if readers.read_pin('provider:' + purpose) != {k: role[k] for k in ('public_key', 'authority_ref')}:
                raise _deny()
            readers.current()
            if (
                not _time(selected.request['issued_at'])
                <= issued
                <= clock()
                < expires
                <= min(issued + timedelta(minutes=10), _time(selected.request['expires_at']))
                or canonical(public.source_receipt_statement(context)) != statement
            ):
                raise _deny()
            fd = issuer._directory_fd(host.directory)
            try:
                if issuer._pin(fd) != host.pin or any(
                    issuer._read(fd, prefix + s, journal.LIMIT) != raw for s, raw in snapshot.items()
                ):
                    raise _deny()
            finally:
                os.close(fd)
            if not issued <= clock() < expires:
                raise _deny()
            return context

        current()
        signature = signer_job.invoke_source_receipt_signer(
            host, context=context, statement=expected, read_current=current, clock=clock
        )
        current()
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        return signature
    except Exception:
        raise _deny() from None
