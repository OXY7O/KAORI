"""Private RAM-only checkpoints of public proof, never provider credentials."""
from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

_LIMIT = 65536
_ID = re.compile(r'[a-f0-9]{64}')
_SOURCE = re.compile(r'[a-f0-9]{40}')
_PROJECT = re.compile(r'kaori-dev-fresh-vscode-[a-f0-9]{16}')
_BUNDLE = {
    'schema', 'connection_id', 'cohort_ref', 'issuer_evidence_ref', 'verification_key',
    'selector', 'path', 'deployment_evidence_ref', 'issued_at', 'expires_at',
}
_SELECTOR = {'provider_key', 'deployment_ref', 'issuer_revision', 'secret_identity_id', 'representation_id', 'credential'}
_CREDENTIAL = {'integration_instance_id', 'provider_namespace', 'mount', 'path_sha256', 'version', 'provider_created_time'}
_PROOF = {
    'schema', 'state', 'deployment_evidence_ref', 'issuer_evidence_ref', 'key_sha256',
    'statement_sha256', 'issuer_signature', 'source_owner_id', 'checker_id', 'issued_at', 'expires_at',
}
_PACKET = {'bundle', 'payload', 'cluster', 'record', 'created'}


def _deny() -> ValueError:
    return ValueError('Verified public proof checkpoint refused; preserve custody.')


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _decode(value: str) -> dict:
    if not isinstance(value, str) or len(value) > 32768:
        raise _deny()
    raw = base64.b64decode(value, validate=True)
    if not 0 < len(raw) <= 16384 or base64.b64encode(raw).decode('ascii') != value:
        raise _deny()
    obj = json.loads(raw)
    if type(obj) is not dict or _canonical(obj) != raw:
        raise _deny()
    return obj


def _scalar(obj: dict, fields: set[str]) -> bool:
    return all(type(obj.get(name)) in (str, int) for name in fields)


def bundle_id(encoded: str, *, connection: int, now: datetime) -> str:
    """Validate checkpoint shape/time only; cryptographic qualification is separate."""
    try:
        value = _decode(encoded)
        selector = value['selector']
        credential = selector['credential']
        issued, expires = datetime.fromisoformat(value['issued_at']), datetime.fromisoformat(value['expires_at'])
        if (
            set(value) != _BUNDLE
            or value['schema'] != 'kaori.local.ssh_evidence_intake.v1'
            or type(value['connection_id']) is not int
            or value['connection_id'] != connection
            or not _scalar(value, _BUNDLE - {'selector'})
            or set(selector) != _SELECTOR
            or not _scalar(selector, _SELECTOR - {'credential'})
            or set(credential) != _CREDENTIAL
            or not _scalar(credential, _CREDENTIAL)
            or _ID.fullmatch(value['cohort_ref']) is None
            or issued.utcoffset() != timedelta(0)
            or expires.utcoffset() != timedelta(0)
            or not issued <= now < expires
            or expires - issued > timedelta(hours=1)
        ):
            raise _deny()
        return value['cohort_ref']
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise _deny() from None


def checkpoint_id(packet: dict, *, connection: int, now: datetime) -> str:
    try:
        if type(packet) is not dict or set(packet) not in (_PACKET, _PACKET | {'signature'}):
            raise _deny()
        if not all(type(packet[k]) is str for k in packet):
            raise _deny()
        cohort = bundle_id(packet['bundle'], connection=connection, now=now)
        bundle, proof = _decode(packet['bundle']), _decode(packet['payload'])
        if (
            set(proof) != _PROOF
            or not _scalar(proof, _PROOF)
            or proof['schema'] != 'kaori.secrets.typed_credential_evidence.v1'
            or proof['state'] != 'active'
            or any(proof[name] != bundle[name] for name in (
                'deployment_evidence_ref', 'issuer_evidence_ref', 'issued_at', 'expires_at'
            ))
            or re.fullmatch(r'[a-f0-9]{128}', proof['issuer_signature']) is None
            or ('signature' in packet and re.fullmatch(r'[a-f0-9]{128}', packet['signature']) is None)
        ):
            raise _deny()
        return cohort
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError):
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class Checkpoint:
    source: str
    packet: dict = field(repr=False)


