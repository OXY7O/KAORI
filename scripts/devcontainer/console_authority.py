"""Offline public console evidence installer (#5185); no signing or host access.

The deployment operator must independently establish the console root and
qualify the exact observed host key and target before attesting it. This
installer accepts only detached public evidence; the application's normal
checker transition separately requalifies the current scope and credentials.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.ssh_trust_authority import (
    ConsoleTarget,
    console_evidence_history,
    console_evidence_name,
    console_history_can_renew,
    console_renewal_name,
    qualify_console_artifact,
)
from app.security.authority_files import read_authority_file
from scripts.devcontainer.issuer_receipt import _read_public_install_file, _write_once_public_receipt

_DESTINATION = Path('/console-install')
_ISSUER_AUTHORITY = Path('/run/kaori/issuer-authority')


def _pin(raw: bytes) -> bytes:
    if not isinstance(raw, bytes) or not re.fullmatch(rb'[a-f0-9]{64}\n?', raw):
        raise ValueError('Qualified independent public root required.')
    return raw.strip()


def _directory_fd(directory: Path) -> int:
    if os.geteuid() != 0:
        raise ValueError('Isolated root installer required.')
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    info = os.fstat(fd)
    if info.st_uid != 0 or info.st_mode & 0o022 or not stat.S_ISDIR(info.st_mode):
        os.close(fd)
        raise ValueError('Unsafe console authority directory.')
    return fd


def install_console_root(directory: Path, pin: bytes, *, issuer_pin: bytes) -> None:
    public = _pin(pin)
    if public == _pin(issuer_pin):
        raise ValueError('Console root must differ from the Secrets issuer root.')
    fd = _directory_fd(directory)
    try:

        def verify() -> None:
            if _pin(pin) != public or public == _pin(issuer_pin):
                raise ValueError('Console root changed.')

        result = _write_once_public_receipt(fd, 'root.pub', public, verify)
        if result != public:
            raise ValueError('Existing console root differs; preserve custody.')
    finally:
        os.close(fd)


def install_console_envelope(directory: Path, target: ConsoleTarget, signed: bytes, *, now: datetime) -> str:
    fd = _directory_fd(directory)
    try:
        public = _pin(_read_public_install_file(fd, 'root.pub', 65))
        payload = json.loads(signed)['payload']
        previous_ref = (
            payload.get('previous_ref') if payload.get('schema') == 'kaori.automation.ssh_console_evidence.v2' else None
        )
        evidence = qualify_console_artifact(target, public, signed, now=now, previous_ref=previous_ref)
        if evidence is None:
            raise ValueError('Qualified independent console evidence required.')

        name = console_evidence_name(target)
        predecessor_name = None

        def read(filename):
            try:
                return _read_public_install_file(fd, filename, 16384)
            except FileNotFoundError:
                return None

        if previous_ref is not None:
            name = console_renewal_name(target, previous_ref)
            if read(name) is not None:
                raise ValueError('Console successor already exists; preserve custody.')
            history = console_evidence_history(target, now=now, read=read)
            if (
                not console_history_can_renew(history)
                or history[-1].evidence_ref != previous_ref
                or history[-1].expires_at > evidence.verified_at
            ):
                raise ValueError('Exact expired predecessor required; preserve custody.')
            predecessor_name = (
                console_evidence_name(target)
                if len(history) == 1
                else console_renewal_name(target, history[-2].evidence_ref)
            )

        def verify() -> None:
            current = _pin(_read_public_install_file(fd, 'root.pub', 65))
            if (
                current != public
                or qualify_console_artifact(target, current, signed, now=now, previous_ref=previous_ref) != evidence
            ):
                raise ValueError('Console authority changed; preserve custody.')
            if predecessor_name is not None:
                predecessor = read(predecessor_name)
                if predecessor is None or 'sha256:' + sha256(predecessor.strip()).hexdigest() != previous_ref:
                    raise ValueError('Console predecessor changed; preserve custody.')

        verify()
        actual = _write_once_public_receipt(fd, name, signed, verify)
        verify()
        if actual != signed:
            raise ValueError('Existing console evidence differs; preserve custody.')
        return evidence.evidence_ref
    finally:
        os.close(fd)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('root', 'install'))
    args = parser.parse_args()
    try:
        raw = sys.stdin.buffer.read(32769)
        if not 0 < len(raw) <= 32768:
            raise ValueError('Invalid public input.')
        issuer = read_authority_file(_ISSUER_AUTHORITY, 'root.pub', max_bytes=65)
        if issuer is None:
            raise ValueError('Existing independent Secrets issuer root required.')
        if args.mode == 'root':
            install_console_root(_DESTINATION, raw, issuer_pin=issuer)
            print('CONSOLE_ROOT=INSTALLED')
            return
        packet = json.loads(raw)
        if set(packet) != {'target', 'envelope'} or canonical_statement(packet) != raw:
            raise ValueError('Exact canonical public packet required.')
        target = ConsoleTarget(**packet['target'])
        fd = _directory_fd(_DESTINATION)
        try:
            if _pin(_read_public_install_file(fd, 'root.pub', 65)) == _pin(issuer):
                raise ValueError('Independent console authority required.')
        finally:
            os.close(fd)
        install_console_envelope(_DESTINATION, target, canonical_statement(packet['envelope']), now=datetime.now(UTC))
        print('CONSOLE_EVIDENCE=INSTALLED; no trust or execution decision')
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, RecursionError):
        raise SystemExit('Console evidence installation refused; preserve custody.') from None


if __name__ == '__main__':
    main()
