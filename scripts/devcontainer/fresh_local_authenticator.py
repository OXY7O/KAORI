"""Owner-admitted local OS authenticator transport for the fresh installer.

Only public records are read from a separately admitted directory. Each
designated principal has a distinct existing POSIX account and signing pin.
A recipient-owned authenticator answers the exact bounded browser challenge
over its own Unix socket; the wizard never reads its signing/decryption key.

This adapter does not create accounts, enroll authenticators, approve their
use or substitute a single local login for the independent custody roster.
The deployment owner must independently admit the external enrollment records
and the authenticator must obtain its own affirmative decision. No stock
activation is inferred merely from the presence of this source adapter.
"""

from __future__ import annotations

import json
import os
import pwd
import re
import socket
import stat
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_custodian_identity as identity
from scripts.devcontainer import fresh_encrypted_recipient as recipient
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope

LIMIT = 4096


def _deny():
    return ValueError('Native installer authenticator unqualified; protected input remains locked')


def _sha(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _subject(uid, account):
    return sha256(
        public.canonical({'schema': 'kaori.native_posix_subject.v1', 'uid': uid, 'account': account})
    ).hexdigest()


def enrollment_payload(
    project,
    source,
    session_nonce,
    role,
    slot,
    uid,
    account,
    key_pin,
    endpoint,
    device,
    inode,
    gid,
    issued,
    *,
    encryption_fingerprint=None,
    encryption_key_sha256=None,
    escrow_receipt_sha256=None,
):
    # Recovery operator controls its own credential prompts but receives no
    # initial material, while the owner and five custodians receive one each.
    if (
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project) is None
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or re.fullmatch(r'[a-f0-9]{32}', session_nonce) is None
        or (role, slot) not in identity.ROLES
        or type(slot) is not int
        or any(type(x) is not int or x < 1 for x in (uid, device, inode, gid))
        or uid < 1000
        or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', account)
        or not _sha(key_pin)
        or type(endpoint) is not str
        or not 1 < len(os.fsencode(endpoint)) <= 103
        or not endpoint.startswith('/')
        or str(Path(endpoint)) != endpoint
        or '..' in Path(endpoint).parts
        or type(issued) is not datetime
        or issued.utcoffset() != timedelta(0)
        or (
            role == 'recovery-operator'
            and any(v is not None for v in (encryption_fingerprint, encryption_key_sha256, escrow_receipt_sha256))
        )
        or (
            role != 'recovery-operator'
            and (
                type(encryption_fingerprint) is not str
                or re.fullmatch(r'[A-F0-9]{40}', encryption_fingerprint) is None
                or not _sha(encryption_key_sha256)
                or not _sha(escrow_receipt_sha256)
            )
        )
    ):
        raise _deny()
    return {
        'schema': 'kaori.native_posix_authenticator.enrollment.v1',
        'project': project,
        'source': source,
        'session_nonce': session_nonce,
        'role': role,
        'slot': slot,
        'uid': uid,
        'account': account,
        'subject_ref': _subject(uid, account),
        'key_pin': key_pin,
        'endpoint': endpoint,
        'device': device,
        'inode': inode,
        'gid': gid,
        'encryption_fingerprint': encryption_fingerprint,
        'encryption_key_sha256': encryption_key_sha256,
        'escrow_receipt_sha256': escrow_receipt_sha256,
        'issued_at': issued.isoformat(),
        'expires_at': (issued + identity.ROSTER_WINDOW).isoformat(),
        **public.FLAGS,
    }


@dataclass(frozen=True, slots=True, repr=False)
class NativeEnrollment:
    principal: identity.Principal
    uid: int
    account: str
    endpoint: Path
    device: int
    inode: int
    gid: int
    issued: datetime
    encryption_fingerprint: str | None
    encryption_key_sha256: str | None
    escrow_receipt_sha256: str | None


