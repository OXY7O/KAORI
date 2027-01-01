"""Protected independent network owner review of one exact attempt.

Only the separately installed independent authority may supply the complete
enforcement and forwarding readers and signing port. A worker, browser, or
endpoint candidate cannot select them. This composes existing independent
observations; it does not establish completeness of an unqualified adapter or
create a key, grant, network rule, listener, or execution permission.
"""

from dataclasses import asdict, dataclass
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer.combined_linux_native_sources import EndpointPolicyObservation
from scripts.devcontainer.combined_linux_network_authority import (
    PATH_SCHEMA,
    NetworkPolicyAuthority,
    _deny,
    _hex,
    _path,
    _time,
    _verify_exact_paths,
    canonical_statement,
    verify_network_policy,
)
from scripts.devcontainer.combined_linux_path_policy import PeerPacket, packets_for_asset


@dataclass(frozen=True, slots=True)
class EndpointCompleteness:
    authority: NetworkPolicyAuthority
    asset: str
    observation_sha256: str
    evidence_ref: str
    # Independent complete enforcement decisions, not endpoint candidates.
    decisions: tuple[tuple[PeerPacket, str], ...]


@dataclass(frozen=True, slots=True)
class ForwardingEvidence:
    authority: NetworkPolicyAuthority
    packet: PeerPacket
    state: str
    evidence_ref: str


@dataclass(frozen=True, slots=True, repr=False)
class NetworkPolicyReview:
    authority: NetworkPolicyAuthority
    scope: str
    statement: bytes
    fingerprint: str

    def presentation(self):
        return dict(
            state='approval_required',
            path_count=10,
            execution_authorized=False,
            mutation_authorized=False,
            full_preflight_verified=False,
        )


def prepare_network_policy_review(
    *,
    scope,
    authority,
    inventory,
    paths,
    read_scope,
    read_authority,
    read_inventory,
    read_paths,
    read_endpoint,
    read_completeness,
    read_forwarding,
    clock,
    not_before,
    not_after,
    issued_at,
    expires_at,
):
    """Derive exact public transcript from independent read ports only."""
    try:
        if (
            type(authority) is not NetworkPolicyAuthority
            or not _hex(scope)
            or type(inventory) is not dict
            or len(inventory) != 3
            or type(paths) is not tuple
            or len(paths) != 10
            or len({_path(path) for path in paths}) != 10
        ):
            raise _deny()
        authority.public_payload()
        if _time(issued_at.isoformat()) != issued_at or _time(expires_at.isoformat()) != expires_at:
            raise _deny()
        frozen_inventory = canonical_statement(inventory)
        frozen_paths = tuple(_path(path) for path in paths)

        def current():
            if (
                read_scope() != scope
                or read_authority() != authority
                or canonical_statement(read_inventory()) != frozen_inventory
                or canonical_statement(inventory) != frozen_inventory
                or tuple(_path(path) for path in read_paths()) != frozen_paths
                or tuple(_path(path) for path in paths) != frozen_paths
                or not not_before <= issued_at <= clock() < expires_at <= not_after
            ):
                raise _deny()

        current()
        endpoints, complete, decisions = {}, {}, {}
        for asset in sorted(inventory):
            observed = read_endpoint(asset)
            if type(observed) is not EndpointPolicyObservation or observed.binding.asset_id != asset:
                raise _deny()
            evidence = read_completeness(asset)
            packets = packets_for_asset(inventory, paths, asset)
            if (
                type(evidence) is not EndpointCompleteness
                or evidence.authority != authority
                or evidence.asset != asset
                or evidence.observation_sha256 != sha256(canonical_statement(asdict(observed))).hexdigest()
                or not _hex(evidence.evidence_ref)
                or type(evidence.decisions) is not tuple
                or tuple(p for p, _ in evidence.decisions) != packets
                or any(s not in ('allowed', 'denied', 'unknown') for _, s in evidence.decisions)
            ):
                raise _deny()
            endpoints[asset] = observed
            complete[asset] = evidence
            decisions[asset] = dict(evidence.decisions)
        forward = {}
        rows = []
        for path in paths:
            packet = next(p for p in packets_for_asset(inventory, paths, path.source_asset) if p.key() == _path(path))
            observed = read_forwarding(packet)
            if (
                type(observed) is not ForwardingEvidence
                or observed.authority != authority
                or observed.packet != packet
                or observed.state not in ('allowed', 'denied', 'unknown')
                or not _hex(observed.evidence_ref)
            ):
                raise _deny()
            forward[packet] = observed
            rows.append(
                dict(
                    kind=packet.kind,
                    source_asset=packet.source_asset,
                    destination_asset=packet.destination_asset,
                    protocol=packet.protocol,
                    port=packet.port,
                    state=observed.state,
                    native_evidence_ref=observed.evidence_ref,
                    source_egress=decisions[packet.source_asset][packet],
                    destination_ingress=decisions[packet.destination_asset][packet],
                )
            )
        body = dict(
            schema=PATH_SCHEMA,
            scope=scope,
            authority=authority.public_payload(),
            issued_at=issued_at.isoformat(),
            expires_at=expires_at.isoformat(),
            endpoints={
                asset: dict(observation=asdict(o), completeness_evidence_ref=complete[asset].evidence_ref)
                for asset, o in endpoints.items()
            },
            paths=rows,
            execution_authorized=False,
            mutation_authorized=False,
        )
        # Same verifier used by the consumer, before any signature request.
        _verify_exact_paths(body, '0' * 64, endpoints, paths, inventory)
        if any(
            read_endpoint(asset) != o or read_completeness(asset) != complete[asset] for asset, o in endpoints.items()
        ) or any(read_forwarding(packet) != evidence for packet, evidence in forward.items()):
            raise _deny()
        current()
        statement = canonical_statement(body)
        fingerprint = sha256(
            canonical_statement(
                dict(
                    schema='kaori.native-independent-network-review.v1',
                    authority=authority.public_payload(),
                    scope=scope,
                    statement_sha256=sha256(statement).hexdigest(),
                )
            )
        ).hexdigest()
        return NetworkPolicyReview(authority, scope, statement, fingerprint)
    except Exception:
        raise _deny() from None


def sign_network_policy_review(review, *, read_approval, sign, **ports):
    """One exact current authority-selected transcript; no generic sign API."""
    try:
        if type(review) is not NetworkPolicyReview:
            raise _deny()

        def current():
            if read_approval() != review.fingerprint or prepare_network_policy_review(**ports) != review:
                raise _deny()
            if not ports['not_before'] <= ports['clock']() < ports['expires_at']:
                raise _deny()

        current()
        signature = sign(review.statement)
        Ed25519PublicKey.from_public_bytes(review.authority.public_key).verify(signature, review.statement)
        current()
        import json

        wire = canonical_statement(dict(payload=json.loads(review.statement), signature=signature.hex()))
        endpoints = {a: ports['read_endpoint'](a) for a in ports['inventory']}
        verify_network_policy(
            wire,
            authority=review.authority,
            scope=review.scope,
            endpoints=endpoints,
            paths=ports['paths'],
            inventory=ports['inventory'],
            now=ports['clock'](),
            not_before=ports['not_before'],
            not_after=ports['not_after'],
        )
        current()
        return wire
    except Exception:
        raise _deny() from None
