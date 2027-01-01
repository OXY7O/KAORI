"""Protected stock installer builds one exact public metadata enrollment cohort.

The catalog is already independently approved and signed by the existing
deployment owner. Preparation creates only local role workloads; a separate
cohort approval and protected native admin lifecycle are required for actual
role enrollment. Registration and controller activation remain independent.
"""

from __future__ import annotations

import fcntl
import json
import os
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import combined_native_setup_host_job as host_job
from scripts.devcontainer import combined_native_setup_owner_transport as transport
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_provider_metadata_cohort_public import (
    qualify_cohort_presentation,
    qualify_enrollment_receipt,
)
from scripts.devcontainer.portable_worker_custody_setup import _job

SCHEMA = 'kaori.automation.native_source_owner_metadata_preparation.v1'
PREFIX = 'native-provider-metadata-cohort-'
ROOT = Path(__file__).resolve().parents[2]


def _deny():
    return ValueError('Protected native metadata preparation incomplete; preserve attempt')


@dataclass(frozen=True, slots=True, repr=False)
class PreparedMetadata:
    selection: dict
    packet: dict
    presentation: dict
    registration_payload: dict


def _derive_public(host, value, *, now):
    scope = value['request']['scope']
    args = _job(scope['project'], str(ROOT), network='none')
    args.extend(
        [
            '--interactive',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            host.permit.job_image,
            '-B',
            '-m',
            'scripts.devcontainer.native_provider_metadata_cohort',
        ]
    )
    raw = host.invoke(args, canonical(value), 60)
    if not 0 < len(raw) <= 65536 or not raw.endswith(b'\n'):
        raise _deny()
    result = json.loads(raw)
    if canonical(result) + b'\n' != raw:
        raise _deny()
    return qualify_cohort_presentation(value, result, now=now)


def prepare_managed_provider_metadata(host, selection, *, read_approval, clock):
    """Prepare once. Recheck completed public workload read-only; no re-creation."""
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host.runtime()
        value = registration.qualify_catalog_selection(host, selection, fd, clock(), schema=SCHEMA, extra_fields=set())
        exact = canonical(selection)
        approval = sha256(exact).hexdigest()
        if read_approval() != approval:
            raise _deny()
        registered = {p for p in registration.PURPOSES if value.catalog['sources'][p]['state'] == 'registered'}
        if not registered:
            raise _deny()
        prefix = PREFIX + selection['catalog_fingerprint']
        claim = canonical(dict(schema=SCHEMA, selection=selection, approval=approval))
        pending = journal._optional(fd, prefix + '.pending')
        recorded = journal._optional(fd, prefix + '.json')
        verified = journal._optional(fd, prefix + '.verified')
        new = pending is None
        if new:
            if recorded is not None or verified is not None:
                raise _deny()
            journal._create(fd, prefix + '.pending', claim)
        elif pending != claim or recorded is None or verified != sha256(recorded).hexdigest().encode('ascii'):
            raise _deny()

        def current():
            if (
                canonical(selection) != exact
                or read_approval() != approval
                or issuer._pin(fd) != host.pin
                or selection['permit_evidence_ref'] != host.permit.evidence_ref
                or not _time(selection['issued_at'])
                <= clock()
                < _time(selection['expires_at'])
                <= host.permit.expires_at
                or any(issuer._read(fd, name, 4096) != raw for name, raw in value.files)
                or issuer._read(fd, prefix + '.pending', journal.LIMIT) != claim
            ):
                raise _deny()

        def read(result):
            current()
            return result

        ports = host_job.ProtectedNativeSetupHostPorts(
            read_scope=lambda: read(value.request['scope']),
            read_owner_authorities=lambda: read((host.pin, ())),
            read_native_pin=lambda _: (_ for _ in ()).throw(_deny()),
            read_policy_generation=lambda: None,
            read_catalog_fingerprint=lambda: read(selection['catalog_fingerprint']),
            read_catalog_approval=lambda: read(selection['catalog_fingerprint']),
            read_intent_approval=lambda: None,
            read_package_fingerprint=lambda: None,
            read_renewal_approval=lambda: read(value.renewal_approval),
            read_role_mounts=lambda: (_ for _ in ()).throw(_deny()),
        )
        workloads = {}
        for purpose in sorted(registered):
            current()
            workloads[purpose] = transport.invoke_native_setup_operator(
                value.request,
                ports=ports,
                clock=clock,
                metadata_purpose=purpose,
                metadata_read_only=not new or selection['predecessor_fingerprint'] is not None,
            )
        packet = dict(request=value.request, owner_public_key=host.pin.hex(), workloads=workloads)
        current()
        public = qualify_cohort_presentation(packet, _derive_public(host, packet, now=clock()), now=clock())
        readers = {
            p: (
                {'state': 'registered', 'workload_public_sha256': workloads[p]['workload_public_sha256']}
                if p in workloads
                else {'state': 'unavailable'}
            )
            for p in registration.PURPOSES
        }
        payload = dict(selection, schema=registration.SCHEMA, readers=readers)
        registration._qualify(host, payload, fd, clock())
        result = PreparedMetadata(selection, packet, public, payload)
        body = canonical(
            dict(schema=SCHEMA, selection=selection, packet=packet, presentation=public, registration_payload=payload)
        )
        current()
        if new:
            journal._create(fd, prefix + '.json', body)
            current()
            journal._create(fd, prefix + '.verified', sha256(body).hexdigest().encode('ascii'))
        elif recorded != body:
            raise _deny()
        host.runtime()
        current()
        return result
    except Exception:
        raise _deny() from None
    finally:
        os.close(fd)