def read_enrollment(wire, pin, *, project, source, session_nonce, now):
    try:
        row = _verify_envelope(wire, pin)
        issued = _time(row['issued_at'])
        expected = enrollment_payload(
            project,
            source,
            session_nonce,
            *(
                row[name]
                for name in ('role', 'slot', 'uid', 'account', 'key_pin', 'endpoint', 'device', 'inode', 'gid')
            ),
            issued,
            encryption_fingerprint=row['encryption_fingerprint'],
            encryption_key_sha256=row['encryption_key_sha256'],
            escrow_receipt_sha256=row['escrow_receipt_sha256'],
        )
        if (
            row != expected
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not issued <= now < issued + identity.ROSTER_WINDOW
        ):
            raise _deny()
        principal = identity.Principal(
            row['role'], row['slot'], row['subject_ref'], row['key_pin'], sha256(wire).hexdigest()
        )
        return NativeEnrollment(
            principal,
            row['uid'],
            row['account'],
            Path(row['endpoint']),
            row['device'],
            row['inode'],
            row['gid'],
            issued,
            row['encryption_fingerprint'],
            row['encryption_key_sha256'],
            row['escrow_receipt_sha256'],
        )
    except Exception:
        raise _deny() from None


def qualify_cohort(entries):
    if (
        type(entries) is not tuple
        or len(entries) != 7
        or any(type(v) is not NativeEnrollment for v in entries)
        or tuple((v.principal.role, v.principal.slot) for v in entries) != identity.ROLES
        or any(len({getattr(v, field) for v in entries}) != 7 for field in ('uid', 'account', 'endpoint'))
        or len({(v.device, v.inode) for v in entries}) != 7
        or len({v.principal.key_pin for v in entries}) != 7
    ):
        raise _deny()
    material = tuple(v for v in entries if v.principal.role != 'recovery-operator')
    if (
        len({v.encryption_fingerprint for v in material}) != 6
        or len({v.encryption_key_sha256 for v in material}) != 6
        or len({v.escrow_receipt_sha256 for v in material}) != 1
    ):
        raise _deny()
    return entries


def _endpoint(value):
    # Do not repair modes, modify ownership or follow aliases. The deployment
    # operator must arrange access to the opted-in group-owned endpoint.
    path = value.endpoint
    if pwd.getpwuid(value.uid).pw_name != value.account or path.resolve(strict=True) != path:
        raise _deny()
    info = path.lstat()
    parent = path.parent.lstat()
    if (
        (info.st_dev, info.st_ino, info.st_uid, info.st_gid) != (value.device, value.inode, value.uid, value.gid)
        or not stat.S_ISSOCK(info.st_mode)
        or stat.S_IMODE(info.st_mode) not in (0o600, 0o660)
        or not stat.S_ISDIR(parent.st_mode)
        or parent.st_uid != value.uid
        or parent.st_mode & 0o002
    ):
        raise _deny()
    return info.st_dev, info.st_ino


def _peer(conn, value):
    pid, uid, gid = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
    if pid <= 0 or uid != value.uid or gid != value.gid:
        raise _deny()
    return pid, uid, gid


def _proof_challenge(challenge, proof, principal, now):
    if type(challenge) not in (identity.Challenge, recipient.RecipientChallenge) or type(proof) is not dict:
        raise _deny()
    actual = challenge.principal if type(challenge) is identity.Challenge else challenge.enrollment.principal
    schema = (
        'kaori.fresh_custodian.proof.v1'
        if type(challenge) is identity.Challenge
        else 'kaori.native_encrypted_recipient.proof.v1'
    )
    purpose = (
        {'decision': 'authorize-protected-input'}
        if type(challenge) is identity.Challenge
        else {'action': 'decrypt-own-envelope'}
    )
    issued = _time(proof['issued_at'])
    expected = {
        'schema': schema,
        'challenge_sha256': challenge.fingerprint,
        'browser_session_sha256': challenge.browser_session_sha256,
        'principal': dict(
            role=principal.role,
            slot=principal.slot,
            subject_ref=principal.subject_ref,
            key_pin=principal.key_pin,
            enrollment_sha256=principal.enrollment_sha256,
        ),
        'issued_at': issued.isoformat(),
        **purpose,
        **public.FLAGS,
    }
    if (
        actual != principal
        or proof != expected
        or not challenge.issued <= issued <= now < challenge.issued + identity.PROOF_WINDOW
    ):
        raise _deny()
    return public.canonical(
        {
            'schema': 'kaori.native_posix_authenticator.request.v1',
            'challenge': json.loads(challenge.raw),
            'request': json.loads(native._wire(challenge.request)) if type(challenge) is identity.Challenge else None,
            'proof': proof,
            **public.FLAGS,
        }
    )


