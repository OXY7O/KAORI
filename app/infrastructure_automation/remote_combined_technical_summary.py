"""Source-only redacted combined technical result summary, not JobExecution staging.

Verify the separate signed result against exact independently derived
provider context. The remaining independent observations are explicit; no
full-result type, gate promotion, row write or Run authority is introduced.
"""

from __future__ import annotations

from datetime import datetime

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.infrastructure_automation.kubernetes.technical_clock_observation import assess_technical_clock
from app.infrastructure_automation.kubernetes.technical_network_observation import assess_passive_network
from app.infrastructure_automation.kubernetes.technical_prerequisite_observation import assess_local_prerequisites
from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_witness import (
    verify_combined_technical_clock_witness,
    verify_combined_technical_independent_witness,
)
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    CLOCK_PURPOSE,
    CombinedWitnessAppointment,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_technical_context import TechnicalReviewContext
from app.infrastructure_automation.remote_technical_independent_witness import (
    WITNESS_PURPOSES,
    TechnicalWitnessInput,
)
from app.infrastructure_automation.remote_technical_stream import RemoteTechnicalReview
from app.infrastructure_automation.source import AutomationPilotDenied


def qualify_combined_technical_summary(
    wire: bytes,
    *,
    context: TechnicalReviewContext,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    root_key: Ed25519PublicKey,
    receipt_wire: bytes,
    not_before: datetime,
    not_after: datetime,
    now: datetime,
    clock_reference_wire: bytes | None = None,
    clock_observer_key: Ed25519PublicKey | None = None,
    clock_reference_authority_ref: str | None = None,
    independent_witnesses: dict[str, TechnicalWitnessInput] | None = None,
    witness_appointment: CombinedWitnessAppointment | None = None,
    excluded_observer_keys: tuple[bytes, ...] = (),
) -> dict[str, object]:
    """Build a redacted partial summary, never a full preflight JobExecution."""
    try:
        if type(context) is not TechnicalReviewContext or type(binding) is not CombinedTechnicalResultBinding:
            raise ValueError('unqualified technical context')
        context_ref = context.fingerprint(targets)
        if (
            binding.target_review_fingerprint != context_ref
            or binding.connection_id != context.connection_id
            or binding.host_registry_fingerprint != context.host_registry_fingerprint
            or binding.host_access_fingerprint != context.host_access_fingerprint
            or binding.inventory_store_binding != context.inventory_store_binding
        ):
            raise ValueError('unqualified technical context')
        signed = verify_combined_technical_handoff(
            wire,
            binding=binding,
            targets=targets,
            root_key=root_key,
            receipt_wire=receipt_wire,
            not_before=not_before,
            not_after=not_after,
            now=now,
        )
        technical = RemoteTechnicalReview(tuple(item.technical for item in signed.review.hosts))
        facts = tuple(item.facts for item in signed.review.hosts)
        os_count = sum(host.os_supported for host in facts)
        capacity_count = sum(host.capacity_sufficient for host in facts)
        members = context.inventory()
        topology = assess_technical_topology(members, context.topology())
        network = assess_passive_network(
            {asset: row['address'] for asset, row in members.items()},
            [host.network for host in technical.hosts],
            pod_cidr=context.pod_cidr,
            service_cidr=context.service_cidr,
        )
        prerequisites = assess_local_prerequisites(
            {asset: row['role'] for asset, row in members.items()},
            {host.asset_id: host.prerequisites for host in technical.hosts},
        )
        clock_status = 'unknown'
        clock_fingerprint = None
        has_witness = bool(independent_witnesses) or any(
            value is not None for value in (clock_reference_wire, clock_observer_key, clock_reference_authority_ref)
        )
        pins = {}
        witness_not_before, witness_not_after = not_before, not_after
        if has_witness or witness_appointment is not None:
            key_receipt = verify_combined_technical_key_receipt(
                receipt_wire,
                binding=binding,
                root_key=root_key,
                not_before=not_before,
                not_after=not_after,
                now=now,
            )
            appointed = qualify_combined_witness_appointment(
                witness_appointment,
                binding=binding,
                not_before=not_before,
                not_after=not_after,
                now=now,
                excluded_keys=(root_key.public_bytes_raw(), key_receipt.result_key, *excluded_observer_keys),
            )
            pins = appointed.pins
            witness_not_before, witness_not_after = appointed.issued_at, appointed.expires_at
        if any(
            value is not None
            for value in (
                clock_reference_wire,
                clock_observer_key,
                clock_reference_authority_ref,
            )
        ):
            if (
                type(clock_reference_wire) is not bytes
                or not isinstance(clock_observer_key, Ed25519PublicKey)
                or type(clock_reference_authority_ref) is not str
            ):
                raise ValueError('incomplete independent clock authority')
            key_receipt = verify_combined_technical_key_receipt(
                receipt_wire,
                binding=binding,
                root_key=root_key,
                not_before=not_before,
                not_after=not_after,
                now=now,
            )
            observer = clock_observer_key.public_bytes_raw()
            pin = pins.get(CLOCK_PURPOSE)
            if pin is None or (observer, clock_reference_authority_ref) != (pin.public_key, pin.authority_ref):
                raise ValueError('clock witness has no matching independent appointment')
            if observer in (root_key.public_bytes_raw(), key_receipt.result_key):
                raise ValueError('clock observer must be independently bound')
            witness = verify_combined_technical_clock_witness(
                clock_reference_wire,
                binding=binding,
                targets=targets,
                result_fingerprint=signed.fingerprint,
                reference_authority_ref=clock_reference_authority_ref,
                observer_key=clock_observer_key,
                not_before=witness_not_before,
                not_after=witness_not_after,
                now=now,
            )
            clock_fingerprint = witness.fingerprint
            clock_status = assess_technical_clock(
                tuple(target.asset_id for target in targets),
                {host.asset_id: host.clock for host in technical.hosts},
                witness.reference_windows(),
                max_skew_ms=5000,
            ).status
        independent_statuses = {purpose: 'unknown' for purpose in sorted(WITNESS_PURPOSES)}
        witness_fingerprints: dict[str, str] = {}
        if independent_witnesses is not None:
            if type(independent_witnesses) is not dict or set(independent_witnesses) - WITNESS_PURPOSES:
                raise ValueError('unqualified independent witnesses')
            key_receipt = verify_combined_technical_key_receipt(
                receipt_wire,
                binding=binding,
                root_key=root_key,
                not_before=not_before,
                not_after=not_after,
                now=now,
            )
            used_keys = {root_key.public_bytes_raw(), key_receipt.result_key}
            if clock_observer_key is not None:
                used_keys.add(clock_observer_key.public_bytes_raw())
            for purpose, item in sorted(independent_witnesses.items()):
                if type(item) is not TechnicalWitnessInput or not isinstance(item.observer_key, Ed25519PublicKey):
                    raise ValueError('unqualified independent witness')
                observer = item.observer_key.public_bytes_raw()
                pin = pins.get(purpose)
                if pin is None or (observer, item.authority_ref) != (pin.public_key, pin.authority_ref):
                    raise ValueError('witness has no matching independent appointment')
                if observer in used_keys:
                    raise ValueError('independent witnesses require distinct purpose keys')
                used_keys.add(observer)
                assessment = verify_combined_technical_independent_witness(
                    item,
                    purpose=purpose,
                    context=context,
                    binding=binding,
                    targets=targets,
                    review=technical,
                    result_fingerprint=signed.fingerprint,
                    not_before=witness_not_before,
                    not_after=witness_not_after,
                    now=now,
                )
                independent_statuses[purpose] = assessment.status
                witness_fingerprints[purpose] = assessment.fingerprint
        requirements = [
            'dns_resolution',
            'network_path_policy',
            'privileged_identity',
            'source_ee_admission',
            'canonical_commit',
            'remote_cessation',
        ]
        for purpose, status in independent_statuses.items():
            if status in ('observed_resolution', 'observed_policy'):
                requirements.remove(purpose)
        if os_count != 3 or capacity_count != 3:
            requirements.append('current_os_capacity')
        if clock_status != 'observed_within_bound':
            requirements.append('clock_reference')
        return {
            'schema_version': 1,
            'kind': 'combined_technical_observations_partial_v1',
            'status': 'partially_succeeded',
            'connection_id': context.connection_id,
            'result_fingerprint': signed.fingerprint,
            'receipt_fingerprint': signed.receipt_fingerprint,
            'target_context_fingerprint': context_ref,
            'source_review_fingerprint': binding.source_review_fingerprint,
            'host_registry_fingerprint': binding.host_registry_fingerprint,
            'host_access_fingerprint': binding.host_access_fingerprint,
            'inventory_store_binding': binding.inventory_store_binding,
            'observed_hosts': len(technical.hosts),
            'os_supported_hosts': os_count,
            'capacity_qualified_hosts': capacity_count,
            'network_status': network.status,
            'clock_status': clock_status,
            'clock_reference_fingerprint': clock_fingerprint,
            'prerequisite_status': prerequisites.status,
            'swap_change_hosts': prerequisites.swap_change_hosts,
            'port_review_hosts': prerequisites.port_review_hosts,
            'kernel_activation_hosts': prerequisites.kernel_activation_hosts,
            'topology_status': topology.status,
            'prospective_peer_paths': len(topology.peer_paths),
            'dns_status': independent_statuses['dns_resolution'],
            'network_policy_status': independent_statuses['network_path_policy'],
            'privilege_status': independent_statuses['privileged_identity'],
            'independent_witness_fingerprints': witness_fingerprints,
            'independent_requirements': requirements,
            'full_preflight_verified': False,
            'execution_authorized': False,
            'mutation_authorized': False,
            'remote_cessation_verified': False,
            'runtime_attestation_verified': False,
        }
    except Exception:
        raise AutomationPilotDenied('Technical observation summary unavailable or unqualified') from None