def register_enrolled_provider_metadata(
    host, prepared, receipt, *, read_preparation_approval, read_registration_approval, clock
):
    """The native admin receipt is only a handoff; actual metadata readback is mandatory."""
    if type(prepared) is not PreparedMetadata:
        raise _deny()
    current = prepare_managed_provider_metadata(
        host, prepared.selection, read_approval=read_preparation_approval, clock=clock
    )
    if current != prepared:
        raise _deny()
    qualify_enrollment_receipt(current.presentation, receipt)
    _read_admin_claim(host, current, now=clock())
    return registration.install_native_owner_registration(
        host, current.registration_payload, read_approval=read_registration_approval, clock=clock
    )


def claim_metadata_admin_enrollment(host, prepared, *, read_preparation_approval, read_admin_approval, clock):
    """One public signed approval, only after separate exact native admin consent."""
    from scripts.devcontainer.native_provider_metadata_cohort_public import (
        admin_approval_payload,
        qualify_admin_approval,
    )

    if type(prepared) is not PreparedMetadata:
        raise _deny()
    # Requalify public workload read-only before admitting native role enrollment.
    current = prepare_managed_provider_metadata(
        host, prepared.selection, read_approval=read_preparation_approval, clock=clock
    )
    if current != prepared:
        raise _deny()
    payload = admin_approval_payload(prepared.packet, prepared.presentation, now=clock())
    exact = canonical(payload)
    approval = sha256(exact).hexdigest()
    if read_admin_approval() != approval:
        raise _deny()
    fd = issuer._directory_fd(host.directory)
    prefix = PREFIX + prepared.selection['catalog_fingerprint'] + '.admin'
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host.runtime()
        if (
            issuer._pin(fd) != host.pin
            or read_admin_approval() != approval
            or read_preparation_approval() != sha256(canonical(prepared.selection)).hexdigest()
        ):
            raise _deny()
        if any(journal._optional(fd, prefix + suffix) is not None for suffix in ('.pending', '.approval', '.verified')):
            raise _deny()
        journal._create(
            fd,
            prefix + '.pending',
            canonical(dict(schema=SCHEMA, approval=approval, cohort_fingerprint=payload['cohort_fingerprint'])),
        )
        if read_admin_approval() != approval:
            raise _deny()
        signature = issuer.sign_with_existing_host_key(host.directory, exact, host.pin)
        wire = canonical(dict(payload=payload, signature=signature.hex()))
        if (
            qualify_admin_approval(prepared.packet, prepared.presentation, wire, host.pin, now=clock())
            != payload['cohort_fingerprint']
            or read_admin_approval() != approval
        ):
            raise _deny()
        journal._create(fd, prefix + '.approval', wire)
        journal._create(fd, prefix + '.verified', sha256(wire).hexdigest().encode('ascii'))
        host.runtime()
        if read_admin_approval() != approval:
            raise _deny()
        return wire
    except Exception:
        raise _deny() from None
    finally:
        os.close(fd)