def authenticate(value, challenge, proof, *, clock, qualify):
    """One exact native round trip; never receive material or a generic signature."""
    try:
        if type(value) is not NativeEnrollment or qualify(value.principal) != value.principal:
            raise _deny()
        raw = _proof_challenge(challenge, proof, value.principal, clock())
        if len(raw) > LIMIT:
            raise _deny()
        socket_identity = _endpoint(value)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            remaining = (challenge.issued + identity.PROOF_WINDOW - clock()).total_seconds()
            if remaining <= 0:
                raise _deny()
            conn.settimeout(min(remaining, identity.PROOF_WINDOW.total_seconds()))
            conn.connect(str(value.endpoint))
            peer = _peer(conn, value)
            if _endpoint(value) != socket_identity or qualify(value.principal) != value.principal:
                raise _deny()
            native._send_frame(conn, raw, LIMIT)
            wire = bytes(native._read_frame(conn, LIMIT))
            if (
                _peer(conn, value) != peer
                or _endpoint(value) != socket_identity
                or qualify(value.principal) != value.principal
                or _proof_challenge(challenge, proof, value.principal, clock()) != raw
                or _verify_envelope(wire, bytes.fromhex(value.principal.key_pin)) != proof
            ):
                raise _deny()
            return wire
    except Exception:
        raise _deny() from None


class NativeAuthenticator:
    """Exact selected-owner signed public enrollment directory adapter."""

    def __init__(self, directory, owner_pin, *, project, source, session_nonce, clock, qualify_authority):
        if (
            not isinstance(directory, Path)
            or type(owner_pin) is not bytes
            or len(owner_pin) != 32
            or not callable(clock)
            or not callable(qualify_authority)
            or qualify_authority() != owner_pin
        ):
            raise _deny()
        info = directory.lstat()
        if (
            directory.resolve(strict=True) != directory
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            raise _deny()
        self.directory, self.directory_identity = directory, (info.st_dev, info.st_ino)
        self.owner_pin, self.project, self.source, self.session_nonce, self.clock = (
            owner_pin,
            project,
            source,
            session_nonce,
            clock,
        )
        self.qualify_authority = qualify_authority
        self._seen = set()
        self._entries = qualify_cohort(tuple(self._enrollment(role, slot) for role, slot in identity.ROLES))
        self.roster = self.qualify_roster()

    def _read(self, name):
        if self.qualify_authority() != self.owner_pin:
            raise _deny()
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            directory = os.fstat(fd)
            if (
                (directory.st_dev, directory.st_ino) != self.directory_identity
                or directory.st_uid != os.getuid()
                or stat.S_IMODE(directory.st_mode) != 0o700
            ):
                raise _deny()
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) not in (0o600, 0o644)
                    or not 0 < info.st_size <= LIMIT
                ):
                    raise _deny()
                raw = stream.read(LIMIT + 1)
                if len(raw) != info.st_size:
                    raise _deny()
                return raw
        finally:
            os.close(fd)

    def _enrollment(self, role, slot):
        name = role + ('-' + str(slot) if role == 'custodian' else '') + '.json'
        return read_enrollment(
            self._read(name),
            self.owner_pin,
            project=self.project,
            source=self.source,
            session_nonce=self.session_nonce,
            now=self.clock(),
        )

    def qualify_principal(self, principal):
        found = [v for v in self._entries if v.principal == principal]
        if len(found) != 1 or self._enrollment(principal.role, principal.slot) != found[0]:
            raise _deny()
        _endpoint(found[0])
        return principal

    def qualify_roster(self):
        roster = identity.verify_roster(
            self._read('roster.json'),
            self.owner_pin,
            project=self.project,
            source=self.source,
            session_nonce=self.session_nonce,
            now=self.clock(),
            qualify_principal=self.qualify_principal,
        )
        if roster.principals != tuple(v.principal for v in self._entries):
            raise _deny()
        return roster

    def qualify_recipient(self, slot):
        if type(slot) is not int or not 1 <= slot <= 6:
            raise _deny()
        value = self._entries[slot + 1] if slot < 6 else self._entries[0]
        self.qualify_principal(value.principal)
        return recipient.RecipientEnrollment(
            value.principal, value.encryption_fingerprint, value.encryption_key_sha256, value.escrow_receipt_sha256
        )

    def proof(self, challenge, payload):
        current = self.qualify_roster()
        if (
            current != self.roster
            or challenge.fingerprint in self._seen
            or json.loads(challenge.raw).get('roster_sha256') != current.fingerprint
        ):
            raise _deny()
        principal = challenge.principal if type(challenge) is identity.Challenge else challenge.enrollment.principal
        value = next((entry for entry in self._entries if entry.principal == principal), None)
        if value is None:
            raise _deny()
        # Terminal local challenge marker prevents an automatic retry even if
        # the independent signer refuses or transport disconnects.
        self._seen.add(challenge.fingerprint)
        return authenticate(value, challenge, payload, clock=self.clock, qualify=self.qualify_principal)

    def status(self):
        self.qualify_roster()
        return {'principals': 7, 'recipients': 6, 'quorum': 3, 'state': 'enrolled'}


