"""Executable owner-selected local Linux native source endpoint.

This process reads only a previously admitted source deployment. The existing
deployment owner independently provides the signing pin, exact envelope digest
and canonical registry/transport cohort references. No key generation, account
creation, source registration, shell, host mutation or stock activation.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import ssl
import stat
from dataclasses import asdict
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from scripts.devcontainer import combined_linux_native_sources as source
from scripts.devcontainer import combined_linux_read_transport as transport

SCHEMA = 'kaori.linux-native-selected-endpoint.v1'
LIMIT = 16384


def _deny():
    return ValueError('Selected native endpoint refused')


def _identity(path):
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid not in (0, os.getuid())
        or info.st_mode & 0o022
    ):
        raise _deny()
    return (info.st_dev, info.st_ino)


def _file(path, *, private=False):
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid not in (0, os.getuid())
        or info.st_nlink != 1
        or info.st_mode & 0o022
        or private
        and stat.S_IMODE(info.st_mode) != 0o600
    ):
        raise _deny()
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _public(path):
    before = _file(path)
    raw = source._read_regular(path, LIMIT, owners=(0, os.getuid()))
    if _file(path) != before:
        raise _deny()
    return raw


def _address(value):
    if type(value) is not tuple or len(value) != 2:
        raise _deny()
    host, port = value
    ip = IPv4Address(host)
    if (
        str(ip) != host
        or not any(ip in IPv4Network(v) for v in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8'))
        or type(port) is not int
        or not 1024 <= port <= 65535
    ):
        raise _deny()
    return value


def deployment_payload(
    admission,
    address,
    ca_pin,
    config_dir,
    claims_dir,
    *,
    read_count,
    installation_fingerprint,
    provider_source_fingerprint,
    transport_manifest_fingerprint,
):
    if type(admission) is not transport.ReadAdmission:
        raise _deny()
    admission.qualify()
    _address(address)
    limits = {
        'dns_resolution': len(admission.dns_names),
        'network_path_policy': 2,
        'privileged_identity': 1,
        'independent_clock_reference': 6,
    }
    if (
        not all(
            transport._hex(v)
            for v in (ca_pin, installation_fingerprint, provider_source_fingerprint, transport_manifest_fingerprint)
        )
        or type(read_count) is not int
        or not 1 <= read_count <= limits[admission.binding.purpose]
        or not isinstance(config_dir, Path)
        or not isinstance(claims_dir, Path)
        or config_dir == claims_dir
        or config_dir in claims_dir.parents
        or claims_dir in config_dir.parents
    ):
        raise _deny()
    return {
        'schema': SCHEMA,
        'installation_fingerprint': installation_fingerprint,
        'provider_source_fingerprint': provider_source_fingerprint,
        'transport_manifest_fingerprint': transport_manifest_fingerprint,
        'admission': asdict(admission),
        'address': list(address),
        'ca_sha256': ca_pin,
        'config_dir': str(config_dir),
        'config_identity': list(_identity(config_dir)),
        'claims_dir': str(claims_dir),
        'claims_identity': list(transport._directory_identity(claims_dir)),
        'read_count': read_count,
        'execution_authorized': False,
        'mutation_authorized': False,
    }


def _admission(row):
    if type(row) is not dict or type(row.get('binding')) is not dict or type(row.get('dns_names')) is not list:
        raise _deny()
    fields = dict(row)
    fields['binding'] = source.LocalSourceBinding(**fields['binding'])
    fields['dns_names'] = tuple(fields['dns_names'])
    if 'network_paths' in fields:
        from scripts.devcontainer.combined_linux_path_policy import PeerPacket

        if type(fields['network_paths']) is not list:
            raise _deny()
        fields['network_paths'] = tuple(PeerPacket(**p) for p in fields['network_paths'])
    value = transport.ReadAdmission(**fields)
    value.qualify()
    return value


class SelectedEndpoint:
    def __init__(self, config, claims, owner_pin, digest):
        self.config, self.claims = config, claims
        if not transport._hex(owner_pin) or not transport._hex(digest):
            raise _deny()
        self.owner = Ed25519PublicKey.from_public_bytes(bytes.fromhex(owner_pin))
        self.digest = digest
        self.config_identity = _identity(config)
        self.claims_identity = transport._directory_identity(claims)
        self.payload, self.admission = self._read()
        self.files = self._tls_files()
        self.launch_claim = None

    def _tls_files(self):
        ca = self.config / 'ca.crt'
        cert = self.config / 'server.crt'
        key = self.config / 'server.key'
        ca_pem = _public(ca).decode('ascii')
        cert_pem = _public(cert).decode('ascii')
        if (
            ca_pem.count('-----BEGIN CERTIFICATE-----') != 1
            or cert_pem.count('-----BEGIN CERTIFICATE-----') != 1
            or sha256(ssl.PEM_cert_to_DER_cert(ca_pem)).hexdigest() != self.payload['ca_sha256']
            or sha256(ssl.PEM_cert_to_DER_cert(cert_pem)).hexdigest() != self.admission.server_pin
            or transport.spki_pin(ssl.PEM_cert_to_DER_cert(cert_pem)) != self.admission.server_spki
        ):
            raise _deny()
        return (_file(ca), _file(cert), _file(key, private=True))

    def _read(self):
        if (
            _identity(self.config) != self.config_identity
            or transport._directory_identity(self.claims) != self.claims_identity
        ):
            raise _deny()
        raw = _public(self.config / 'deployment.json')
        if sha256(raw).hexdigest() != self.digest:
            raise _deny()
        envelope = json.loads(raw)
        if (
            type(envelope) is not dict
            or set(envelope) != {'payload', 'signature'}
            or transport._canonical(envelope) != raw
        ):
            raise _deny()
        payload = envelope['payload']
        self.owner.verify(bytes.fromhex(envelope['signature']), transport._canonical(payload))
        admit = _admission(payload['admission'])
        expected = deployment_payload(
            admit,
            tuple(payload['address']),
            payload['ca_sha256'],
            self.config,
            self.claims,
            read_count=payload['read_count'],
            installation_fingerprint=payload['installation_fingerprint'],
            provider_source_fingerprint=payload['provider_source_fingerprint'],
            transport_manifest_fingerprint=payload['transport_manifest_fingerprint'],
        )
        if transport._canonical(expected) != transport._canonical(payload):
            raise _deny()
        source.qualify_local_binding(admit.binding, admit.binding.purpose)
        return payload, admit

    def _claim_launch(self):
        self.current()
        fd = os.open(self.claims, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        name = self.digest + '.launch'
        raw = transport._canonical({'deployment_sha256': self.digest, 'scope': self.admission.scope})
        try:
            info = os.fstat(fd)
            if (
                (info.st_dev, info.st_ino) != self.claims_identity
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o700
            ):
                raise _deny()
            claim = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=fd)
            with os.fdopen(claim, 'wb') as out:
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.fsync(fd)
        finally:
            os.close(fd)
        self.launch_claim = (self.claims / name, raw)
        self.current()

    def current(self):
        if self._read() != (self.payload, self.admission) or self._tls_files() != self.files:
            raise _deny()
        if self.launch_claim is not None and _public(self.launch_claim[0]) != self.launch_claim[1]:
            raise _deny()

    def serve(self):
        self._claim_launch()
        selected = transport.ReadServer(
            self.admission,
            self.config / 'ca.crt',
            self.config / 'server.crt',
            self.config / 'server.key',
            self.claims,
            self.claims_identity,
            require_current=self.current,
        )
        self.current()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(tuple(self.payload['address']))
            listener.listen(1)
            self.current()
            print('NATIVE_READ_ENDPOINT=READY', flush=True)
            count = 0
            while count < self.payload['read_count']:
                self.current()
                remaining = (self.admission.expires_ms - transport._now()) / 1000
                if remaining <= 0:
                    raise _deny()
                listener.settimeout(remaining)
                conn, _ = listener.accept()
                with conn:
                    self.current()
                    selected.serve(conn)
                self.current()
                count += 1
            print(f'NATIVE_READ_ENDPOINT=COMPLETE; reads={count}; authority=none', flush=True)


def main():
    parser = argparse.ArgumentParser(description='Serve an independently selected native read-only endpoint')
    parser.add_argument('--config-dir', type=Path, required=True)
    parser.add_argument('--claims-dir', type=Path, required=True)
    parser.add_argument('--owner-pin', required=True)
    parser.add_argument('--deployment-sha256', required=True)
    args = parser.parse_args()
    try:
        SelectedEndpoint(args.config_dir, args.claims_dir, args.owner_pin, args.deployment_sha256).serve()
        return 0
    except Exception:
        print('NATIVE_READ_ENDPOINT=REFUSED; preserve target; no automatic retry', flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
