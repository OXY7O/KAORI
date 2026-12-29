"""Installer-owned native workload leaves from the existing Development CA.

Only the dedicated installer may use the protected CA and state directory.
Private leaf keys remain in purpose-specific directories, never in stdout,
browser, web workspace or portable recovery intake. No CA/key rotation and
no native provider call. Partial or conflicting state requires reconciliation.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts.devcontainer.managed_issuer_installation import inspection_identity_plan, possession_identity_plan

PURPOSES = ('owner', 'checker', 'possession')
ROOT = Path(__file__).resolve().parents[2]


def _deny() -> ValueError:
    return ValueError('Managed issuer leaf preparation is unqualified; preserve target.')


def _file(path: Path, *, private: bool, limit: int = 16384) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 < info.st_size <= limit
            or (private and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600))
            or (not private and info.st_mode & 0o022)
        ):
            raise _deny()
        return stream.read(limit + 1)


def _write(path: Path, data: bytes, mode: int) -> None:
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode), 'wb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _dir(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise _deny()


def _pem_key(key) -> bytes:
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def prepare_leaves(state: Path, project: str, config_dir: Path, *, now: datetime) -> dict[str, str]:
    if not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) or now.utcoffset() != timedelta(0):
        raise _deny()
    for directory in (state, state / 'ca', state / 'proxy-identities'):
        _dir(directory)
    ca_pem = _file(state / 'ca/ca.crt', private=False)
    ca = x509.load_pem_x509_certificate(ca_pem)
    public_ca = x509.load_pem_x509_certificate(_file(state / 'public-ca.crt', private=False))
    ca_key = serialization.load_pem_private_key(_file(state / 'ca/ca.key', private=True), password=None)
    if (
        ca != public_ca
        or not ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        or ca.subject != x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, project + ' local UAT CA')])
        or not isinstance(ca_key, rsa.RSAPrivateKey)
        or _pem_key(ca_key.public_key()) != _pem_key(ca.public_key())
        or not ca.not_valid_before_utc <= now < ca.not_valid_after_utc
        or ca.not_valid_after_utc - now < timedelta(hours=1)
    ):
        raise _deny()
    paths = {purpose: state / 'proxy-identities' / ('issuer-' + purpose) for purpose in PURPOSES}
    existing = [os.path.lexists(path) for path in paths.values()]
    if any(existing) and not all(existing):
        raise _deny()
    configs = {p: _file(config_dir / f'issuer-{p}-proxy.hcl', private=False) for p in PURPOSES}
    if not any(existing):
        # Caller owns the exact exclusive installation lock. Refuse any
        # unexpected final paths and never overwrite a previous private key.
        staged: dict[str, tuple[bytes, bytes]] = {}
        for purpose in PURPOSES:
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            cert = (
                x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, project + '-issuer-' + purpose)]))
                .issuer_name(ca.subject)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now)
                .not_valid_after(min(now + timedelta(days=14), ca.not_valid_after_utc))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        key_encipherment=True,
                        content_commitment=False,
                        data_encipherment=False,
                        key_agreement=False,
                        key_cert_sign=False,
                        crl_sign=False,
                        encipher_only=None,
                        decipher_only=None,
                    ),
                    critical=True,
                )
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True)
                .sign(ca_key, hashes.SHA256())
            )
            staged[purpose] = (
                key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                ),
                cert.public_bytes(serialization.Encoding.PEM),
            )
        for purpose, path in paths.items():
            path.mkdir(mode=0o700, exist_ok=False)
            private, public = staged[purpose]
            _write(path / 'client.key', private, 0o600)
            _write(path / 'client.crt', public, 0o644)
            _write(path / 'ca.crt', ca_pem, 0o644)
            _write(path / 'proxy.hcl', configs[purpose], 0o600)
        del staged
    del ca_key
    result = {}
    for purpose, path in paths.items():
        _dir(path)
        if {p.name for p in path.iterdir()} != {'client.key', 'client.crt', 'ca.crt', 'proxy.hcl'}:
            raise _deny()
        public = _file(path / 'client.crt', private=False)
        key = serialization.load_pem_private_key(_file(path / 'client.key', private=True), password=None)
        cert = x509.load_pem_x509_certificate(public)
        if (
            cert.subject != x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, project + '-issuer-' + purpose)])
            or cert.issuer != ca.subject
            or not cert.not_valid_before_utc <= now < cert.not_valid_after_utc
            or cert.not_valid_after_utc > ca.not_valid_after_utc
            or _pem_key(cert.public_key()) != _pem_key(key.public_key())
            or _file(path / 'ca.crt', private=False) != ca_pem
            or _file(path / 'proxy.hcl', private=False) != configs[purpose]
        ):
            raise _deny()
        cert.verify_directly_issued_by(ca)
        result[purpose] = public.decode('ascii')
    readers = inspection_identity_plan(result['owner'], result['checker'])
    possession_identity_plan(readers, result['possession'])
    return result


def main() -> int:
    try:
        if len(sys.argv) != 2 or os.geteuid() != 1000 or os.getenv('KAORI_PORTABLE_PROJECT') != sys.argv[1]:
            raise _deny()
        project = sys.argv[1]
        state = Path.home() / '.kaori-dev/fresh' / project
        result = prepare_leaves(state, project, ROOT / 'deploy/server/secret-store', now=datetime.now(UTC))
        # Public leaves only; workload key files do not leave their protected locations.
        sys.stdout.write(json.dumps(result, sort_keys=True, separators=(',', ':')))
        return 0
    except (ValueError, OSError, TypeError, RuntimeError):
        print('MANAGED_ISSUER_LEAF_PREPARATION=REFUSED; preserve target', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
