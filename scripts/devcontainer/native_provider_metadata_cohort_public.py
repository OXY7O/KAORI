"""Stock host public metadata cohort contract; no native credential or write port."""

from hashlib import sha256

from scripts.devcontainer.combined_native_setup_launch import validate_native_setup_request
from scripts.devcontainer.combined_native_setup_owner_transport import (
    metadata_workload_expected,
    qualify_metadata_workload_result,
)
from scripts.devcontainer.combined_native_source_host_signer import _validate_catalog
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.managed_native_owner_registration import PURPOSES
from scripts.devcontainer.portable_native_setup_display import _hex

SCHEMA = 'kaori.automation.native_provider_metadata_cohort.v1'
RECEIPT = 'kaori.automation.native_provider_metadata_enrollment_receipt.v1'
FLAGS = {'execution_authorized': False, 'mutation_authorized': False, 'full_preflight_verified': False}


def _deny():
    return ValueError('Exact protected metadata cohort refused; preserve target')


def qualify_packet(packet, *, now):
    if (
        type(packet) is not dict
        or set(packet) != {'request', 'owner_public_key', 'workloads'}
        or not _hex(packet['owner_public_key'])
    ):
        raise _deny()
    request = packet['request']
    validate_native_setup_request(request)
    if request['phase'] != 'prepare-package':
        raise _deny()
    owner = bytes.fromhex(packet['owner_public_key'])
    raw = bytes.fromhex(request['catalog_wire'])
    catalog = _verify_envelope(raw, owner)
    _validate_catalog(catalog, request['scope'], owner, now)
    registered = {p for p in PURPOSES if catalog['sources'][p]['state'] == 'registered'}
    if not registered or type(packet['workloads']) is not dict or set(packet['workloads']) != registered:
        raise _deny()
    fields = {}
    workload_digests = set()
    for purpose in sorted(registered):
        expected = metadata_workload_expected(request, purpose, owner, now=now)
        result = qualify_metadata_workload_result(packet['workloads'][purpose])
        digest = result['workload_public_sha256']
        if digest in workload_digests:
            raise _deny()
        workload_digests.add(digest)
        source = expected['source']
        fields[purpose] = dict(
            workload_public_sha256=digest,
            provider_public_key=source['public_key'],
            authority_ref=source['authority_ref'],
            source_fingerprint=source['source_fingerprint'],
        )
    return fields


def public_cohort(packet, roles, *, now):
    fields = qualify_packet(packet, now=now)
    if type(roles) is not dict or set(roles) != set(fields):
        raise _deny()
    for p, value in roles.items():
        if (
            type(value) is not dict
            or set(value) != set(fields[p]) | {'plan_fingerprint'}
            or not _hex(value['plan_fingerprint'])
        ):
            raise _deny()
        if {k: value[k] for k in fields[p]} != fields[p]:
            raise _deny()
    request = packet['request']
    value = dict(
        schema=SCHEMA,
        scope=request['scope'],
        catalog_fingerprint=request['catalog_fingerprint'],
        predecessor_fingerprint=request['predecessor_fingerprint'],
        request_fingerprint=sha256(canonical(request)).hexdigest(),
        owner_public_key_sha256=sha256(bytes.fromhex(packet['owner_public_key'])).hexdigest(),
        roles=roles,
        registered_count=len(roles),
        unavailable=sorted(set(PURPOSES) - set(roles)),
        **FLAGS,
    )
    return dict(value, cohort_fingerprint=sha256(canonical(value)).hexdigest())


def qualify_cohort_presentation(packet, value, *, now):
    if type(value) is not dict or value != public_cohort(packet, value.get('roles'), now=now):
        raise _deny()
    return value


def qualify_enrollment_receipt(presentation, result):
    if (
        type(presentation) is not dict
        or presentation.get('schema') != SCHEMA
        or not _hex(presentation.get('cohort_fingerprint'))
    ):
        raise _deny()
    if (
        sha256(canonical({k: v for k, v in presentation.items() if k != 'cohort_fingerprint'})).hexdigest()
        != presentation['cohort_fingerprint']
    ):
        raise _deny()
    roles = {}
    for purpose, plan in presentation['roles'].items():
        roles[purpose] = dict(
            purpose=purpose,
            workload_public_sha256=plan['workload_public_sha256'],
            public_key=plan['provider_public_key'],
            authority_ref=plan['authority_ref'],
            execution_authorized=False,
            mutation_authorized=False,
        )
    expected = dict(schema=RECEIPT, cohort_fingerprint=presentation['cohort_fingerprint'], roles=roles, **FLAGS)
    if result != expected:
        raise _deny()
    return expected


ADMIN_SCHEMA = 'kaori.automation.native_provider_metadata_admin_approval.v1'


def admin_approval_payload(packet, presentation, *, now):
    """Public exact administrative decision; never a provider signing or run permit."""
    qualify_cohort_presentation(packet, presentation, now=now)
    request = packet['request']
    if request['predecessor_fingerprint'] is not None:
        raise _deny()  # Renewal reuses already enrolled immutable metadata roles.
    return dict(
        schema=ADMIN_SCHEMA,
        purpose='enroll-exact-read-only-provider-metadata',
        scope=request['scope'],
        catalog_fingerprint=request['catalog_fingerprint'],
        cohort_fingerprint=presentation['cohort_fingerprint'],
        request_fingerprint=presentation['request_fingerprint'],
        owner_public_key_sha256=presentation['owner_public_key_sha256'],
        issued_at=request['issued_at'],
        expires_at=request['expires_at'],
        **FLAGS,
    )


def qualify_admin_approval(packet, presentation, wire, owner_pin, *, now):
    if type(owner_pin) is not bytes or len(owner_pin) != 32 or packet.get('owner_public_key') != owner_pin.hex():
        raise _deny()
    expected = admin_approval_payload(packet, presentation, now=now)
    if _verify_envelope(wire, owner_pin) != expected:
        raise _deny()
    return expected['cohort_fingerprint']