def _ssh_string(raw):
    if type(raw) is not bytes or len(raw) > 16384:
        raise _deny()
    return struct.pack('!I', len(raw)) + raw


def _ssh_read(raw, offset):
    if len(raw) - offset < 4:
        raise _deny()
    size = struct.unpack_from('!I', raw, offset)[0]
    offset += 4
    if size > 16384 or offset + size > len(raw):
        raise _deny()
    return raw[offset : offset + size], offset + size


def sign_with_existing_agent(*, agent_socket, key_pin, statement):
    """Recipient-owned OpenSSH agent key; never open/export a private key."""
    try:
        if (
            not isinstance(agent_socket, Path)
            or not _sha(key_pin)
            or type(statement) is not bytes
            or not 0 < len(statement) <= LIMIT
            or agent_socket.resolve(strict=True) != agent_socket
        ):
            raise _deny()
        uid = os.getuid()

        def snapshot():
            info = agent_socket.lstat()
            parent = agent_socket.parent.lstat()
            if (
                not stat.S_ISSOCK(info.st_mode)
                or info.st_uid != uid
                or stat.S_IMODE(info.st_mode) != 0o600
                or not stat.S_ISDIR(parent.st_mode)
                or parent.st_uid != uid
                or stat.S_IMODE(parent.st_mode) != 0o700
            ):
                raise _deny()
            return info.st_dev, info.st_ino

        expected = snapshot()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(30)
            conn.connect(str(agent_socket))
            peer = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
            if peer[0] <= 0 or peer[1] != uid or snapshot() != expected:
                raise _deny()

            def exchange(request):
                if (
                    snapshot() != expected
                    or struct.unpack(
                        '3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
                    )
                    != peer
                ):
                    raise _deny()
                native._send_frame(conn, request, 16384)
                result = bytes(native._read_frame(conn, 16384))
                if snapshot() != expected:
                    raise _deny()
                return result

            response = exchange(b'\x0b')  # SSH_AGENTC_REQUEST_IDENTITIES
            if len(response) < 5 or response[0] != 12:
                raise _deny()
            count = struct.unpack_from('!I', response, 1)[0]
            if not 0 < count <= 64:
                raise _deny()
            offset = 5
            matches = []
            for _ in range(count):
                blob, offset = _ssh_read(response, offset)
                _, offset = _ssh_read(response, offset)  # comment is never exposed
                kind, position = _ssh_read(blob, 0)
                if kind == b'ssh-ed25519':
                    raw, end = _ssh_read(blob, position)
                    if end == len(blob) and len(raw) == 32 and raw.hex() == key_pin:
                        matches.append(blob)
            if offset != len(response) or len(matches) != 1:
                raise _deny()
            result = exchange(b'\x0d' + _ssh_string(matches[0]) + _ssh_string(statement) + b'\0\0\0\0')
            if not result or result[0] != 14:
                raise _deny()
            raw, end = _ssh_read(result, 1)
            kind, position = _ssh_read(raw, 0)
            signature, stop = _ssh_read(raw, position)
            if end != len(result) or stop != len(raw) or kind != b'ssh-ed25519' or len(signature) != 64:
                raise _deny()
            return signature
    except Exception:
        raise _deny() from None


