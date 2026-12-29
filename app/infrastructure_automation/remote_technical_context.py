"""Private canonical target intent for the separately signed technical result.

The future canonical owner must independently resolve current registry,
access/trust, provider receipt/parser and target authority before calling.
This module is deterministic, not a provider or approval reader.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from hashlib import sha256
from ipaddress import IPv4Address

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.technical_network_observation import _cluster_network
from app.infrastructure_automation.kubernetes.technical_topology_intent import _STATIC, assess_technical_topology
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget, _qualified_targets
from app.infrastructure_automation.remote_technical_result_binding import technical_targets_fingerprint
from app.infrastructure_automation.remote_technical_source import technical_source_policy_blobs
from app.infrastructure_automation.source import AutomationPilotDenied

_HEX = re.compile(r'[a-f0-9]{64}')


def _deny() -> AutomationPilotDenied:
    return AutomationPilotDenied('Canonical technical target context is unavailable or unqualified')


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalInventoryMember:
    asset_id: str
    role: str
    address: str
    ssh_port: int


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalDnsRequirement:
    asset_id: str
    name: str
    expected_ipv4: str | None = None


def validated_technical_dns_rows(
    dns_policy_ref: str | None, dns_requirements: tuple[TechnicalDnsRequirement, ...], assets: set[str]
) -> list[dict[str, object]]:
    if dns_policy_ref is None and dns_requirements == ():
        return []
    if (
        type(dns_policy_ref) is not str
        or _HEX.fullmatch(dns_policy_ref) is None
        or type(dns_requirements) is not tuple
        or not 1 <= len(dns_requirements) <= 24
    ):
        raise _deny()
    rows = []
    seen = set()
    covered = set()
    for value in dns_requirements:
        if (
            type(value) is not TechnicalDnsRequirement
            or value.asset_id not in assets
            or type(value.name) is not str
            or len(value.name) > 253
            or re.fullmatch(
                r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', value.name
            )
            is None
            or (value.asset_id, value.name) in seen
        ):
            raise _deny()
        if value.expected_ipv4 is not None:
            if type(value.expected_ipv4) is not str:
                raise _deny()
            address = IPv4Address(value.expected_ipv4)
            if str(address) != value.expected_ipv4 or address.is_unspecified or address.is_multicast:
                raise _deny()
        seen.add((value.asset_id, value.name))
        covered.add(value.asset_id)
        rows.append(asdict(value))
    if covered != assets:
        raise _deny()
    return sorted(rows, key=lambda row: (row['asset_id'], row['name']))


@dataclass(frozen=True, slots=True, repr=False)
class TechnicalReviewContext:
    connection_id: int
    target_authority_ref: str
    host_registry_fingerprint: str
    host_access_fingerprint: str
    inventory_store_binding: str
    members: tuple[TechnicalInventoryMember, ...]
    pod_cidr: str
    service_cidr: str
    dns_policy_ref: str | None = None
    dns_requirements: tuple[TechnicalDnsRequirement, ...] = ()

    def _dns(self, assets: set[str]) -> list[dict[str, object]]:
        return validated_technical_dns_rows(self.dns_policy_ref, self.dns_requirements, assets)

    def inventory(self) -> dict[str, dict[str, object]]:
        if (
            type(self.members) is not tuple
            or len(self.members) != 3
            or any(type(member) is not TechnicalInventoryMember for member in self.members)
        ):
            raise _deny()
        rows = {
            member.asset_id: {'role': member.role, 'address': member.address, 'ssh_port': member.ssh_port}
            for member in self.members
        }
        if len(rows) != 3:
            raise _deny()
        return rows

    def topology(self) -> dict[str, object]:
        members = self.inventory()
        masters = [asset for asset, row in members.items() if row['role'] == 'control_plane']
        if len(masters) != 1:
            raise _deny()
        master = masters[0]
        intent = {
            **_STATIC,
            'api_asset_id': master,
            'api_address': members[master]['address'],
            'api_port': 6443,
            'etcd_members': [master],
        }
        if assess_technical_topology(members, intent).status != 'prospective_intent_only':
            raise _deny()
        return intent

    def fingerprint(self, targets: tuple[RemoteFactsTarget, ...]) -> str:
        try:
            references = {
                'target_authority_ref': self.target_authority_ref,
                'host_registry_fingerprint': self.host_registry_fingerprint,
                'host_access_fingerprint': self.host_access_fingerprint,
                'inventory_store_binding': self.inventory_store_binding,
            }
            if (
                type(self.connection_id) is not int
                or self.connection_id <= 0
                or any(type(value) is not str or _HEX.fullmatch(value) is None for value in references.values())
            ):
                raise _deny()
            expected = _qualified_targets(targets)
            members = self.inventory()
            if {target.asset_id: target.role for target in expected.values()} != {
                asset: row['role'] for asset, row in members.items()
            }:
                raise _deny()
            intent = self.topology()
            pod, service = _cluster_network(self.pod_cidr), _cluster_network(self.service_cidr)
            if pod.overlaps(service) or any(
                IPv4Address(row['address']) in pod or IPv4Address(row['address']) in service for row in members.values()
            ):
                raise _deny()
            profile, policy = technical_source_policy_blobs()
            return sha256(
                canonical_statement(
                    {
                        'schema': 'kaori.automation.technical_target_context.v1',
                        'connection_id': self.connection_id,
                        **references,
                        'targets_fingerprint': technical_targets_fingerprint(targets),
                        'members': [
                            asdict(member) for member in sorted(self.members, key=lambda member: member.asset_id)
                        ],
                        'pod_cidr': str(pod),
                        'service_cidr': str(service),
                        'topology': intent,
                        'technical_profile_blob': profile,
                        'technical_policy_blob': policy,
                        'dns_policy_ref': self.dns_policy_ref,
                        'dns_requirements': self._dns(set(members)),
                    }
                )
            ).hexdigest()
        except (TypeError, ValueError) as exc:
            raise _deny() from exc