def _read_admin_claim(host, prepared, *, now):
    from scripts.devcontainer.native_provider_metadata_cohort_public import (
        admin_approval_payload,
        qualify_admin_approval,
    )

    fd = issuer._directory_fd(host.directory)
    try:
        prefix = PREFIX + prepared.selection['catalog_fingerprint'] + '.admin'
        wire = issuer._read(fd, prefix + '.approval', 4096)
        payload = admin_approval_payload(prepared.packet, prepared.presentation, now=now)
        claim = canonical(
            dict(
                schema=SCHEMA,
                approval=sha256(canonical(payload)).hexdigest(),
                cohort_fingerprint=payload['cohort_fingerprint'],
            )
        )
        if issuer._read(fd, prefix + '.pending', 4096) != claim or issuer._read(fd, prefix + '.verified', 64) != sha256(
            wire
        ).hexdigest().encode('ascii'):
            raise _deny()
        qualify_admin_approval(prepared.packet, prepared.presentation, wire, host.pin, now=now)
        return wire
    finally:
        os.close(fd)


def register_renewed_provider_metadata(host, prepared, *, read_preparation_approval, read_registration_approval, clock):
    """Exact same-workload successor: no native admin login or role creation."""
    if type(prepared) is not PreparedMetadata or prepared.selection['predecessor_fingerprint'] is None:
        raise _deny()
    current = prepare_managed_provider_metadata(
        host, prepared.selection, read_approval=read_preparation_approval, clock=clock
    )
    prior = registration.read_registered_native_owner(host, now=clock())
    if (
        current != prepared
        or prior is None
        or prior.payload['catalog_fingerprint'] != prepared.selection['predecessor_fingerprint']
        or prior.payload['readers'] != prepared.registration_payload['readers']
        or prior.payload['scope'] != prepared.selection['scope']
    ):
        raise _deny()
    return registration.install_native_owner_registration(
        host, current.registration_payload, read_approval=read_registration_approval, clock=clock
    )


SIGNER_PREFIX = 'native-provider-signer-cohort-'


@dataclass(frozen=True, slots=True, repr=False)
class PreparedSigners:
    packet: dict
    presentation: dict


