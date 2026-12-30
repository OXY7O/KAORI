"""Compose the qualified native Workstation provider with protected installer ports.

No service creation, guest enrollment or secret storage on import. Installation
must supply the independently measured protected provider runtime, native
asset registry, dedicated credential lease, supervised execution and durable
provider claim. No browser-selected credential or native path is accepted.
"""

from __future__ import annotations

from scripts.devcontainer.managed_console_native_install import NativeInstallation
from scripts.devcontainer.managed_console_workstation import (
    read_workstation_public_key,
    workstation_asset_ref,
    workstation_source_ref,
)
from scripts.devcontainer.workstation_vix import VixSdk, VixUnavailable


def installed_workstation_observer(
    *, installation, read_installation, read_asset, read_lease, clock, scratch, sdk_factory=VixSdk
):
    """Fixed dispatch observation port; the installation owns all lookup inputs."""
    if type(installation) is not NativeInstallation or read_installation() != installation:
        raise VixUnavailable('Native installation not active.')

    def observe(ref, *, deadline, credential_ref, request_current):
        matches = [entry for entry in installation.entries if entry[1] == ref and entry[3] == credential_ref]
        if len(matches) != 1 or not request_current() or read_installation() != installation:
            raise VixUnavailable('Native observation scope unavailable.')
        entry = matches[0]
        asset = read_asset(ref)
        if workstation_asset_ref(asset) != ref or workstation_source_ref(asset) != entry[2]:
            raise VixUnavailable('Native mapping not current.')

        def current():
            return (
                request_current() is True
                and read_installation() == installation
                and read_asset(ref) == asset
                and clock() < deadline
            )

        def identity(asset_ref):
            if asset_ref != ref or not current():
                raise VixUnavailable('Native lease not current.')
            return read_lease(credential_ref)

        return read_workstation_public_key(
            asset=asset,
            native_asset_ref=ref,
            provider_source_ref=entry[2],
            deadline=deadline,
            clock=clock,
            read_identity=identity,
            scratch=scratch,
            sdk_factory=sdk_factory,
            request_current=current,
        )

    return observe