class CheckpointStore:
    """One exact operator/project/connection custody directory. Caller verifies RAM mount."""

    def __init__(self, runtime: Path, project: str, connection: int):
        if _PROJECT.fullmatch(project) is None or type(connection) is not int or not 0 < connection < 10**9:
            raise _deny()
        self.project, self.connection = project, connection
        self.directory = runtime / f'kaori-ssh-proof-{project}-{connection}'

    @contextmanager
    def _directory(self, *, create: bool = False):
        if create:
            try:
                self.directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise _deny()
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _name(identity: str, kind: str) -> str:
        if _ID.fullmatch(identity) is None or kind not in ('proof', 'attested'):
            raise _deny()
        return f'{identity}.{kind}.json'

    @staticmethod
    def _read(fd: int, name: str) -> bytes:
        file_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        with os.fdopen(file_fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
                or not 0 < info.st_size <= _LIMIT
            ):
                raise _deny()
            raw = stream.read(_LIMIT + 1)
            if len(raw) != info.st_size:
                raise _deny()
        return raw

    @staticmethod
    def _write(fd: int, name: str, raw: bytes) -> None:
        if not 0 < len(raw) <= _LIMIT:
            raise _deny()
        try:
            if CheckpointStore._read(fd, name) == raw:
                return
            raise _deny()
        except FileNotFoundError:
            pass
        temporary = '.staging-' + secrets.token_hex(16)
        out = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.link(temporary, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        finally:
            os.unlink(temporary, dir_fd=fd)
        os.fsync(fd)
        if CheckpointStore._read(fd, name) != raw:
            raise _deny()

    @contextmanager
    def lock(self):
        with self._directory(create=True) as fd:
            lock = os.open('.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, 0o600, dir_fd=fd)
            try:
                info = os.fstat(lock)
                if (
                    not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size != 0
                ):
                    raise _deny()
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
            finally:
                os.close(lock)

    def exists(self, identity: str) -> bool:
        name = self._name(identity, 'proof')
        try:
            with self._directory() as fd:
                os.stat(name, dir_fd=fd, follow_symlinks=False)
                return True
        except FileNotFoundError:
            return False

    def _envelope(self, packet: dict, source: str) -> bytes:
        if _SOURCE.fullmatch(source) is None:
            raise _deny()
        return _canonical({
            'schema': 'kaori.local.ssh_public_proof_checkpoint.v1', 'project': self.project,
            'connection': self.connection, 'source': source, 'packet': packet,
        })

    def _load(self, fd: int, identity: str, kind: str, now: datetime) -> Checkpoint:
        raw = self._read(fd, self._name(identity, kind))
        try:
            value = json.loads(raw)
            if (
                type(value) is not dict
                or set(value) != {'schema', 'project', 'connection', 'source', 'packet'}
                or raw != self._envelope(value['packet'], value['source'])
                or checkpoint_id(value['packet'], connection=self.connection, now=now) != identity
                or ('signature' in value['packet']) != (kind == 'attested')
            ):
                raise _deny()
            return Checkpoint(value['source'], value['packet'])
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise _deny() from None

    def save(self, packet: dict, source: str, *, now: datetime) -> str:
        identity = checkpoint_id(packet, connection=self.connection, now=now)
        kind = 'attested' if 'signature' in packet else 'proof'
        with self._directory(create=True) as fd:
            if kind == 'attested':
                original = self._load(fd, identity, 'proof', now)
                if original.source != source or original.packet != {k: v for k, v in packet.items() if k != 'signature'}:
                    raise _deny()
            self._write(fd, self._name(identity, kind), self._envelope(packet, source))
        return identity

    def load(self, identity: str, *, now: datetime) -> Checkpoint:
        with self._directory() as fd:
            proof = self._load(fd, identity, 'proof', now)
            try:
                signed = self._load(fd, identity, 'attested', now)
            except FileNotFoundError:
                return proof
            if signed.source != proof.source or {k: v for k, v in signed.packet.items() if k != 'signature'} != proof.packet:
                raise _deny()
            return signed

    def complete(self, identity: str) -> None:
        """Only after verified canonical readback; remove exact private checkpoint files."""
        with self._directory() as fd:
            for kind in ('attested', 'proof'):
                name = self._name(identity, kind)
                try:
                    self._read(fd, name)
                    os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
            os.fsync(fd)
