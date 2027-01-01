"""Windows VMware Workstation independent source selection, read-only.

This stock adapter establishes exact topology identity, not complete forwarding.
An installed independent network owner can report the actual unknown/denied
outcomes without manufacturing an allow. Identity selection and approval are
separate from key creation, provider registration and execution.
"""

import base64
import json
import os
import re
import stat
import subprocess
from dataclasses import asdict, dataclass
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from uuid import UUID

from scripts.devcontainer.combined_linux_native_sources import EndpointPolicyObservation, SourceRefused
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority, canonical_statement
from scripts.devcontainer.combined_linux_network_owner_review import EndpointCompleteness, ForwardingEvidence
from scripts.devcontainer.combined_linux_path_policy import PeerPacket, packets_for_asset

SCRIPT = Path(__file__).with_name('combined_vmware_network_capture.ps1')
_HEX = re.compile(r'[a-f0-9]{64}')
_POWERSHELL = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'


def _deny():
    return SourceRefused('Independent VMware network source unavailable or unqualified')


def _hex(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class VMwareMember:
    asset_id: str
    address: str
    nic_sha256: str


@dataclass(frozen=True, slots=True, repr=False)
class VMwareSource:
    host_ref: str
    source_fingerprint: str
    evidence_ref: str
    members: tuple[VMwareMember, ...]
    forwarding: str = 'unknown'
    complete_enforcement: bool = False


def _members(members):
    if (
        type(members) is not tuple
        or len(members) != 3
        or any(type(m) is not VMwareMember for m in members)
        or len({m.asset_id for m in members}) != 3
        or len({m.address for m in members}) != 3
        or len({m.nic_sha256 for m in members}) != 3
        or any(
            str(UUID(m.asset_id)) != m.asset_id or str(IPv4Address(m.address)) != m.address or not _hex(m.nic_sha256)
            for m in members
        )
    ):
        raise _deny()
    return tuple(sorted(members, key=lambda m: m.asset_id))


def qualify_vmware_source(observed, *, members, implementation):
    """Interpret the fixed native observer strictly; no allow from topology."""
    try:
        members = _members(members)
        if (
            type(observed) is not dict
            or set(observed)
            != {
                'schema',
                'host_ref',
                'vmrun_sha256',
                'network',
                'adapter_ref',
                'ipv4',
                'prefix',
                'nat_service',
                'bindings',
                'assets',
                'forwarding',
                'complete_enforcement',
            }
            or observed['schema'] != 'kaori.native-vmware-network-observation.v1'
            or not all(_hex(observed[k]) for k in ('host_ref', 'vmrun_sha256', 'adapter_ref'))
            or not _hex(implementation)
            or observed['network'] != 'VMnet8'
            or observed['nat_service'] != 'running'
            or observed['forwarding'] != 'unknown'
            or observed['complete_enforcement'] is not False
            or type(observed['prefix']) is not int
            or not 8 <= observed['prefix'] <= 30
            or str(IPv4Address(observed['ipv4'])) != observed['ipv4']
            or type(observed['bindings']) is not list
            or not 0 < len(observed['bindings']) <= 128
            or any(
                type(b) is not dict
                or set(b) != {'component', 'enabled'}
                or type(b['component']) is not str
                or not b['component']
                or type(b['enabled']) is not bool
                for b in observed['bindings']
            )
            or len({b['component'] for b in observed['bindings']}) != len(observed['bindings'])
        ):
            raise _deny()
        subnet = IPv4Network((observed['ipv4'], observed['prefix']), strict=False)
        if any(IPv4Address(m.address) not in subnet or m.address == observed['ipv4'] for m in members):
            raise _deny()
        if (
            type(observed['assets']) is not list
            or len(observed['assets']) != 3
            or any(type(row) is not dict for row in observed['assets'])
            or sorted(observed['assets'], key=lambda row: row['asset_id'])
            != [dict(asset_id=m.asset_id, nic_sha256=m.nic_sha256, mode='nat', network='VMnet8') for m in members]
        ):
            raise _deny()
        observed = dict(
            observed,
            assets=sorted(observed['assets'], key=lambda row: row['asset_id']),
            bindings=sorted(observed['bindings'], key=lambda row: row['component']),
        )
        identity = dict(
            schema='kaori.native-vmware-network-source.v1',
            implementation=implementation,
            host_ref=observed['host_ref'],
            vmrun_sha256=observed['vmrun_sha256'],
            adapter_ref=observed['adapter_ref'],
            network=observed['network'],
            subnet=str(subnet),
            members=[asdict(m) for m in members],
        )
        return VMwareSource(
            observed['host_ref'],
            sha256(canonical_statement(identity)).hexdigest(),
            sha256(canonical_statement(observed)).hexdigest(),
            members,
        )
    except Exception:
        raise _deny() from None


def _protected_read(path):
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise _deny()
    for parent in path.parents:
        info = parent.lstat()
        if info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
            if not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
                raise _deny()
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid not in (0, os.geteuid())
            or info.st_mode & 0o022
            or not 0 < info.st_size <= 65536
        ):
            raise _deny()
        with os.fdopen(os.dup(fd), 'rb') as stream:
            raw = stream.read(65537)
        final = path.lstat()
        if (
            len(raw) != info.st_size
            or len(raw) > 65536
            or (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            != (final.st_dev, final.st_ino, final.st_size, final.st_mtime_ns, final.st_ctime_ns)
        ):
            raise _deny()
        return raw
    finally:
        os.close(fd)


try:
    _LOADED_PYTHON_DIGEST = sha256(Path(__file__).read_bytes()).digest()
except OSError:
    _LOADED_PYTHON_DIGEST = None


def _implementation(script, python_digest, powershell_sha256):
    return sha256(
        b'kaori-vmware-native-source-v2\0' + sha256(script).digest() + python_digest + bytes.fromhex(powershell_sha256)
    ).hexdigest()


def read_vmware_source(members, *, expected_implementation, expected_powershell_sha256):
    """Stock fixed OS read, independently selected code and interpreter first."""
    try:
        members = _members(members)
        if not _hex(expected_implementation) or not _hex(expected_powershell_sha256):
            raise _deny()
        exe = Path(_POWERSHELL)
        if exe.resolve(strict=True) != exe or not exe.is_file() or exe.is_symlink():
            raise _deny()

        def current():
            raw = _protected_read(SCRIPT)
            python_digest = sha256(_protected_read(Path(__file__))).digest()
            if (
                python_digest != _LOADED_PYTHON_DIGEST
                or sha256(exe.read_bytes()).hexdigest() != expected_powershell_sha256
                or _implementation(raw, python_digest, expected_powershell_sha256) != expected_implementation
            ):
                raise _deny()
            return raw

        raw = current()
        encoded = base64.b64encode(raw.decode('utf-8').encode('utf-16-le')).decode('ascii')
        request = canonical_statement(
            dict(assets=[dict(asset_id=m.asset_id, nic_sha256=m.nic_sha256) for m in members])
        )
        if current() != raw:
            raise _deny()
        result = subprocess.run(
            [_POWERSHELL, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=True,
        )
        if not 0 < len(result.stdout) <= 32768 or current() != raw:
            raise _deny()
        return qualify_vmware_source(
            json.loads(result.stdout.decode('utf-8-sig')), members=members, implementation=expected_implementation
        )
    except Exception:
        raise _deny() from None


def bind_vmware_policy_readers(*, selected, authority, inventory, paths, read_source, read_endpoint):
    """Independently selected source may attest incomplete policy honestly.

    Native endpoint deny remains deny; otherwise the unknown must survive.
    This adapter is not a complete enforcement reader and cannot promote allow.
    """
    try:
        if (
            type(selected) is not VMwareSource
            or type(authority) is not NetworkPolicyAuthority
            or authority.source_fingerprint != selected.source_fingerprint
            or selected.forwarding != 'unknown'
            or selected.complete_enforcement is not False
            or set(inventory) != {m.asset_id for m in selected.members}
            or any(inventory[m.asset_id]['address'] != m.address for m in selected.members)
        ):
            raise _deny()
        authority.public_payload()

        def current():
            value = read_source()
            if type(value) is not VMwareSource or value != selected:
                raise _deny()
            return value

        def complete(asset):
            current()
            observed = read_endpoint(asset)
            if type(observed) is not EndpointPolicyObservation or observed.binding.asset_id != asset:
                raise _deny()
            if tuple(c.packet for c in observed.path_candidates) != packets_for_asset(inventory, paths, asset):
                raise _deny()
            ref = sha256(
                canonical_statement(
                    dict(
                        schema='kaori.native-vmware-incomplete-enforcement.v1',
                        source=selected.evidence_ref,
                        endpoint=observed.evidence_ref,
                        complete=False,
                    )
                )
            ).hexdigest()
            current()
            return EndpointCompleteness(
                authority,
                asset,
                sha256(canonical_statement(asdict(observed))).hexdigest(),
                ref,
                tuple((c.packet, 'denied' if c.candidate == 'denied' else 'unknown') for c in observed.path_candidates),
            )

        def forwarding(packet):
            current()
            if type(packet) is not PeerPacket or packet not in packets_for_asset(inventory, paths, packet.source_asset):
                raise _deny()
            return ForwardingEvidence(authority, packet, 'unknown', selected.evidence_ref)

        current()
        return complete, forwarding
    except Exception:
        raise _deny() from None