def signer_preparation_fingerprint(prepared):
    """Exact separate local workload preparation, no native role authorization."""
    if type(prepared) is not PreparedMetadata:
        raise _deny()
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_signer_preparation.v1',
                selection=prepared.selection,
                metadata_cohort_fingerprint=prepared.presentation['cohort_fingerprint'],
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def prepare_managed_source_signers(
    host, prepared, *, read_preparation_approval, read_signer_preparation_approval, clock
):
    """Create stock protected signer identities under the exact existing catalog.

    Each separate private leaf is placed by the fixed portable operator under
    the same host/project lifecycle lock; metadata workload is never reused.
    """
    from scripts.devcontainer.native_provider_source_signer_public import derive_signer_public

    if type(prepared) is not PreparedMetadata or prepared.selection['predecessor_fingerprint'] is not None:
        raise _deny()
    current_metadata = prepare_managed_provider_metadata(
        host, prepared.selection, read_approval=read_preparation_approval, clock=clock
    )
    if current_metadata != prepared:
        raise _deny()
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host.runtime()
        value = registration.qualify_catalog_selection(
            host, prepared.selection, fd, clock(), schema=SCHEMA, extra_fields=set()
        )
        if value.request != prepared.packet['request']:
            raise _deny()
        approval = signer_preparation_fingerprint(prepared)
        prefix = SIGNER_PREFIX + prepared.selection['catalog_fingerprint']
        claim = canonical(
            dict(
                schema='kaori.automation.native_source_signer_preparation.v1',
                approval=approval,
                metadata_cohort_fingerprint=prepared.presentation['cohort_fingerprint'],
            )
        )

        def current():
            if (
                read_signer_preparation_approval() != approval
                or read_preparation_approval() != sha256(canonical(prepared.selection)).hexdigest()
                or issuer._pin(fd) != host.pin
                or value.request != prepared.packet['request']
                or not _time(prepared.selection['issued_at'])
                <= clock()
                < _time(prepared.selection['expires_at'])
                <= host.permit.expires_at
                or any(issuer._read(fd, name, 4096) != raw for name, raw in value.files)
            ):
                raise _deny()
            host.runtime()

        current()
        pending = journal._optional(fd, prefix + '.pending')
        recorded = journal._optional(fd, prefix + '.json')
        verified = journal._optional(fd, prefix + '.verified')
        new = pending is None
        if new:
            if recorded is not None or verified is not None:
                raise _deny()
            journal._create(fd, prefix + '.pending', claim)
        elif pending != claim or recorded is None or verified != sha256(recorded).hexdigest().encode('ascii'):
            raise _deny()

        def read(result):
            current()
            if issuer._read(fd, prefix + '.pending', journal.LIMIT) != claim:
                raise _deny()
            return result

        ports = host_job.ProtectedNativeSetupHostPorts(
            read_scope=lambda: read(value.request['scope']),
            read_owner_authorities=lambda: read((host.pin, ())),
            read_native_pin=lambda _: (_ for _ in ()).throw(_deny()),
            read_policy_generation=lambda: None,
            read_catalog_fingerprint=lambda: read(prepared.selection['catalog_fingerprint']),
            read_catalog_approval=lambda: read(prepared.selection['catalog_fingerprint']),
            read_intent_approval=lambda: None,
            read_package_fingerprint=lambda: None,
            read_renewal_approval=lambda: read(value.renewal_approval),
            read_role_mounts=lambda: (_ for _ in ()).throw(_deny()),
        )
        signers = {}
        for purpose in sorted(prepared.packet['workloads']):
            current()
            signers[purpose] = transport.invoke_native_setup_operator(
                value.request,
                ports=ports,
                clock=clock,
                metadata_purpose=purpose,
                metadata_read_only=not new,
                workload_kind='signer',
            )
        packet = dict(metadata=prepared.packet, metadata_presentation=prepared.presentation, signers=signers)
        public = derive_signer_public(packet, now=clock())
        body = canonical(dict(packet=packet, presentation=public))
        current()
        if new:
            journal._create(fd, prefix + '.json', body)
            current()
            journal._create(fd, prefix + '.verified', sha256(body).hexdigest().encode('ascii'))
        elif recorded != body:
            raise _deny()
        current()
        return PreparedSigners(packet, public)
    except Exception:
        raise _deny() from None
    finally:
        os.close(fd)


