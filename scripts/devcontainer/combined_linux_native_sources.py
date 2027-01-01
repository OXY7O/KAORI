"""Read-only local Linux source adapters for separately admitted provider roles.

A native deployment owner binds the actual machine and immutable implementation
before use. These are narrow observations, not a registration, signer, remote
transport, or permission to execute. Endpoint firewall policy is deliberately
not a prospective end-to-end path decision: an independent network owner must
also establish the external forwarding policy for each exact path.
"""

from __future__ import annotations

import json
import os
import re
import selectors
import stat
import subprocess
import time
from dataclasses import asdict, dataclass
from functools import wraps
from hashlib import sha256
from ipaddress import IPv4Address
from pathlib import Path
from threading import Lock

from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, PeerPacket, classify_ipv4_path

PURPOSES = frozenset({'dns_resolution', 'network_path_policy', 'privileged_identity', 'independent_clock_reference'})
_DIGEST = re.compile(r'[a-f0-9]{64}')
_NAME = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_PRINCIPAL = re.compile(r'[a-z_][a-z0-9_-]{0,31}')
_MAX_OUTPUT = 262144


class SourceRefused(ValueError):
    """No current native observation can be derived."""


def _deny():
    return SourceRefused('Independent native source unavailable or unqualified')


def _digest(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def _read_regular(path: Path, limit: int, *, owners: tuple[int, ...] = (0,)) -> bytes:
    # Open the exact resolved, approved source; never follow a changed leaf.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid not in owners or info.st_mode & 0o022:
                raise _deny()
            raw = os.read(fd, limit + 1)
            after = os.fstat(fd)
            if (
                len(raw) != info.st_size
                or len(raw) > limit
                or (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                != (
                    after.st_ino,
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                )
            ):
                raise _deny()
            return raw
        finally:
            os.close(fd)
    except OSError:
        raise _deny() from None


def _machine_fingerprint() -> str:
    raw = _read_regular(Path('/etc/machine-id'), 128).strip()
    if re.fullmatch(rb'[a-f0-9]{32}', raw) is None:
        raise _deny()
    return _digest(b'kaori-native-machine-v1\0' + raw)


# The installed owner also pins the immutable source/role image. Cache the
# bounded implementation read at import and refuse any later file drift.
_IMPLEMENTATION_FILE = Path(__file__).resolve(strict=True)
_IMPLEMENTATION_OWNER = _IMPLEMENTATION_FILE.stat().st_uid
_IMPLEMENTATION_NAMES = (
    'combined_linux_native_sources.py',
    'combined_linux_path_policy.py',
    'combined_linux_read_transport.py',
    'combined_linux_endpoint_launcher.py',
    'combined_linux_binding_capture.py',
    'combined_linux_endpoint_credentials.py',
)


def _implementation_digest():
    hashes = {}
    for name in _IMPLEMENTATION_NAMES:
        path = _IMPLEMENTATION_FILE.parent / name
        if path.resolve(strict=True) != path:
            raise _deny()
        hashes[name] = _digest(_read_regular(path, 2 * 1024 * 1024, owners=(_IMPLEMENTATION_OWNER,)))
    return _digest(
        b'kaori-native-implementation-v2\0' + json.dumps(hashes, sort_keys=True, separators=(',', ':')).encode()
    )


_LOADED_IMPLEMENTATION = _implementation_digest()


def _implementation_fingerprint() -> str:
    if _implementation_digest() != _LOADED_IMPLEMENTATION:
        raise _deny()
    return _LOADED_IMPLEMENTATION


@dataclass(frozen=True, slots=True, repr=False)
class LocalSourceBinding:
    purpose: str
    asset_id: str
    machine_fingerprint: str
    implementation_fingerprint: str
    resolver_fingerprint: str | None = None
    principal: str | None = None
    uid: int | None = None
    network_namespace_ref: str | None = None


def qualify_binding_shape(binding: LocalSourceBinding, purpose: str) -> None:
    if (
        type(binding) is not LocalSourceBinding
        or purpose not in PURPOSES
        or binding.purpose != purpose
        or type(binding.asset_id) is not str
        or re.fullmatch(r'[A-Za-z0-9_-]{1,96}', binding.asset_id) is None
        or any(
            type(x) is not str or _DIGEST.fullmatch(x) is None
            for x in (binding.machine_fingerprint, binding.implementation_fingerprint)
        )
    ):
        raise _deny()
    if purpose == 'dns_resolution':
        if type(binding.resolver_fingerprint) is not str or _DIGEST.fullmatch(binding.resolver_fingerprint) is None:
            raise _deny()
    elif binding.resolver_fingerprint is not None:
        raise _deny()
    if purpose == 'privileged_identity':
        if (
            type(binding.principal) is not str
            or _PRINCIPAL.fullmatch(binding.principal) is None
            or type(binding.uid) is not int
            or not 0 <= binding.uid < 2**31
        ):
            raise _deny()
    elif binding.principal is not None or binding.uid is not None:
        raise _deny()
    if purpose == 'network_path_policy':
        if type(binding.network_namespace_ref) is not str or _DIGEST.fullmatch(binding.network_namespace_ref) is None:
            raise _deny()
    elif binding.network_namespace_ref is not None:
        raise _deny()


def _network_namespace_fingerprint() -> str:
    info = Path('/proc/self/ns/net').stat()
    return _digest(f'kaori-native-netns-v1:{info.st_dev}:{info.st_ino}'.encode())


def qualify_local_binding(binding: LocalSourceBinding, purpose: str) -> None:
    qualify_binding_shape(binding, purpose)
    if (
        _machine_fingerprint() != binding.machine_fingerprint
        or _implementation_fingerprint() != binding.implementation_fingerprint
        or purpose == 'network_path_policy'
        and _network_namespace_fingerprint() != binding.network_namespace_ref
    ):
        raise _deny()


def capture_local_binding(purpose, asset_id, *, expected_implementation, principal=None, uid=None):
    """Read public binding from an exact independently selected native installation.

    The protected installer must authenticate the source host and supply its
    selected asset, role and implementation digest. No key, grant, endpoint
    listener, command execution, or network path decision is created here.
    """
    try:
        if (
            purpose not in PURPOSES
            or type(expected_implementation) is not str
            or _DIGEST.fullmatch(expected_implementation) is None
            or _implementation_fingerprint() != expected_implementation
            or (purpose == 'independent_clock_reference') != (asset_id == 'reference')
            or (purpose != 'privileged_identity' and (principal is not None or uid is not None))
        ):
            raise _deny()
        machine = _machine_fingerprint()
        extra = {}
        if purpose == 'dns_resolution':
            extra['resolver_fingerprint'] = resolver_policy_fingerprint()
        elif purpose == 'network_path_policy':
            extra['network_namespace_ref'] = _network_namespace_fingerprint()
        elif purpose == 'privileged_identity':
            extra.update(principal=principal, uid=uid)
        binding = LocalSourceBinding(purpose, asset_id, machine, expected_implementation, **extra)
        qualify_local_binding(binding, purpose)
        if purpose == 'dns_resolution' and resolver_policy_fingerprint() != binding.resolver_fingerprint:
            raise _deny()
        if purpose == 'privileged_identity' and observe_privilege_policy(binding, principal, uid).state != 'eligible':
            raise _deny()
        if purpose == 'independent_clock_reference':
            observe_reference_clock(binding)  # A real synchronized independent source, not worker time.
        qualify_local_binding(binding, purpose)
        return binding
    except Exception:
        raise _deny() from None


def _command(argv: tuple[str, ...]) -> tuple[int, bytes]:
    """Fixed callers only: bounded output, no shell, no target command execution."""
    proc = None
    try:
        deadline = time.monotonic() + 4
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'},
        )
        data = bytearray()
        with selectors.DefaultSelector() as selected:
            selected.register(proc.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selected.select(remaining):
                    raise _deny()
                block = os.read(proc.stdout.fileno(), min(8192, _MAX_OUTPUT + 1 - len(data)))
                if not block:
                    break
                data.extend(block)
                if len(data) > _MAX_OUTPUT:
                    raise _deny()
        return proc.wait(timeout=max(0.01, deadline - time.monotonic())), bytes(data)
    except (OSError, subprocess.TimeoutExpired):
        raise _deny() from None
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()


def _resolver_owner(resolver: Path) -> tuple[int, ...]:
    if resolver.parent != Path('/run/systemd/resolve'):
        return (0,)
    # systemd-resolved owns its generated resolver files. Obtain the
    # service account from the local, root-controlled account database.
    accounts = [
        line.split(':')
        for line in _read_regular(Path('/etc/passwd'), 65536).decode('utf-8').splitlines()
        if line.startswith('systemd-resolve:')
    ]
    if len(accounts) != 1 or len(accounts[0]) != 7 or not accounts[0][2].isdigit():
        raise _deny()
    uid = int(accounts[0][2])
    if not 0 < uid < 2**31:
        raise _deny()
    return (0, uid)


def _read_nsswitch_policy(origin: Path, authselect_target: Path) -> bytes:
    """Read the regular NSS configuration or the exact root-owned authselect link.

    CentOS/RHEL installs /etc/nsswitch.conf as a symlink to the supported
    authselect leaf. Never follow arbitrary or user-controlled symlinks.
    """
    try:

        def locate():
            link = origin.lstat()
            if link.st_uid != 0:
                raise _deny()
            if stat.S_ISLNK(link.st_mode):
                literal = os.readlink(origin)
                if literal not in (str(authselect_target), str(authselect_target.relative_to(origin.parent))) or (
                    origin.resolve(strict=True) != authselect_target
                ):
                    raise _deny()
                target = authselect_target
            elif stat.S_ISREG(link.st_mode) and origin.resolve(strict=True) == origin:
                target = origin
            else:
                raise _deny()
            for parent in {origin.parent, origin.parent.parent, target.parent, target.parent.parent}:
                info = parent.lstat()
                if (
                    not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != 0
                    or info.st_mode & 0o022
                    or parent.resolve(strict=True) != parent
                ):
                    raise _deny()
            info = target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise _deny()
            return target, (
                link.st_dev,
                link.st_ino,
                link.st_ctime_ns,
                info.st_dev,
                info.st_ino,
                info.st_size,
                info.st_mtime_ns,
                info.st_ctime_ns,
            )

        target, identity = locate()
        raw = _read_regular(target, 16384)
        if locate() != (target, identity):
            raise _deny()
        return raw
    except (OSError, ValueError):
        raise _deny() from None


def resolver_policy_fingerprint() -> str:
    """Native effective resolver configuration, not the separately signed DNS policy."""
    try:
        origin = Path('/etc/resolv.conf')
        resolver = origin.resolve(strict=True)
        if resolver not in (
            Path('/etc/resolv.conf'),
            Path('/run/systemd/resolve/stub-resolv.conf'),
            Path('/run/systemd/resolve/resolv.conf'),
            Path('/run/NetworkManager/resolv.conf'),
        ):
            raise _deny()
        owners = _resolver_owner(resolver)
        for parent in resolver.parents:
            info = parent.lstat()
            allowed = owners if parent == resolver.parent else (0,)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid not in allowed or info.st_mode & 0o022:
                raise _deny()
        raw = _read_regular(resolver, 16384, owners=owners)
        nss = _read_nsswitch_policy(Path('/etc/nsswitch.conf'), Path('/etc/authselect/nsswitch.conf'))
        hosts = _read_regular(Path('/etc/hosts'), 65536)
        if origin.resolve(strict=True) != resolver or _resolver_owner(resolver) != owners:
            raise _deny()
        return _digest(b'kaori-native-resolver-v1\0' + raw + b'\0' + nss + b'\0' + hosts)
    except (OSError, UnicodeError):
        raise _deny() from None


def dns_answers(raw: bytes) -> tuple[str, ...]:
    try:
        addresses = set()
        for line in raw.decode('ascii').splitlines():
            fields = line.split()
            if len(fields) not in (2, 3) or fields[1] not in ('STREAM', 'DGRAM', 'RAW'):
                raise _deny()
            address = IPv4Address(fields[0])
            if str(address) != fields[0] or address.is_unspecified or address.is_multicast or address.is_loopback:
                raise _deny()
            addresses.add(str(address))
        if not 1 <= len(addresses) <= 16:
            raise _deny()
        return tuple(sorted(addresses))
    except (ValueError, UnicodeError):
        raise _deny() from None


@dataclass(frozen=True, slots=True)
class DnsObservation:
    binding: LocalSourceBinding
    name: str
    state: str
    answers: tuple[str, ...]
    evidence_ref: str


def observe_dns(binding: LocalSourceBinding, name: str, *, admitted_resolver_ref: str) -> DnsObservation:
    """Per-host native NSS resolution. The caller supplies the admitted DNS name."""
    qualify_local_binding(binding, 'dns_resolution')
    if type(name) is not str or len(name) > 253 or _NAME.fullmatch(name) is None:
        raise _deny()
    policy = resolver_policy_fingerprint()
    if policy != admitted_resolver_ref or policy != binding.resolver_fingerprint:
        raise _deny()
    code, raw = _command(('/usr/bin/getent', 'ahostsv4', name))
    if resolver_policy_fingerprint() != policy:
        raise _deny()
    qualify_local_binding(binding, 'dns_resolution')
    evidence_ref = _digest(policy.encode() + b'\0' + name.encode() + b'\0' + str(code).encode() + b'\0' + raw)
    if code != 0:
        return DnsObservation(binding, name, 'unknown', (), evidence_ref)
    return DnsObservation(binding, name, 'resolved', dns_answers(raw), evidence_ref)


def endpoint_policy(raw: bytes) -> tuple[str, str]:
    """Only a complete, trivial IPv4/inet base-chain policy is interpretable."""
    try:
        data = json.loads(raw)
        rows = data['nftables']
        if type(data) is not dict or set(data) != {'nftables'} or type(rows) is not list:
            raise _deny()
        hooks: dict[str, str] = {}
        tables: set[tuple[str, str]] = set()
        for row in rows:
            if type(row) is not dict or len(row) != 1:
                raise _deny()
            kind, item = next(iter(row.items()))
            if type(item) is not dict:
                raise _deny()
            if kind == 'metainfo':
                continue
            if kind == 'table' and item.get('family') in ('ip', 'inet'):
                tables.add((item['family'], item['name']))
                continue
            if kind != 'chain' or item.get('family') not in ('ip', 'inet'):
                return 'unknown', 'unknown'
            if (item.get('family'), item.get('table')) not in tables:
                raise _deny()
            hook = item.get('hook')
            if (
                hook not in ('input', 'output')
                or hook in hooks
                or item.get('type') != 'filter'
                or item.get('policy') not in ('accept', 'drop')
                or 'dev' in item
                or 'devices' in item
            ):
                return 'unknown', 'unknown'
            hooks[hook] = 'allowed' if item['policy'] == 'accept' else 'denied'
        if len(tables) != 1 or set(hooks) != {'input', 'output'}:
            return 'unknown', 'unknown'
        return hooks['input'], hooks['output']
    except (ValueError, KeyError, TypeError):
        raise _deny() from None


@dataclass(frozen=True, slots=True)
class EndpointPolicyObservation:
    binding: LocalSourceBinding
    ingress: str
    egress: str
    evidence_ref: str
    # Exact native nft parser result, NOT complete endpoint policy or a
    # transferable allow. A separate admitted complete-policy authority is
    # required to qualify an allowed candidate.
    candidate_ingress: str | None = None
    candidate_egress: str | None = None
    path_candidates: tuple[NativePathCandidate, ...] = ()


def observe_endpoint_policy(
    binding: LocalSourceBinding, paths: tuple[PeerPacket, ...] = ()
) -> EndpointPolicyObservation:
    qualify_local_binding(binding, 'network_path_policy')
    if (
        type(paths) is not tuple
        or len(paths) > 10
        or len(set(paths)) != len(paths)
        or any(
            type(p) is not PeerPacket
            or p.qualify() != p
            or binding.asset_id not in (p.source_asset, p.destination_asset)
            for p in paths
        )
    ):
        raise _deny()
    code, raw = _command(('/usr/sbin/nft', '-j', 'list', 'ruleset'))
    qualify_local_binding(binding, 'network_path_policy')
    candidates = ('unknown', 'unknown') if code else endpoint_policy(raw)
    # An nft ACCEPT alone cannot certify all local enforcement layers. Keep
    # the exact native candidate separate from the fail-closed policy state.
    states = tuple('unknown' if x == 'allowed' else x for x in candidates)
    path_rows = tuple(
        NativePathCandidate(
            p,
            'unknown'
            if code
            else classify_ipv4_path(
                raw,
                p.source_address,
                p.destination_address,
                p.protocol,
                p.port,
                'egress' if p.source_asset == binding.asset_id else 'ingress',
            ),
        )
        for p in paths
    )
    evidence = _digest(str(code).encode() + b'\0' + raw)
    if paths:
        evidence = _digest(
            evidence.encode()
            + b'\0'
            + json.dumps([asdict(p) for p in paths], sort_keys=True, separators=(',', ':')).encode()
        )
    qualify_local_binding(binding, 'network_path_policy')
    return EndpointPolicyObservation(binding, *states, evidence, *candidates, path_rows)


def privilege_metadata(passwd: bytes, policy: bytes, *, principal: str, expected_uid: int) -> str:
    """Interpret only exact native unrestricted noninteractive default-root grants."""
    try:
        if type(principal) is not str or _PRINCIPAL.fullmatch(principal) is None or type(expected_uid) is not int:
            raise _deny()
        fields = passwd.decode('utf-8').strip().split(':')
        if len(fields) != 7 or fields[0] != principal or int(fields[2]) != expected_uid:
            return 'unknown'
        lines = policy.decode('utf-8').splitlines()
        headers = [
            i
            for i, line in enumerate(lines)
            if line.startswith(f'User {principal} may run the following commands on ') and line.endswith(':')
        ]
        if len(headers) != 1:
            return 'unknown'
        # sudoers applies matching entries in order, last match wins.
        # Kubespray's default-root transition does not specify a runas group;
        # exact ALL and explicit root runas forms cover it. Permit the observed conventional
        # broad password rule followed by the exact broad NOPASSWD override.
        # Any other, conditional, negative or reordered rule remains Unknown.
        rules = tuple(line.strip() for line in lines[headers[0] + 1 :] if line.strip())
        positive = ('(ALL : ALL) NOPASSWD: ALL', '(ALL) NOPASSWD: ALL', '(root) NOPASSWD: ALL')
        if rules not in {(grant,) for grant in positive} | {
            (password, grant) for password in ('(ALL : ALL) ALL', '(ALL) ALL') for grant in positive
        }:
            return 'unknown'
        # A requiretty/authentication override or complex defaults is not
        # understood by this deliberately narrow adapter.
        prefix = [line.strip() for line in lines[: headers[0]] if line.strip()]
        if prefix and not prefix[0].startswith(f'Matching Defaults entries for {principal} on '):
            return 'unknown'
        defaults = ','.join(prefix[1:]).split(',') if prefix else []
        permitted = {
            'env_reset',
            'mail_badpass',
            'use_pty',
            '!visiblepw',
            'always_set_home',
            'match_group_by_gid',
            'always_query_group_plugin',
        }
        # Only the observed standard RHEL locale/terminal variables. An
        # unrecognized preservation rule (e.g. LD_PRELOAD), custom run-as
        # default or authentication override remains Unknown.
        rhel_env = set(
            'COLORS DISPLAY HOSTNAME HISTSIZE KDEDIR LS_COLORS MAIL PS1 PS2 QTDIR USERNAME LANG '
            'LC_ADDRESS LC_CTYPE LC_COLLATE LC_IDENTIFICATION LC_MEASUREMENT LC_MESSAGES '
            'LC_MONETARY LC_NAME LC_NUMERIC LC_PAPER LC_TELEPHONE LC_TIME LC_ALL LANGUAGE '
            'LINGUAS _XKB_CHARSET XAUTHORITY'.split()
        )
        for item in defaults:
            item = item.strip()
            # sudo -l emits literal colons as escaped separators in
            # secure_path. Only that exact escape is accepted; never accept
            # arbitrary escapes, command-specific defaults or runas overrides.
            if (
                item in permitted
                or re.fullmatch(r'secure_path=[A-Za-z0-9_/:.-]+', item.replace(r'\:', ':')) is not None
            ):
                continue
            keep = re.fullmatch(r'env_keep(?:\+)?="([A-Z_][A-Z0-9_]*(?: [A-Z_][A-Z0-9_]*)*)"', item)
            if keep is not None and set(keep.group(1).split()) <= rhel_env:
                continue
            return 'unknown'
        return 'eligible'
    except (ValueError, UnicodeError):
        return 'unknown'


@dataclass(frozen=True, slots=True)
class PrivilegeObservation:
    binding: LocalSourceBinding
    state: str
    evidence_ref: str


def observe_privilege_policy(binding: LocalSourceBinding, principal: str, expected_uid: int) -> PrivilegeObservation:
    """Read sudo policy listing only; never run a command as the target principal."""
    qualify_local_binding(binding, 'privileged_identity')
    if principal != binding.principal or expected_uid != binding.uid:
        raise _deny()
    code, account = _command(('/usr/bin/getent', 'passwd', principal))
    if code != 0:
        raise _deny()
    # Existing independently admitted policy-reader access is necessary.
    # -l is a list operation, -n prohibits an interactive credential prompt;
    # no command argument follows the username.
    query = ('/usr/bin/sudo', '-n', '-l', '-U', principal)
    code, policy = _command(query)
    if _command(('/usr/bin/getent', 'passwd', principal)) != (0, account) or _command(query) != (code, policy):
        raise _deny()
    qualify_local_binding(binding, 'privileged_identity')
    state = 'unknown' if code else privilege_metadata(account, policy, principal=principal, expected_uid=expected_uid)
    return PrivilegeObservation(binding, state, _digest(account + b'\0' + str(code).encode() + b'\0' + policy))


def clock_sample(before: bytes, after: bytes, *, epoch_ms: int, elapsed_ms: int) -> int:
    if (
        before.strip() != b'yes'
        or after.strip() != b'yes'
        or type(epoch_ms) is not int
        or epoch_ms < 0
        or type(elapsed_ms) is not int
        or not 0 <= elapsed_ms <= 5000
    ):
        raise _deny()
    return epoch_ms


def observe_reference_clock(binding: LocalSourceBinding) -> int:
    """Real synchronized reference source; the owner brackets each actual capture."""
    qualify_local_binding(binding, 'independent_clock_reference')
    start = time.monotonic_ns()
    code, before = _command(('/usr/bin/timedatectl', 'show', '--property=NTPSynchronized', '--value'))
    epoch_ms = time.time_ns() // 1_000_000
    other, after = _command(('/usr/bin/timedatectl', 'show', '--property=NTPSynchronized', '--value'))
    elapsed_ms = (time.monotonic_ns() - start) // 1_000_000
    qualify_local_binding(binding, 'independent_clock_reference')
    if code or other:
        raise _deny()
    return clock_sample(before, after, epoch_ms=epoch_ms, elapsed_ms=elapsed_ms)


@dataclass(frozen=True, slots=True)
class ExternalPathObservation:
    """One exact prospective path from an independently admitted network owner."""

    path: tuple[str, str, str, str, int]
    state: str
    evidence_ref: str


def qualify_path(
    source: EndpointPolicyObservation,
    destination: EndpointPolicyObservation,
    external: ExternalPathObservation | None,
    path: tuple[str, str, str, str, int],
) -> tuple[str, str]:
    """Never equate endpoint ACCEPT, socket state or absent firewall to path authority."""
    states = {'allowed', 'denied', 'unknown'}
    if (
        type(path) is not tuple
        or len(path) != 5
        or type(source) is not EndpointPolicyObservation
        or type(destination) is not EndpointPolicyObservation
        or source.binding.asset_id != path[1]
        or destination.binding.asset_id != path[2]
        or source.binding.machine_fingerprint == destination.binding.machine_fingerprint
        or any(x not in states for x in (source.ingress, source.egress, destination.ingress, destination.egress))
        or any(
            type(x) is not str or _DIGEST.fullmatch(x) is None for x in (source.evidence_ref, destination.evidence_ref)
        )
        or external is not None
        and (
            type(external) is not ExternalPathObservation
            or external.path != path
            or external.state not in states
            or type(external.evidence_ref) is not str
            or _DIGEST.fullmatch(external.evidence_ref) is None
        )
    ):
        raise _deny()
    qualify_binding_shape(source.binding, 'network_path_policy')
    qualify_binding_shape(destination.binding, 'network_path_policy')
    if source.path_candidates or destination.path_candidates:

        def exact(observed):
            values = [v.qualify() for v in observed.path_candidates if v.packet.key() == path]
            if len(values) != 1:
                raise _deny()
            return values[0]

        src, dst = exact(source), exact(destination)
        if src.packet != dst.packet:
            raise _deny()

        def state(value):
            return value.qualified or ('denied' if value.candidate == 'denied' else 'unknown')

        effective = (state(src), state(dst), external.state if external else 'unknown')
    else:
        effective = (source.egress, destination.ingress, external.state if external else 'unknown')
    state = 'denied' if 'denied' in effective else 'allowed' if all(x == 'allowed' for x in effective) else 'unknown'
    refs = (source.evidence_ref, destination.evidence_ref, external.evidence_ref if external else 'unavailable')
    return state, _digest(
        ('native-path-v1\0' + json.dumps(path, separators=(',', ':')) + '\0' + '\0'.join(refs)).encode()
    )


def _capture_locked(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        if not self._lock.acquire(blocking=False):
            raise _deny()
        try:
            return method(self, *args, **kwargs)
        finally:
            self._lock.release()

    return call


class ReferenceClockCapture:
    """Single-use owner-side reference capture around actual per-host observations.

    Only the separately admitted provider adapter invokes begin/end at its
    native observation boundary. No caller-supplied epoch or worker clock.
    """

    def __init__(self, binding: LocalSourceBinding, assets: tuple[str, ...], *, remote_cohort=None):
        if (
            type(assets) is not tuple
            or len(assets) != 3
            or len(set(assets)) != 3
            or any(type(x) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,96}', x) is None for x in assets)
        ):
            raise _deny()
        if remote_cohort is not None:
            from scripts.devcontainer.combined_linux_read_ports import BoundReadCohort

            if type(remote_cohort) is not BoundReadCohort or remote_cohort.binding('reference') != binding:
                raise _deny()
        self._remote_cohort = remote_cohort
        self._lock = Lock()
        self._binding = binding
        self._assets = frozenset(assets)
        self._started: dict[str, int] = {}
        self._finished: dict[str, int] = {}
        self._invalid = False
        self._consumed = False
        self._capture_ref: str | None = None
        self._not_before_ms: int | None = None

    def _sample(self):
        if self._remote_cohort is not None:
            if self._remote_cohort.binding('reference') != self._binding:
                raise _deny()
            return self._remote_cohort.clock()
        return observe_reference_clock(self._binding)

    def matches(self, binding: LocalSourceBinding, assets: tuple[str, ...]) -> bool:
        return self._binding == binding and self._assets == frozenset(assets)

    @_capture_locked
    def arm(self, binding: LocalSourceBinding, assets: tuple[str, ...], capture_ref: str, not_before_ms: int) -> None:
        if self._invalid or self._capture_ref is not None or self._started or not self.matches(binding, assets):
            raise _deny()
        if type(capture_ref) is not str or _DIGEST.fullmatch(capture_ref) is None or type(not_before_ms) is not int:
            raise _deny()
        self._capture_ref = capture_ref
        self._not_before_ms = not_before_ms

    @_capture_locked
    def begin(self, asset: str) -> None:
        if (
            self._invalid
            or self._consumed
            or self._capture_ref is None
            or asset not in self._assets
            or asset in self._started
        ):
            raise _deny()
        try:
            sampled = self._sample()
            if sampled < self._not_before_ms:
                raise _deny()
            self._started[asset] = sampled
        except Exception:
            self._invalid = True
            raise _deny() from None

    @_capture_locked
    def end(self, asset: str) -> None:
        if self._invalid or self._consumed or asset not in self._started or asset in self._finished:
            raise _deny()
        try:
            end = self._sample()
            if not 0 <= end - self._started[asset] <= 5000:
                raise _deny()
            self._finished[asset] = end
        except Exception:
            self._invalid = True
            raise _deny() from None

    @_capture_locked
    def rows(self, capture_ref: str) -> dict:
        if (
            self._invalid
            or self._consumed
            or self._capture_ref is None
            or capture_ref != self._capture_ref
            or set(self._finished) != self._assets
        ):
            raise _deny()
        self._consumed = True
        return {
            'reference_synchronized': True,
            'windows': [
                {'asset_id': asset, 'before_epoch_ms': self._started[asset], 'after_epoch_ms': self._finished[asset]}
                for asset in sorted(self._assets)
            ],
        }

    @_capture_locked
    def close(self) -> None:
        # No background work to terminate; an incomplete observation cannot
        # subsequently be consumed, and neither sampling nor closure retries.
        self._invalid = True