def _claim_native_request(directory, digest, scope):
    # Recipient-owned, durable, append-only. The selected deployment must
    # preserve this directory across service refresh/restart.
    if not isinstance(directory, Path) or directory.resolve(strict=True) != directory:
        raise _deny()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise _deny()
        key = sha256(public.canonical(scope)).hexdigest()
        marker = os.open(key + '.claim', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(marker, 'wb') as stream:
            stream.write(public.canonical({'challenge_sha256': digest, 'scope': scope}))
            stream.flush()
            os.fsync(stream.fileno())
        os.fsync(fd)
        if (directory.lstat().st_dev, directory.lstat().st_ino) != (info.st_dev, info.st_ino):
            raise _deny()
    finally:
        os.close(fd)


def answer_native_request(
    conn, value, *, controller_uid, qualify_roster, qualify_enrollment, claim_directory, approve, sign, clock
):
    """Recipient-owned endpoint: one purpose-bound proof after independent approval.

    The caller supplies an actual user-confirmation UI, not a controller
    approval or a generic signing oracle. The controller peer is the separately
    admitted deployment OS account. The recipient's private key stays in its
    own pre-existing SSH agent (sign_with_existing_agent).
    """
    from dataclasses import asdict

    try:
        if (
            type(value) is not NativeEnrollment
            or os.getuid() != value.uid
            or type(controller_uid) is not int
            or controller_uid < 1000
            or not all(callable(fn) for fn in (qualify_roster, qualify_enrollment, approve, sign))
            or pwd.getpwuid(value.uid).pw_name != value.account
        ):
            raise _deny()

        def peer():
            pid, uid, gid = struct.unpack(
                '3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i'))
            )
            if pid <= 0 or uid != controller_uid:
                raise _deny()
            return pid, uid, gid

        initial = peer()
        roster = qualify_roster()
        if (
            type(roster) is not identity.QualifiedRoster
            or value.principal not in roster.principals
            or qualify_enrollment(value.principal) != value
            or roster.qualify_principal(value.principal) != value.principal
        ):
            raise _deny()
        conn.settimeout(identity.PROOF_WINDOW.total_seconds())
        raw = bytes(native._read_frame(conn, LIMIT))
        data = json.loads(raw)
        challenge, request, proof = data['challenge'], data['request'], data['proof']
        if (
            data
            != {
                'schema': 'kaori.native_posix_authenticator.request.v1',
                'challenge': challenge,
                'request': request,
                'proof': proof,
                **public.FLAGS,
            }
            or public.canonical(data) != raw
            or type(challenge) is not dict
            or type(proof) is not dict
        ):
            raise _deny()
        issued = _time(challenge['issued_at'])
        expires = _time(challenge['expires_at'])
        proof_issued = _time(proof['issued_at'])
        principal = asdict(value.principal)
        common = {
            'schema',
            'roster_sha256',
            'origin',
            'browser_session_sha256',
            'prompt_nonce',
            'nonce',
            'issued_at',
            'expires_at',
            *public.FLAGS,
        }
        scope = {
            'project': roster.project,
            'source': roster.source,
            'session_nonce': roster.session_nonce,
            'role': value.principal.role,
            'slot': value.principal.slot,
        }
        if challenge.get('schema') == 'kaori.fresh_custodian.challenge.v1':
            purpose = {'decision': 'authorize-protected-input'}
            expected_schema = 'kaori.fresh_custodian.proof.v1'
            native_request = native._read_request(public.canonical(request))
            if (
                set(challenge) != common | {'request_sha256', 'principal'}
                or challenge['principal'] != principal
                or challenge['request_sha256'] != sha256(native._wire(native_request)).hexdigest()
                or identity.CustodianGate(roster)._principal(native_request) != value.principal
            ):
                raise _deny()
            scope |= {'request_nonce': native_request.request_nonce}
            detail = {
                'request_kind': native_request.kind,
                'request_ordinal': native_request.ordinal,
                'request_sequence': native_request.sequence,
                'request_sha256': challenge['request_sha256'],
            }
        elif challenge.get('schema') == 'kaori.native_encrypted_recipient.challenge.v1':
            purpose = {'action': 'decrypt-own-envelope'}
            expected_schema = 'kaori.native_encrypted_recipient.proof.v1'
            expected_enrollment = asdict(
                recipient.RecipientEnrollment(
                    value.principal,
                    value.encryption_fingerprint,
                    value.encryption_key_sha256,
                    value.escrow_receipt_sha256,
                )
            )
            if (
                set(challenge)
                != common
                | {'action', 'dispatch_sha256', 'completion_sha256', 'slot', 'enrollment', 'ciphertext_sha256'}
                or request is not None
                or challenge.get('enrollment') != expected_enrollment
                or type(challenge.get('slot')) is not int
                or challenge['slot'] != (6 if value.principal.role == 'owner' else value.principal.slot)
                or any(
                    not _sha(challenge.get(k)) for k in ('dispatch_sha256', 'completion_sha256', 'ciphertext_sha256')
                )
                or challenge.get('action') != 'decrypt-own-envelope'
                or value.principal.role == 'recovery-operator'
            ):
                raise _deny()
            scope |= {'dispatch_sha256': challenge['dispatch_sha256']}
            detail = {k: challenge[k] for k in ('dispatch_sha256', 'completion_sha256', 'ciphertext_sha256')}
        else:
            raise _deny()
        digest = sha256(public.canonical(challenge)).hexdigest()
        if (
            proof
            != {
                'schema': expected_schema,
                'challenge_sha256': digest,
                'browser_session_sha256': challenge.get('browser_session_sha256'),
                'principal': principal,
                'issued_at': proof_issued.isoformat(),
                **purpose,
                **public.FLAGS,
            }
            or not _sha(challenge.get('browser_session_sha256'))
            or challenge.get('roster_sha256') != roster.fingerprint
            or not isinstance(challenge.get('origin'), str)
            or re.fullmatch(r'https://127\.0\.0\.1:[1-9][0-9]{3,4}', challenge['origin']) is None
            or not 1024 <= int(challenge['origin'].rsplit(':', 1)[1]) <= 65535
            or any(
                type(challenge[k]) is not str or re.fullmatch(r'[a-f0-9]{32}', challenge[k]) is None
                for k in ('nonce', 'prompt_nonce')
            )
            or challenge['nonce'] == challenge['prompt_nonce']
            or challenge['issued_at'] != issued.isoformat()
            or challenge['expires_at'] != expires.isoformat()
            or not roster.issued <= issued < roster.issued + identity.ROSTER_WINDOW
            or expires != issued + identity.PROOF_WINDOW
            or not issued <= proof_issued <= clock() < expires
            or any(challenge.get(k) is not flag for k, flag in public.FLAGS.items())
        ):
            raise _deny()

        def current():
            if (
                peer() != initial
                or not issued <= proof_issued <= clock() < expires
                or qualify_roster() != roster
                or qualify_enrollment(value.principal) != value
                or roster.qualify_principal(value.principal) != value.principal
            ):
                raise _deny()

        current()
        _claim_native_request(claim_directory, digest, scope)
        current()
        # Only this public, purpose-bound summary crosses to the recipient UI.
        if (
            approve(
                {
                    'project': roster.project,
                    'source': roster.source,
                    'session_nonce': roster.session_nonce,
                    'role': value.principal.role,
                    'slot': value.principal.slot,
                    **detail,
                    'purpose': next(iter(purpose.values())),
                    'challenge_sha256': digest,
                    'expires_at': expires.isoformat(),
                }
            )
            is not True
        ):
            raise _deny()
        current()
        signature = sign(public.canonical(proof))
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        wire = public.canonical({'payload': proof, 'signature': signature.hex()})
        if _verify_envelope(wire, bytes.fromhex(value.principal.key_pin)) != proof:
            raise _deny()
        current()
        native._send_frame(conn, wire, LIMIT)
    except Exception:
        raise _deny() from None


def approve_in_recipient_browser(summary):
    """Unqualified HTTP/browser bearer transport is deliberately disabled."""
    return False


def answer_with_local_agent(
    conn,
    value,
    *,
    controller_uid,
    qualify_roster,
    qualify_enrollment,
    agent_socket,
    clock,
    claim_directory,
    approval_port=None,
):
    """Recipient-owned protected approval IPC must be supplied independently.

    No automatic browser launch (particularly shared Windows/WSL Explorer),
    loopback bearer URL, or default authorization is allowed. The caller
    must supply the admitted recipient-only approval port and durable claims.
    """
    from scripts.devcontainer.fresh_recipient_https_approval import RecipientHTTPSApproval

    if type(approval_port) is not RecipientHTTPSApproval or approval_port.value != value:
        raise _deny()
    return answer_native_request(
        conn,
        value,
        controller_uid=controller_uid,
        qualify_roster=qualify_roster,
        qualify_enrollment=qualify_enrollment,
        claim_directory=claim_directory,
        approve=approval_port,
        sign=lambda statement: sign_with_existing_agent(
            agent_socket=agent_socket, key_pin=value.principal.key_pin, statement=statement
        ),
        clock=clock,
    )