def claim_signer_admin_enrollment(
    host, prepared, signers, *, read_preparation_approval, read_signer_preparation_approval, read_admin_approval, clock
):
    """One exact independently signed native workload-role enrollment approval."""
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.native_provider_source_signer_public import derive_signer_public, signer_admin_payload

    if type(signers) is not PreparedSigners:
        raise _deny()
    current = prepare_managed_source_signers(
        host,
        prepared,
        read_preparation_approval=read_preparation_approval,
        read_signer_preparation_approval=read_signer_preparation_approval,
        clock=clock,
    )
    if current != signers:
        raise _deny()
    public = derive_signer_public(signers.packet, now=clock())
    payload = signer_admin_payload(signers.packet, public, now=clock())
    exact = canonical(payload)
    approval = sha256(exact).hexdigest()
    fd = issuer._directory_fd(host.directory)
    prefix = SIGNER_PREFIX + prepared.selection['catalog_fingerprint'] + '.admin'
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def qualify():
            host.runtime()
            if (
                issuer._pin(fd) != host.pin
                or read_admin_approval() != approval
                or read_signer_preparation_approval() != signer_preparation_fingerprint(prepared)
                or read_preparation_approval() != sha256(canonical(prepared.selection)).hexdigest()
                or not _time(prepared.selection['issued_at']) <= clock() < _time(prepared.selection['expires_at'])
                or canonical(signer_admin_payload(signers.packet, public, now=clock())) != exact
            ):
                raise _deny()
            value = registration.qualify_catalog_selection(
                host, prepared.selection, fd, clock(), schema=SCHEMA, extra_fields=set()
            )
            if value.request != prepared.packet['request']:
                raise _deny()
            body = canonical(dict(packet=signers.packet, presentation=signers.presentation))
            base = prefix.removesuffix('.admin')
            if (
                issuer._read(fd, base + '.json', journal.LIMIT) != body
                or issuer._read(fd, base + '.verified', 64) != sha256(body).hexdigest().encode('ascii')
                or issuer._pin(fd) != host.pin
                or read_admin_approval() != approval
                or read_signer_preparation_approval() != signer_preparation_fingerprint(prepared)
                or read_preparation_approval() != sha256(canonical(prepared.selection)).hexdigest()
                or any(issuer._read(fd, name, 4096) != raw for name, raw in value.files)
                or not _time(prepared.selection['issued_at']) <= clock() < _time(prepared.selection['expires_at'])
            ):
                raise _deny()

        qualify()
        if any(journal._optional(fd, prefix + suffix) is not None for suffix in ('.pending', '.approval', '.verified')):
            raise _deny()
        claim = canonical(dict(approval=approval, cohort_fingerprint=public['cohort_fingerprint']))
        journal._create(fd, prefix + '.pending', claim)
        qualify()
        if (
            issuer._read(fd, prefix + '.pending', journal.LIMIT) != claim
            or read_admin_approval() != approval
            or issuer._pin(fd) != host.pin
            or not _time(prepared.selection['issued_at']) <= clock() < _time(prepared.selection['expires_at'])
        ):
            raise _deny()
        signature = issuer.sign_with_existing_host_key(host.directory, exact, host.pin)
        wire = canonical(dict(payload=payload, signature=signature.hex()))
        qualify()
        if _verify_envelope(wire, host.pin) != payload:
            raise _deny()
        journal._create(fd, prefix + '.approval', wire)
        qualify()
        journal._create(fd, prefix + '.verified', sha256(wire).hexdigest().encode('ascii'))
        qualify()
        return wire
    except Exception:
        raise _deny() from None
    finally:
        os.close(fd)


