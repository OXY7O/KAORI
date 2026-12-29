"""Installer-owned public DNS policy reader preparation before user review.

The independently installed and signed package can qualify the public policy
reader without an existing request, decision, job or execution permission.
Fixed source-only fragments are used by the future admitted installer, not
written to an active project by this module.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer.combined_native_installation_delivery import read_public_package
from scripts.devcontainer.combined_native_witness_installer import native_witness_mounts
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope, _scope_valid
from scripts.devcontainer.portable_docker import VOLUME, VOLUME_KEY, private_subpath


@dataclass(frozen=True, slots=True, repr=False)
class QualifiedNativePolicyReaderScope:
    scope: NativeWitnessScope
    installation_fingerprint: str
    registry_fingerprint: str
    intent_fingerprint: str
    package_fingerprint: str
    policy_generation: str
    root_public_key: bytes
    expires_at: datetime
    execution_authorized: bool = False
    mutation_authorized: bool = False


def _deny():
    return AutomationPilotDenied('Installed native policy reader scope unavailable or unqualified')


def _valid(value):
    return (
        type(value) is QualifiedNativePolicyReaderScope
        and _scope_valid(value.scope)
        and all(
            _digest(x)
            for x in (
                value.installation_fingerprint,
                value.registry_fingerprint,
                value.intent_fingerprint,
                value.package_fingerprint,
                value.policy_generation,
            )
        )
        and type(value.root_public_key) is bytes
        and len(value.root_public_key) == 32
        and value.execution_authorized is False
        and value.mutation_authorized is False
    )


def qualify_native_policy_reader_scope(*, package_read_ports, read_role_mounts):
    """Read and validate installed public package without a request selection."""
    try:
        if type(package_read_ports) is not dict or set(package_read_ports) != {
            'intent',
            'expected_fingerprint',
            'read_approval',
            'read_scope',
            'read_custody',
            'read_custody_origin',
            'qualify_custody_origin',
            'read_owner_authorities',
            'read_native_pin',
            'read_provider_source',
            'read_policy_generation',
            'clock',
        }:
            raise _deny()
        package = read_public_package(**package_read_ports)
        installed, registry, topology = package.installation, package.registry, package.topology
        if (
            registry.unavailable != ()
            or tuple(r.purpose for r in registry.registrations) != tuple(sorted(PURPOSES))
            or len({r.source_fingerprint for r in registry.registrations}) != len(PURPOSES)
            or not _digest(topology.policy_generation)
            or read_role_mounts() != dict(topology.roles)
            or read_public_package(**package_read_ports) != package
            or read_role_mounts() != dict(topology.roles)
        ):
            raise _deny()
        scope = QualifiedNativePolicyReaderScope(
            installed.scope,
            installed.fingerprint,
            registry.fingerprint,
            package.intent.fingerprint,
            package_read_ports['expected_fingerprint'],
            topology.policy_generation,
            dict(installed.pins)['dns-policy'].public_key,
            min(installed.expires_at, registry.expires_at),
        )
        if not _valid(scope) or not package_read_ports['clock']() < scope.expires_at:
            raise _deny()
        return scope
    except Exception:
        raise _deny() from None


def native_policy_workspace_fragment(scope, *, read_current, clock):
    """Exact workspace-only read-only Compose fragment, never applied here."""
    try:

        def check():
            if not _valid(scope) or not clock() < scope.expires_at or read_current() != scope:
                raise _deny()

        check()
        mount = {
            'type': 'volume',
            'source': VOLUME_KEY,
            'target': '/run/kaori/combined-provider-dns-policy',
            'read_only': True,
            'volume': {
                'nocopy': True,
                'subpath': private_subpath(
                    scope.scope.project, 'combined-independent-witness/policy/' + scope.policy_generation
                ),
            },
        }
        result = {
            'services': {'workspace': {'volumes': [mount]}},
            'volumes': {VOLUME_KEY: {'external': True, 'name': VOLUME}},
        }
        check()
        return result
    except Exception:
        raise _deny() from None


def native_pre_request_reader_mounts(scope, *, project, cluster, source, image, connection_id, operation):
    """Exact policy mount for a current request reader; signer receives none."""
    if not _valid(scope) or (project, cluster, source, image, connection_id) != (
        scope.scope.project,
        scope.scope.cluster,
        scope.scope.source,
        scope.scope.image,
        scope.scope.connection_id,
    ):
        raise _deny()
    if operation == 'combined-request-prove':
        return ()
    if operation != 'combined-request-read':
        raise _deny()
    return native_witness_mounts(project, 'policy-reader', policy_generation=scope.policy_generation)


def bind_native_policy_reader(bound, scope, *, clock):
    """Carry already qualified public policy only to the initial owner reader."""
    from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger

    if (
        type(bound) is not BoundLedger
        or not _valid(scope)
        or bound.full_native_preparation is not None
        or bound.native_policy_reader_scope is not None
        or (bound.project, bound.cluster, bound.source, bound.image, bound.connection_id)
        != (
            scope.scope.project,
            scope.scope.cluster,
            scope.scope.source,
            scope.scope.image,
            scope.scope.connection_id,
        )
        or not clock() < scope.expires_at
    ):
        raise _deny()

    def current():
        bound.require_current()
        if not clock() < scope.expires_at:
            raise _deny()

    current()
    return replace(bound, native_policy_reader_scope=scope, require_current=current)
