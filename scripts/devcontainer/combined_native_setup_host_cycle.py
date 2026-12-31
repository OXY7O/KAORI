"""Protected owner transaction sequence for one approved native setup generation.

A prepared and independently approved catalog and package are prerequisites,
not a new approval or signing route. Each exact stock Docker phase requalifies
native pins and public evidence. The installer owns only the independently
planned public directories and role mount configuration. No automatic retry,
remote host access, worker admission, or cluster mutation.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, fields

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer.combined_native_setup_launch import canonical, validate_native_setup_request
from scripts.devcontainer.fresh_native_custody_exchange import _time


def _deny():
    return ValueError('Protected native setup cycle incomplete; preserve current generation and reconcile')


@dataclass(frozen=True, slots=True, repr=False)
class ProtectedNativeSetupCyclePorts:
    """Existing owner service's narrow protected mount installers and readbacks."""

    host: host.ProtectedNativeSetupHostPorts
    prepare_public_directories: Callable
    install_public_role_mounts: Callable
    clock: Callable


def install_approved_native_setup(request, *, checkout, ports):
    """Publish, independently read, install role mounts, activate and select once.

    A refusal stops at its exact phase. An uncertain operation is retained for
    the independent owner to reconcile; no restarting, fallback or rollback
    is attempted. The result describes installed setup only, never readiness
    for Full Preflight or execution.
    """
    try:
        if (
            type(ports) is not ProtectedNativeSetupCyclePorts
            or type(ports.host) is not host.ProtectedNativeSetupHostPorts
            or not all(callable(getattr(ports.host, f.name)) for f in fields(ports.host))
            or not all(
                callable(p) for p in (ports.prepare_public_directories, ports.install_public_role_mounts, ports.clock)
            )
            or type(request) is not dict
            or request.get('phase') != 'publish-package'
        ):
            raise _deny()
        approved = json.loads(canonical(request))
        validate_native_setup_request(approved)
        scope = approved['scope']
        state = host._require_host_context(scope, checkout)

        def current():
            host._locks(state)
            if canonical(request) != canonical(approved) or not _time(approved['issued_at']) <= ports.clock() < _time(
                approved['expires_at']
            ):
                raise _deny()
            host.require_current_context(approved, ports.host)

        def phase_request(phase):
            return dict(
                approved, phase=phase, package_wire=approved['package_wire'] if phase == 'publish-package' else None
            )

        def run(phase):
            current()
            exact = phase_request(phase)
            result = host.launch_native_setup_phase(exact, checkout=checkout, ports=ports.host)
            result = host.qualify_native_setup_result(exact, result)
            current()
            return result

        # Only the two digest-derived writer targets are prepared. The
        # source identity, owner journal and active CAS directory must already
        # be independently prepared by the protected owner.
        current()
        writer = validate_native_setup_request(approved)[-1]
        status_writer = validate_native_setup_request(phase_request('publish-status'))[-1]
        ports.prepare_public_directories((writer, status_writer))
        current()
        published = run('publish-package')
        observed = run('read-package')
        counts = (published['registered_count'], published['unavailable_count'])

        def same(result):
            if (result['registered_count'], result['unavailable_count']) != counts:
                raise _deny()

        same(observed)
        planned = host._roles(observed['roles'], scope)
        current()
        # Never supply a generic service/command; the read-package phase
        # returned the exact independently requalified public role topology.
        ports.install_public_role_mounts(json.loads(canonical(planned)))
        current()
        if host._roles(ports.host.read_role_mounts(), scope) != planned:
            raise _deny()
        same(run('publish-status'))
        same(run('activate-package'))
        same(run('select-package'))
        result = run('read-installed-package')
        same(result)
        if host._roles(ports.host.read_role_mounts(), scope) != planned:
            raise _deny()
        current()
        host._require_host_context(scope, checkout)
        return result
    except Exception:
        raise _deny() from None