def bind_prepared_native_role_admin(host, prepared, signers, *, clock):
    """Bind both already claimed role approvals to a live protected read port.

    This port returns public data only. A separate native credential consumer
    must own administrator acquisition and retirement; no host root token
    crosses this read port.
    """
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.native_provider_metadata_cohort_public import (
        admin_approval_payload,
        qualify_admin_approval,
    )
    from scripts.devcontainer.native_provider_source_signer_public import derive_signer_public, signer_admin_payload

    try:
        if type(prepared) is not PreparedMetadata or type(signers) is not PreparedSigners:
            raise _deny()
        host.runtime()
        fd = issuer._directory_fd(host.directory)
        try:
            value = registration.qualify_catalog_selection(
                host, prepared.selection, fd, clock(), schema=SCHEMA, extra_fields=set()
            )
            if (
                value.request != prepared.packet['request']
                or signers.packet['metadata'] != prepared.packet
                or signers.packet['metadata_presentation'] != prepared.presentation
                or derive_signer_public(signers.packet, now=clock()) != signers.presentation
            ):
                raise _deny()
            catalog = prepared.selection['catalog_fingerprint']
            meta_prefix = PREFIX + catalog
            signer_prefix = SIGNER_PREFIX + catalog
            suffixes = ('.pending', '.json', '.verified', '.admin.pending', '.admin.approval', '.admin.verified')
            names = tuple(prefix + suffix for prefix in (meta_prefix, signer_prefix) for suffix in suffixes)
            records = {name: issuer._read(fd, name, journal.LIMIT) for name in names}
        finally:
            os.close(fd)
        meta_body = canonical(
            dict(
                schema=SCHEMA,
                selection=prepared.selection,
                packet=prepared.packet,
                presentation=prepared.presentation,
                registration_payload=prepared.registration_payload,
            )
        )
        signer_body = canonical(dict(packet=signers.packet, presentation=signers.presentation))
        meta_approval = admin_approval_payload(prepared.packet, prepared.presentation, now=clock())
        signer_approval = signer_admin_payload(signers.packet, signers.presentation, now=clock())
        meta_wire = records[meta_prefix + '.admin.approval']
        signer_wire = records[signer_prefix + '.admin.approval']
        expected = {
            meta_prefix + '.pending': canonical(
                dict(
                    schema=SCHEMA,
                    selection=prepared.selection,
                    approval=sha256(canonical(prepared.selection)).hexdigest(),
                )
            ),
            meta_prefix + '.json': meta_body,
            meta_prefix + '.verified': sha256(meta_body).hexdigest().encode('ascii'),
            meta_prefix + '.admin.pending': canonical(
                dict(
                    schema=SCHEMA,
                    approval=sha256(canonical(meta_approval)).hexdigest(),
                    cohort_fingerprint=meta_approval['cohort_fingerprint'],
                )
            ),
            meta_prefix + '.admin.approval': meta_wire,
            meta_prefix + '.admin.verified': sha256(meta_wire).hexdigest().encode('ascii'),
            signer_prefix + '.pending': canonical(
                dict(
                    schema='kaori.automation.native_source_signer_preparation.v1',
                    approval=signer_preparation_fingerprint(prepared),
                    metadata_cohort_fingerprint=signers.presentation['metadata_cohort_fingerprint'],
                )
            ),
            signer_prefix + '.json': signer_body,
            signer_prefix + '.verified': sha256(signer_body).hexdigest().encode('ascii'),
            signer_prefix + '.admin.pending': canonical(
                dict(
                    approval=sha256(canonical(signer_approval)).hexdigest(),
                    cohort_fingerprint=signer_approval['cohort_fingerprint'],
                )
            ),
            signer_prefix + '.admin.approval': signer_wire,
            signer_prefix + '.admin.verified': sha256(signer_wire).hexdigest().encode('ascii'),
        }
        if (
            records != expected
            or qualify_admin_approval(prepared.packet, prepared.presentation, meta_wire, host.pin, now=clock())
            != meta_approval['cohort_fingerprint']
            or _verify_envelope(signer_wire, host.pin) != signer_approval
        ):
            raise _deny()
        packet = dict(signer=signers.packet, metadata_approval=meta_wire.hex(), signer_approval=signer_wire.hex())
        frozen = canonical(packet)
        frozen_selection = canonical(prepared.selection)
        pin = host.pin

        def current():
            host.runtime()
            if (
                canonical(packet) != frozen
                or canonical(prepared.selection) != frozen_selection
                or pin != host.pin
                or prepared.selection['permit_evidence_ref'] != host.permit.evidence_ref
                or not _time(prepared.selection['issued_at'])
                <= clock()
                < _time(prepared.selection['expires_at'])
                <= host.permit.expires_at
            ):
                raise _deny()
            fd = issuer._directory_fd(host.directory)
            try:
                if (
                    issuer._pin(fd) != pin
                    or any(issuer._read(fd, name, journal.LIMIT) != raw for name, raw in records.items())
                    or any(issuer._read(fd, name, 4096) != raw for name, raw in value.files)
                ):
                    raise _deny()
            finally:
                os.close(fd)
            if (
                canonical(packet) != frozen
                or pin != host.pin
                or canonical(prepared.selection) != frozen_selection
                or prepared.selection['permit_evidence_ref'] != host.permit.evidence_ref
                or not _time(prepared.selection['issued_at'])
                <= clock()
                < _time(prepared.selection['expires_at'])
                <= host.permit.expires_at
            ):
                raise _deny()
            return json.loads(frozen)

        current()
        return current
    except Exception:
        raise _deny() from None
