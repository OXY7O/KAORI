"""Exact independent network-policy evidence for the existing ten-path pilot.

The separately enrolled authority owns complete endpoint/forwarding policy,
not passive worker facts or an arbitrary caller's allow assertion. The
protected installer pins its public identity in the source manifest. A
signed receipt cannot turn an unsupported native endpoint into Allowed.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer.combined_linux_native_sources import (
    _DIGEST,
    EndpointPolicyObservation,
    ExternalPathObservation,
    SourceRefused,
    qualify_binding_shape,
)
from scripts.devcontainer.combined_linux_read_transport import _canonical as canonical_statement

SCHEMA = 'kaori.native-network-authority-policy.v1'
PATH_SCHEMA = 'kaori.native-network-authority-policy.v2'
STATES = frozenset({'allowed', 'denied', 'unknown'})


def _deny():
    return SourceRefused('Independent network authority evidence refused')


def _hex(value):
    return type(value) is str and _DIGEST.fullmatch(value) is not None


@dataclass(frozen=True, slots=True, repr=False)
class NetworkPolicyAuthority:
    public_key: bytes
    authority_ref: str
    source_fingerprint: str

    def public_payload(self):
        if (
            type(self.public_key) is not bytes
            or len(self.public_key) != 32
            or not _hex(self.authority_ref)
            or not _hex(self.source_fingerprint)
        ):
            raise _deny()
        return dict(
            public_key=self.public_key.hex(),
            authority_ref=self.authority_ref,
            source_fingerprint=self.source_fingerprint,
        )


def _time(value):
    if type(value) is not str:
        raise _deny()
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() != UTC.utcoffset(None) or stamp.isoformat() != value:
        raise _deny()
    return stamp


def _path(path):
    return path.kind, path.source_asset, path.destination_asset, path.protocol, path.port


def _state(local, candidate, qualified):
    # Local deny is conclusive. Local unknown may become Allowed only where
    # the actual native parser observed a supported allow candidate AND the
    # separately admitted complete-policy authority asserts all additional
    # enforcement layers for that exact current native evidence.
    if local not in ('denied', 'unknown') or candidate not in STATES | {None} or qualified not in STATES:
        raise _deny()
    if local == 'denied' and qualified != 'denied':
        raise _deny()
    if qualified == 'allowed' and candidate != 'allowed':
        raise _deny()
    return qualified


def verify_network_policy(wire, *, authority, scope, endpoints, paths, now, not_before, not_after, inventory=None):
    """Requalify exact native endpoint observations and the independent signature.

    The caller supplies the independently selected authority and exact
    attempt scope, not values extracted from the proof. No authorization,
    firewall write, broad allow-list or source enrollment happens here.
    """
    try:
        if (
            type(authority) is not NetworkPolicyAuthority
            or not _hex(scope)
            or type(wire) is not bytes
            or not 0 < len(wire) <= 32768
            or not not_before <= now < not_after
        ):
            raise _deny()
        envelope = json.loads(wire)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or canonical_statement(envelope) != wire
            or type(envelope['signature']) is not str
            or len(envelope['signature']) != 128
        ):
            raise _deny()
        body = envelope['payload']
        if (
            type(body) is not dict
            or set(body)
            != {
                'schema',
                'scope',
                'authority',
                'issued_at',
                'expires_at',
                'endpoints',
                'paths',
                'execution_authorized',
                'mutation_authorized',
            }
            or body['schema'] not in (SCHEMA, PATH_SCHEMA)
            or body['scope'] != scope
            or body['authority'] != authority.public_payload()
            or body['execution_authorized'] is not False
            or body['mutation_authorized'] is not False
            or not not_before <= _time(body['issued_at']) <= now < _time(body['expires_at']) <= not_after
        ):
            raise _deny()
        Ed25519PublicKey.from_public_bytes(authority.public_key).verify(
            bytes.fromhex(envelope['signature']), canonical_statement(body)
        )
        if (
            type(endpoints) is not dict
            or len(endpoints) != 3
            or type(body['endpoints']) is not dict
            or set(body['endpoints']) != set(endpoints)
            or len(paths) != 10
        ):
            raise _deny()
        proof_ref = sha256(wire).hexdigest()
        if body['schema'] == PATH_SCHEMA:
            return _verify_exact_paths(body, proof_ref, endpoints, paths, inventory)
        if any(value.path_candidates for value in endpoints.values()):
            raise _deny()  # no v1 downgrade of exact-path evidence
        effective = {}
        for asset, observed in endpoints.items():
            row = body['endpoints'][asset]
            if (
                type(observed) is not EndpointPolicyObservation
                or observed.binding.asset_id != asset
                or not _hex(observed.evidence_ref)
                or type(row) is not dict
                or set(row) != {'observation', 'ingress', 'egress', 'completeness_evidence_ref'}
                or canonical_statement(row['observation']) != canonical_statement(asdict(observed))
                or not _hex(row['completeness_evidence_ref'])
            ):
                raise _deny()
            qualify_binding_shape(observed.binding, 'network_path_policy')
            effective[asset] = replace(
                observed,
                # Legacy global claims remain diagnostic only; an independent
                # exact per-path v2 proof is mandatory for positive preflight.
                ingress='denied'
                if _state(observed.ingress, observed.candidate_ingress, row['ingress']) == 'denied'
                else 'unknown',
                egress='denied'
                if _state(observed.egress, observed.candidate_egress, row['egress']) == 'denied'
                else 'unknown',
                evidence_ref=sha256(
                    canonical_statement(
                        {
                            'native': observed.evidence_ref,
                            'authority_policy': proof_ref,
                            'complete_enforcement': row['completeness_evidence_ref'],
                        }
                    )
                ).hexdigest(),
            )
        required = {_path(path) for path in paths}
        if len(required) != 10 or type(body['paths']) is not list or len(body['paths']) != 10:
            raise _deny()
        external = {}
        for row in body['paths']:
            if type(row) is not dict or set(row) != {
                'kind',
                'source_asset',
                'destination_asset',
                'protocol',
                'port',
                'state',
                'native_evidence_ref',
            }:
                raise _deny()
            path = (row['kind'], row['source_asset'], row['destination_asset'], row['protocol'], row['port'])
            if (
                path not in required
                or path in external
                or type(row['port']) is not int
                or row['state'] not in STATES
                or not _hex(row['native_evidence_ref'])
            ):
                raise _deny()
            external[path] = ExternalPathObservation(
                path,
                row['state'],
                sha256(
                    canonical_statement(
                        {'authority_policy': proof_ref, 'native_forwarding': row['native_evidence_ref']}
                    )
                ).hexdigest(),
            )
        if set(external) != required:
            raise _deny()
        return effective, external
    except Exception:
        raise _deny() from None


def _verify_exact_paths(body, proof_ref, endpoints, paths, inventory):
    """Authorize only the independently signed complete policy for each exact path."""
    from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset

    candidates = {}
    for asset, observed in endpoints.items():
        row = body['endpoints'][asset]
        if (
            type(observed) is not EndpointPolicyObservation
            or observed.binding.asset_id != asset
            or observed.ingress not in ('unknown', 'denied')
            or observed.egress not in ('unknown', 'denied')
            or not _hex(observed.evidence_ref)
            or type(row) is not dict
            or set(row) != {'observation', 'completeness_evidence_ref'}
            or canonical_statement(row['observation']) != canonical_statement(asdict(observed))
            or not _hex(row['completeness_evidence_ref'])
            or type(observed.path_candidates) is not tuple
            or tuple(c.packet for c in observed.path_candidates) != packets_for_asset(inventory, paths, asset)
        ):
            raise _deny()
        qualify_binding_shape(observed.binding, 'network_path_policy')
        for value in observed.path_candidates:
            direction = 'egress' if value.packet.source_asset == asset else 'ingress'
            if (
                type(value) is not NativePathCandidate
                or value.qualify(source_only=True) != value
                or (getattr(observed, direction) == 'denied' and value.candidate != 'denied')
            ):
                raise _deny()
            candidates[asset, value.packet.key()] = value
    expected = {_path(path) for path in paths}
    if len(expected) != 10 or type(body['paths']) is not list or len(body['paths']) != 10:
        raise _deny()
    external = {}
    qualified = {}
    for row in body['paths']:
        if type(row) is not dict or set(row) != {
            'kind',
            'source_asset',
            'destination_asset',
            'protocol',
            'port',
            'state',
            'native_evidence_ref',
            'source_egress',
            'destination_ingress',
        }:
            raise _deny()
        path = (row['kind'], row['source_asset'], row['destination_asset'], row['protocol'], row['port'])
        if (
            path not in expected
            or path in external
            or type(row['port']) is not int
            or row['state'] not in STATES
            or not _hex(row['native_evidence_ref'])
        ):
            raise _deny()
        src = candidates[path[1], path]
        dst = candidates[path[2], path]
        if src.packet != dst.packet:
            raise _deny()
        for asset, c, value in ((path[1], src, row['source_egress']), (path[2], dst, row['destination_ingress'])):
            local = 'denied' if c.candidate == 'denied' else 'unknown'
            qualified[asset, path] = replace(c, qualified=_state(local, c.candidate, value)).qualify()
        external[path] = ExternalPathObservation(
            path,
            row['state'],
            sha256(
                canonical_statement(dict(authority_policy=proof_ref, native_forwarding=row['native_evidence_ref']))
            ).hexdigest(),
        )
    if set(external) != expected or set(qualified) != set(candidates):
        raise _deny()
    effective = {}
    for asset, observed in endpoints.items():
        effective[asset] = replace(
            observed,
            path_candidates=tuple(qualified[asset, c.packet.key()] for c in observed.path_candidates),
            evidence_ref=sha256(
                canonical_statement(
                    dict(
                        native=observed.evidence_ref,
                        authority_policy=proof_ref,
                        complete_enforcement=body['endpoints'][asset]['completeness_evidence_ref'],
                    )
                )
            ).hexdigest(),
        )
    return effective, external
