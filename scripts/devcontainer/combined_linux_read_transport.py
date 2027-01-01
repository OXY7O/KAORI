"""Narrow owner-admitted internal mTLS native observation transport.

One purpose, binding, scope and peer pair per endpoint. No shell or remote
execution port. Installer must independently admit the scope and certificate
pins, and preserve the private claim directory. Stock activation is not wired.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import ssl
import stat
import struct
import time
from dataclasses import asdict, dataclass
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from scripts.devcontainer import combined_linux_native_sources as source
from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, PeerPacket

LIMIT = 16384
WINDOW_MS = 15000
SCHEMA = 'kaori.linux-native-read.v1'


class ReadRefused(ValueError):
    """Readback refused; no native mutation or execution authority."""


def _deny():
    return ReadRefused('Native readback refused')


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def spki_pin(der):
    try:
        if type(der) is not bytes or not 0 < len(der) <= LIMIT:
            raise _deny()
        return _digest(
            x509.load_der_x509_certificate(der)
            .public_key()
            .public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        )
    except Exception:
        raise _deny() from None


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode()


def _hex(value):
    return type(value) is str and re.fullmatch('[a-f0-9]{64}', value) is not None


@dataclass(frozen=True, slots=True)
class ReadAdmission:
    scope: str
    binding: source.LocalSourceBinding
    client_pin: str
    server_pin: str
    client_spki: str
    server_spki: str
    expires_ms: int
    dns_names: tuple[str, ...] = ()
    # Owner-signed selected deployment and transport cohort admission only.
    # This binds an EXISTING local policy-list reader, not a sudo grant.
    policy_reader_uid: int | None = None
    network_paths: tuple[PeerPacket, ...] = ()

    def qualify(self):
        source.qualify_binding_shape(self.binding, self.binding.purpose)
        if (
            not all(_hex(v) for v in (self.scope, self.client_pin, self.server_pin, self.client_spki, self.server_spki))
            or self.client_pin == self.server_pin
            or self.client_spki == self.server_spki
            or type(self.expires_ms) is not int
            or not _now() < self.expires_ms <= _now() + 600000
            or type(self.dns_names) is not tuple
            or len(self.dns_names) > 24
            or len(set(self.dns_names)) != len(self.dns_names)
            or any(
                type(name) is not str or len(name) > 253 or source._NAME.fullmatch(name) is None
                for name in self.dns_names
            )
            or bool(self.dns_names) != (self.binding.purpose == 'dns_resolution')
            or type(self.network_paths) is not tuple
            or len(self.network_paths) > 10
            or (bool(self.network_paths) and self.binding.purpose != 'network_path_policy')
            or any(
                type(p) is not PeerPacket
                or p.qualify() != p
                or self.binding.asset_id not in (p.source_asset, p.destination_asset)
                for p in self.network_paths
            )
            or len({p.key() for p in self.network_paths}) != len(self.network_paths)
            or (
                self.policy_reader_uid is not None
                and (
                    self.binding.purpose != 'privileged_identity'
                    or type(self.policy_reader_uid) is not int
                    or not 0 <= self.policy_reader_uid < 2**31
                )
            )
        ):
            raise _deny()


def _now():
    return time.time_ns() // 1_000_000


def make_request(admission, query):
    admission.qualify()
    now = _now()
    expiry = min(now + WINDOW_MS, admission.expires_ms)
    return {
        'schema': SCHEMA,
        'scope': admission.scope,
        'binding': asdict(admission.binding),
        'query': query,
        'nonce': secrets.token_hex(32),
        'issued_ms': now,
        'expires_ms': expiry,
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _request(value, admission):
    if type(value) is not dict:
        raise _deny()
    issued, expiry = value.get('issued_ms'), value.get('expires_ms')
    query = value.get('query')
    if (
        set(value)
        != {
            'schema',
            'scope',
            'binding',
            'query',
            'nonce',
            'issued_ms',
            'expires_ms',
            'execution_authorized',
            'mutation_authorized',
        }
        or value['schema'] != SCHEMA
        or value['scope'] != admission.scope
        or _canonical(value['binding']) != _canonical(asdict(admission.binding))
        or not _hex(value['nonce'])
        or type(issued) is not int
        or type(expiry) is not int
        or not issued < expiry <= min(issued + WINDOW_MS, admission.expires_ms)
        or not issued <= _now() < expiry
        or value['execution_authorized'] is not False
        or value['mutation_authorized'] is not False
        or (
            type(query) is not str or query not in admission.dns_names
            if admission.binding.purpose == 'dns_resolution'
            else query is not None
        )
    ):
        raise _deny()
    return _canonical(value)


def _context(ca, cert, key, pin, spki, *, server):
    # Certificate/key paths are provided only by the trusted installer.
    der = ssl.PEM_cert_to_DER_cert(Path(cert).read_text())
    if _digest(der) != pin or spki_pin(der) != spki:
        raise _deny()
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH if server else ssl.Purpose.SERVER_AUTH, cafile=str(ca))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(str(cert), str(key))
    return ctx


def _peer(conn, expected, expected_spki):
    actual = conn.getpeercert(binary_form=True)
    if not actual or _digest(actual) != expected or spki_pin(actual) != expected_spki:
        raise _deny()


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _deny()
    return remaining


def _recv(conn, size, deadline):
    result = bytearray()
    while len(result) < size:
        conn.settimeout(_remaining(deadline))
        piece = conn.recv(size - len(result))
        if not piece:
            raise _deny()
        result.extend(piece)
    return bytes(result)


def _frame_read(conn, deadline):
    size = struct.unpack('!I', _recv(conn, 4, deadline))[0]
    if not 0 < size <= LIMIT:
        raise _deny()
    raw = _recv(conn, size, deadline)
    value = json.loads(raw)
    if _canonical(value) != raw:
        raise _deny()
    return value


def _frame_write(conn, value, deadline):
    raw = _canonical(value)
    if not 0 < len(raw) <= LIMIT:
        raise _deny()
    conn.settimeout(_remaining(deadline))
    conn.sendall(struct.pack('!I', len(raw)) + raw)


def _directory_identity(directory):
    info = directory.lstat()
    if (
        directory.resolve(strict=True) != directory
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise _deny()
    return info.st_dev, info.st_ino


class ReadServer:
    def __init__(self, admission, ca, cert, key, claim_directory, claim_identity, *, require_current=None):
        if type(admission) is not ReadAdmission:
            raise _deny()
        admission.qualify()
        if require_current is not None and not callable(require_current):
            raise _deny()
        if admission.policy_reader_uid is not None and (
            not callable(require_current)
            or os.getuid() != admission.policy_reader_uid
            or os.geteuid() != admission.policy_reader_uid
        ):
            raise _deny()
        self.require_current = require_current or (lambda: None)
        self.admission = admission
        self.context = _context(ca, cert, key, admission.server_pin, admission.server_spki, server=True)
        self.directory = Path(claim_directory)
        self.identity = _directory_identity(self.directory)
        if type(claim_identity) is not tuple or self.identity != claim_identity:
            raise _deny()

    def _claim(self, request):
        # Durable one-use nonce (including across endpoint object reconstruction).
        if _directory_identity(self.directory) != self.identity:
            raise _deny()
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (
                (info.st_dev, info.st_ino) != self.identity
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise _deny()
            name = _digest((self.admission.scope + request['nonce']).encode()) + '.claim'
            claim = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(claim, 'wb') as out:
                out.write(_canonical({'request_sha256': _digest(_canonical(request))}))
                out.flush()
                os.fsync(out.fileno())
            os.fsync(fd)
            if _directory_identity(self.directory) != self.identity:
                raise _deny()
        finally:
            os.close(fd)

    def _observe(self, query):
        binding = self.admission.binding
        source.qualify_local_binding(binding, binding.purpose)
        if binding.purpose == 'dns_resolution':
            value = asdict(source.observe_dns(binding, query, admitted_resolver_ref=binding.resolver_fingerprint))
        elif binding.purpose == 'network_path_policy':
            try:
                value = asdict(source.observe_endpoint_policy(binding, self.admission.network_paths))
            except source.SourceRefused:
                value = asdict(
                    source.EndpointPolicyObservation(
                        binding,
                        'unknown',
                        'unknown',
                        _digest(_canonical({'binding': asdict(binding), 'state': 'unavailable'})),
                        path_candidates=tuple(NativePathCandidate(p, 'unknown') for p in self.admission.network_paths),
                    )
                )
        elif binding.purpose == 'privileged_identity':
            reader = self.admission.policy_reader_uid
            if reader is None:
                value = asdict(
                    source.PrivilegeObservation(
                        binding,
                        'unknown',
                        _digest(_canonical({'binding': asdict(binding), 'state': 'unadmitted-policy-reader'})),
                    )
                )
            else:
                # The authenticated, independently selected endpoint binds
                # the actual reader UID, target principal and target UID. No
                # client-supplied command or elevation; only fixed sudo -l
                # and account lookup against an already held reader grant.
                if os.getuid() != reader or os.geteuid() != reader:
                    raise _deny()
                self.require_current()
                value = asdict(source.observe_privilege_policy(binding, binding.principal, binding.uid))
                self.require_current()
                if os.getuid() != reader or os.geteuid() != reader:
                    raise _deny()
        else:
            value = {'binding': asdict(binding), 'epoch_ms': source.observe_reference_clock(binding)}
        source.qualify_local_binding(binding, binding.purpose)
        return value

    def serve(self, raw):
        try:
            deadline = time.monotonic() + 20
            raw.settimeout(_remaining(deadline))
            with self.context.wrap_socket(raw, server_side=True) as conn:
                _peer(conn, self.admission.client_pin, self.admission.client_spki)
                self.require_current()
                value = _frame_read(conn, deadline)
                canonical = _request(value, self.admission)
                source.qualify_local_binding(self.admission.binding, self.admission.binding.purpose)
                self.require_current()
                self._claim(value)
                self.require_current()
                _request(value, self.admission)
                observation = self._observe(value['query'])
                self.require_current()
                _request(value, self.admission)
                _peer(conn, self.admission.client_pin, self.admission.client_spki)
                if _directory_identity(self.directory) != self.identity:
                    raise _deny()
                _frame_write(
                    conn,
                    {
                        'schema': SCHEMA,
                        'request_sha256': _digest(canonical),
                        'observation': observation,
                        'execution_authorized': False,
                        'mutation_authorized': False,
                    },
                    deadline,
                )
        except Exception:
            raise _deny() from None


class ReadClient:
    def __init__(self, admission, ca, cert, key, address):
        if type(admission) is not ReadAdmission or type(address) is not tuple or len(address) != 2:
            raise _deny()
        admission.qualify()
        ip = IPv4Address(address[0])
        if (
            str(ip) != address[0]
            or not any(
                ip in IPv4Network(cidr) for cidr in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8')
            )
            or ip.is_unspecified
            or ip.is_multicast
            or type(address[1]) is not int
            or not 1024 <= address[1] <= 65535
        ):
            raise _deny()
        self.admission, self.address = admission, address
        self.context = _context(ca, cert, key, admission.client_pin, admission.client_spki, server=False)

    def read(self, value):
        try:
            raw = _request(value, self.admission)
            deadline = time.monotonic() + 20
            with socket.create_connection(self.address, timeout=_remaining(deadline)) as conn:
                conn.settimeout(_remaining(deadline))
                with self.context.wrap_socket(conn, server_hostname=self.address[0]) as secured:
                    _peer(secured, self.admission.server_pin, self.admission.server_spki)
                    _frame_write(secured, value, deadline)
                    result = _frame_read(secured, deadline)
                    _peer(secured, self.admission.server_pin, self.admission.server_spki)
                    _request(value, self.admission)
                    if (
                        type(result) is not dict
                        or set(result)
                        != {'schema', 'request_sha256', 'observation', 'execution_authorized', 'mutation_authorized'}
                        or result['schema'] != SCHEMA
                        or result['request_sha256'] != _digest(raw)
                        or result['execution_authorized'] is not False
                        or result['mutation_authorized'] is not False
                        or _canonical(result['observation']['binding']) != _canonical(asdict(self.admission.binding))
                    ):
                        raise _deny()
                    return result['observation']
        except Exception:
            raise _deny() from None

    def dns(self, name):
        value = self.read(make_request(self.admission, name))
        if (
            self.admission.binding.purpose != 'dns_resolution'
            or set(value) != {'binding', 'name', 'state', 'answers', 'evidence_ref'}
            or value['name'] != name
        ):
            raise _deny()
        if (
            value['state'] not in ('resolved', 'unknown')
            or not _hex(value['evidence_ref'])
            or type(value['answers']) is not list
        ):
            raise _deny()
        answers = tuple(value['answers'])
        if value['state'] == 'unknown' and answers or value['state'] == 'resolved' and not answers:
            raise _deny()
        if answers:
            checked = source.dns_answers(('\n'.join(a + ' STREAM' for a in answers)).encode())
            if checked != answers:
                raise _deny()
        return source.DnsObservation(self.admission.binding, name, value['state'], answers, value['evidence_ref'])

    def endpoint(self):
        value = self.read(make_request(self.admission, None))
        required = {'binding', 'ingress', 'egress', 'evidence_ref', 'candidate_ingress', 'candidate_egress'}
        if (
            self.admission.binding.purpose != 'network_path_policy'
            or set(value) not in (required, required | {'path_candidates'})
            or any(value[k] not in ('unknown', 'denied') for k in ('ingress', 'egress'))
            or any(
                value['candidate_' + direction] not in (None, 'allowed', 'denied', 'unknown')
                or (value['candidate_' + direction] == 'denied') != (value[direction] == 'denied')
                for direction in ('ingress', 'egress')
            )
            or not _hex(value['evidence_ref'])
        ):
            raise _deny()
        candidates = value.get('path_candidates', [])
        if type(candidates) is not list:
            raise _deny()
        try:
            path_rows = tuple(
                NativePathCandidate(PeerPacket(**r['packet']), r['candidate'], r['qualified']).qualify(source_only=True)
                for r in candidates
                if type(r) is dict and set(r) == {'packet', 'candidate', 'qualified'}
            )
            if len(path_rows) != len(candidates) or tuple(c.packet for c in path_rows) != self.admission.network_paths:
                raise _deny()
        except Exception:
            raise _deny() from None
        return source.EndpointPolicyObservation(
            self.admission.binding,
            value['ingress'],
            value['egress'],
            value['evidence_ref'],
            value['candidate_ingress'],
            value['candidate_egress'],
            path_rows,
        )

    def privilege(self):
        value = self.read(make_request(self.admission, None))
        if (
            self.admission.binding.purpose != 'privileged_identity'
            or set(value) != {'binding', 'state', 'evidence_ref'}
            or value['state'] not in ('unknown', 'eligible')
            or (value['state'] == 'eligible' and self.admission.policy_reader_uid is None)
            or not _hex(value['evidence_ref'])
        ):
            raise _deny()
        return source.PrivilegeObservation(self.admission.binding, value['state'], value['evidence_ref'])

    def clock(self):
        value = self.read(make_request(self.admission, None))
        if (
            self.admission.binding.purpose != 'independent_clock_reference'
            or set(value) != {'binding', 'epoch_ms'}
            or type(value['epoch_ms']) is not int
            or value['epoch_ms'] < 0
        ):
            raise _deny()
        return value['epoch_ms']
