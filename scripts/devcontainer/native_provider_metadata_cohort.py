"""Native public plan derivation and separately authorized exact metadata enrollment."""

import json
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

from cryptography.hazmat.primitives import serialization

from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_provider_metadata_cohort_public import (
    FLAGS,
    RECEIPT,
    public_cohort,
    qualify_enrollment_receipt,
    qualify_packet,
)
from scripts.devcontainer.native_provider_metadata_install import plan_provider_metadata, provision_provider_metadata


def _deny():
    return ValueError('Exact protected metadata cohort refused; preserve target')


@dataclass(frozen=True, slots=True, repr=False)
class MetadataCohort:
    request: dict
    plans: tuple
    public: dict

    @property
    def fingerprint(self):
        return self.public['cohort_fingerprint']

    def presentation(self):
        return self.public


def derive_metadata_cohort(packet, *, now):
    fields = qualify_packet(packet, now=now)
    scope = packet['request']['scope']
    plans = []
    roles = {}
    for purpose, row in sorted(fields.items()):
        workload = serialization.load_pem_public_key(packet['workloads'][purpose]['public_key'].encode('ascii'))
        plan = plan_provider_metadata(
            project=scope['project'],
            cluster_id=scope['cluster'],
            purpose=purpose,
            provider_public_key=row['provider_public_key'],
            source_fingerprint=row['source_fingerprint'],
            workload=workload,
        )
        if (plan.authority_ref, plan.workload_public_sha256) != (row['authority_ref'], row['workload_public_sha256']):
            raise _deny()
        plans.append(plan)
        roles[purpose] = dict(row, plan_fingerprint=plan.fingerprint)
    return MetadataCohort(packet['request'], tuple(plans), public_cohort(packet, roles, now=now))


def provision_metadata_cohort(packet, *, transport, root, read_approval, clock):
    """Called only inside an already authorized protected native admin lifecycle.

    The outer installer owns its one-shot administrative claim. This native
    function never derives or grants its own approval, creates provider keys,
    reads a private workload, or starts a controller.
    """
    plan = derive_metadata_cohort(packet, now=clock())
    frozen = canonical(packet)

    def current():
        if (
            canonical(packet) != frozen
            or not _time(plan.request['issued_at']) <= clock() < _time(plan.request['expires_at'])
            or read_approval() != plan.fingerprint
        ):
            raise _deny()

    current()
    roles = {}
    for item in plan.plans:

        def approved(ref):
            current()
            return ref == item.fingerprint

        result = provision_provider_metadata(transport=transport, root=root, plan=item, authority_current=approved)
        current()
        roles[item.purpose] = result
    return qualify_enrollment_receipt(
        plan.presentation(), dict(schema=RECEIPT, cohort_fingerprint=plan.fingerprint, roles=roles, **FLAGS)
    )


def main():
    if os.geteuid() != 1000 or sys.stdin.isatty() or sys.stdout.isatty():
        raise _deny()
    raw = sys.stdin.buffer.read(131073)
    if not 0 < len(raw) <= 131072:
        raise _deny()
    value = json.loads(raw)
    if canonical(value) != raw:
        raise _deny()
    print(canonical(derive_metadata_cohort(value, now=datetime.now(UTC)).presentation()).decode('ascii'))


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: exact native metadata public plan refused') from None


def provision_approved_metadata_cohort(packet, *, transport, root, read_owner_pin, read_approval_wire, clock):
    """Re-derive and check the signed cohort at every native administrative boundary.

    The existing independently protected native owner pin and one-shot native
    admin lifecycle are supplied by the installer. Neither the App nor this
    native child creates its own authority.
    """
    from scripts.devcontainer.native_provider_metadata_cohort_public import qualify_admin_approval

    plan = derive_metadata_cohort(packet, now=clock())
    pin = read_owner_pin()
    wire = read_approval_wire()

    def approval():
        if read_owner_pin() != pin or read_approval_wire() != wire:
            raise _deny()
        return qualify_admin_approval(packet, plan.presentation(), wire, pin, now=clock())

    approval()
    return provision_metadata_cohort(packet, transport=transport, root=root, read_approval=approval, clock=clock)
