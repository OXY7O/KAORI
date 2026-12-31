"""Protected portable installer owner selection and public cohort exchange.

Selection is a signed, one-time host installer decision for public key
preparation only. It cannot enroll roles. The exact independently approved
cohort receipt is still mandatory; the root never crosses the exchange.
This module is stock Python + host OpenSSL, not an App route.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import fresh_native_custody_portable_launch as launch
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer import fresh_native_custody_retirement as finish
from scripts.devcontainer.portable_docker import PARENT
from scripts.devcontainer.portable_worker_custody_setup import MANAGED_TECHNICAL_CLAIM, _read_private, plan_command
from scripts.devcontainer.technical_custody_public import purposes

EXCHANGE = Path('/run/kaori/fresh-owner-exchange')
PIN = Path('/run/kaori/fresh-installer-owner.pub')
SELECTION = 'selection.json'
REQUEST = 'request.json'
RESPONSE = 'approval.json'
REFUSED = 'refused'
SELECTION_SCHEMA = 'kaori.native_fresh_custody.installer_selection.v1'
APPROVAL_SCHEMA = 'kaori.native_fresh_custody.cohort_approval.v1'
REQUEST_SCHEMA = 'kaori.native_fresh_custody.owner_request.v1'
REQUEST_LIMIT = 65536
SELECTION_WINDOW = timedelta(hours=1)


def _deny():
    return ValueError('Protected fresh installer owner exchange unqualified; preserve target')


def _time(raw):
    value = datetime.fromisoformat(raw)
    if value.utcoffset() != timedelta(0) or value.isoformat() != raw:
        raise _deny()
    return value


def selection_payload(identity, source, nonce, issued):
    if (
        re.fullmatch(r'[a-f0-9]{64}', identity) is None
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or re.fullmatch(r'[a-f0-9]{32}', nonce) is None
        or issued.utcoffset() != timedelta(0)
    ):
        raise _deny()
    return {
        'schema': SELECTION_SCHEMA,
        'identity': identity,
        'project': 'kaori-dev-fresh-vscode-' + identity[:16],
        'source': source,
        'nonce': nonce,
        'decision': 'prepare-fresh-custody',
        'issued_at': issued.isoformat(),
        'expires_at': (issued + SELECTION_WINDOW).isoformat(),
        'enrollment_authorized': False,
        **public.FLAGS,
    }


def _verify_envelope(wire, pin):
    if type(wire) is not bytes or not 0 < len(wire) <= 4096 or type(pin) is not bytes or len(pin) != 32:
        raise _deny()
    envelope = json.loads(wire)
    if (
        type(envelope) is not dict
        or set(envelope) != {'payload', 'signature'}
        or public.canonical(envelope) != wire
        or type(envelope['payload']) is not dict
        or re.fullmatch(r'[a-f0-9]{128}', envelope['signature']) is None
    ):
        raise _deny()
    with tempfile.TemporaryDirectory(prefix='kaori-fresh-public-check-') as tmp:
        directory = Path(tmp)
        (directory / 'pin.der').write_bytes(bytes.fromhex('302a300506032b6570032100') + pin)
        (directory / 'statement').write_bytes(public.canonical(envelope['payload']))
        (directory / 'signature').write_bytes(bytes.fromhex(envelope['signature']))
        result = subprocess.run(
            [
                'openssl',
                'pkeyutl',
                '-verify',
                '-pubin',
                '-keyform',
                'DER',
                '-inkey',
                str(directory / 'pin.der'),
                '-rawin',
                '-in',
                str(directory / 'statement'),
                '-sigfile',
                str(directory / 'signature'),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
        if result.returncode:
            raise _deny()
    return envelope['payload']


def verify_selection(wire, pin, *, identity, source, nonce, now):
    try:
        value = _verify_envelope(wire, pin)
        issued, expires = _time(value['issued_at']), _time(value['expires_at'])
        if (
            selection_payload(identity, source, nonce, issued) != value
            or expires - issued != SELECTION_WINDOW
            or now.utcoffset() != timedelta(0)
            or not issued <= now < expires
        ):
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def request_wire(value, nonce):
    if (
        type(value) is not public.PublicFreshCohort
        or re.fullmatch(r'[a-f0-9]{32}', nonce) is None
        or public.qualify_cohort(value.binding, value.raw_intakes, value.preparation_time) != value
    ):
        raise _deny()
    return public.canonical(
        {
            'schema': REQUEST_SCHEMA,
            'binding': asdict(value.binding),
            'session_nonce': nonce,
            'cohort_fingerprint': value.fingerprint,
            'prepared_at': value.preparation_time.isoformat(),
            'intakes': [raw.decode('ascii') for raw in value.raw_intakes],
            **public.FLAGS,
        }
    )


def read_request(raw, nonce, now):
    try:
        if type(raw) is not bytes or not 0 < len(raw) <= REQUEST_LIMIT:
            raise _deny()
        data = json.loads(raw)
        if type(data) is not dict or public.canonical(data) != raw or data['session_nonce'] != nonce:
            raise _deny()
        binding = public.Binding(**data['binding'])
        intakes = tuple(r.encode('ascii') for r in data['intakes'])
        prepared = _time(data['prepared_at'])
        value = public.qualify_cohort(binding, intakes, prepared)
        if (
            prepared > now
            or public.qualify_cohort(binding, intakes, now).fingerprint != value.fingerprint
            or request_wire(value, nonce) != raw
        ):
            raise _deny()
        return value
    except Exception:
        raise _deny() from None


def verify_inspection(wire, value, pin, now):
    """Require exact independently mounted native readback before host signing."""
    try:
        if (
            type(wire) is not bytes
            or not 0 < len(wire) <= 4096
            or type(value) is not public.PublicFreshCohort
            or type(pin) is not bytes
            or len(pin) != 32
            or now < value.preparation_time
            or public.qualify_cohort(value.binding, value.raw_intakes, now).fingerprint != value.fingerprint
        ):
            raise _deny()
        expected = public.canonical(
            {
                'schema': 'kaori.native_fresh_custody.independent_inspection.v1',
                'binding': asdict(value.binding),
                'cohort_fingerprint': value.fingerprint,
                'intake_sha256': [sha256(raw).hexdigest() for raw in value.raw_intakes],
                'owner_pin_sha256': sha256(pin).hexdigest(),
                **public.FLAGS,
            }
        )
        if wire != expected:
            raise _deny()
        return value.fingerprint
    except Exception:
        raise _deny() from None


def approval_payload(value, now):
    if public.qualify_cohort(value.binding, value.raw_intakes, now).fingerprint != value.fingerprint:
        raise _deny()
    issued = now.isoformat()
    expires = min(_time(json.loads(raw)['expires_at']) for raw in value.raw_intakes).isoformat()
    return {
        'schema': APPROVAL_SCHEMA,
        'binding': asdict(value.binding),
        'cohort_fingerprint': value.fingerprint,
        'decision': 'approve',
        'operation': 'prepare_fresh_custody_cohort',
        'issued_at': issued,
        'expires_at': expires,
        **public.FLAGS,
    }


def verify_approval(wire, value, pin, now):
    try:
        body = _verify_envelope(wire, pin)
        issued, expires = _time(body['issued_at']), _time(body['expires_at'])
        if approval_payload(value, issued) != body or not issued <= now < expires:
            raise _deny()
        public.qualify_cohort(value.binding, value.raw_intakes, now)
        return body
    except Exception:
        raise _deny() from None


def _mount_row(path):
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(path) or row[4].startswith(str(path) + '/'))
    ]
    if (
        len(rows) != 1
        or rows[0][4] != str(path)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or path.resolve(strict=True) != path
    ):
        raise _deny()
    return rows[0]


def _exchange(nonce):
    row = _mount_row(EXCHANGE)
    info = EXCHANGE.lstat()
    if (
        not row[3].endswith('/kaori-fresh-owner-' + nonce)
        or 'rw' not in row[5].split(',')
        or 'ro' in row[5].split(',')
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 1000
        or stat.S_IMODE(info.st_mode) != 0o700
        or os.statvfs(EXCHANGE).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    return (info.st_dev, info.st_ino)


def _pin(project):
    row = _mount_row(PIN)
    info = PIN.lstat()
    if (
        not row[3].endswith('/volumes/' + project + '-issuer-authority/_data/root.pub')
        or 'ro' not in row[5].split(',')
        or 'rw' in row[5].split(',')
        or not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode) != 0o444
        or info.st_nlink != 1
        or info.st_size != 65
        or not os.statvfs(PIN).f_flag & os.ST_RDONLY
    ):
        raise _deny()
    with os.fdopen(os.open(PIN, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
        observed = os.fstat(f.fileno())
        raw = f.read(66)
        if (observed.st_dev, observed.st_ino) != (info.st_dev, info.st_ino) or re.fullmatch(
            rb'[a-f0-9]{64}\n', raw
        ) is None:
            raise _deny()
    after = PIN.lstat()
    if (after.st_dev, after.st_ino, after.st_mtime_ns) != (info.st_dev, info.st_ino, info.st_mtime_ns):
        raise _deny()
    _mount_row(PIN)
    return bytes.fromhex(raw[:-1].decode('ascii'))


def _read_selection(binding):
    identity = _read_private(PARENT / '.portable-bindings' / binding.project, 65).decode('ascii').removesuffix(chr(10))
    raw = _read_private(EXCHANGE / SELECTION, 4096)
    nonce = json.loads(raw)['payload']['nonce']
    mount = _exchange(nonce)
    pin = _pin(binding.project)
    value = verify_selection(raw, pin, identity=identity, source=binding.source, nonce=nonce, now=datetime.now(UTC))
    if (
        value['project'] != binding.project
        or _exchange(nonce) != mount
        or _read_private(EXCHANGE / SELECTION, 4096) != raw
    ):
        raise _deny()
    return raw, nonce, pin, mount


def prepare_public(binding, checkout, check):
    """Only after the current exact signed owner selection; no native root."""
    state = finish._state(binding.project)
    targets = (
        *records.GROUPS,
        'combined-independent-witness',
        records.PREPARATION_CLAIM,
        records.PROVISION_CLAIM,
        MANAGED_TECHNICAL_CLAIM,
        public.PENDING_FILE,
        public.LEASE_FILE,
        records.PUBLICATION_PENDING,
        records.PUBLICATION_VERIFIED,
    )
    check()
    if any(os.path.lexists(state / name) for name in targets):
        raise _deny()
    finish._create_once(state / records.PREPARATION_CLAIM, records.preparation_record(asdict(binding)))
    old = os.umask(0o077)
    try:
        parent = state / 'combined-independent-witness'
        parent.mkdir(mode=0o700)
        (parent / 'fresh-custody-approval').mkdir(mode=0o700)
        for relative, (runtime, technical) in zip(records.GROUPS, public.GROUP_FLAGS, strict=True):
            check()
            folder = state / relative
            folder.mkdir(mode=0o700)
            (folder / 'output').mkdir(mode=0o700)
            identities = folder / 'identities'
            identities.mkdir(mode=0o700)
            for purpose in purposes(runtime, technical):
                check()
                key = identities / (purpose + '.pem')
                with key.open('xb') as stream:
                    subprocess.run(
                        ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072'],
                        stdout=stream,
                        stderr=subprocess.DEVNULL,
                        check=True,
                        timeout=60,
                    )
                key.chmod(0o600)
                pub = folder / (purpose + '.pub')
                with pub.open('xb') as stream:
                    subprocess.run(
                        ['openssl', 'pkey', '-in', str(key), '-pubout'],
                        stdout=stream,
                        stderr=subprocess.DEVNULL,
                        check=True,
                        timeout=15,
                    )
                pub.chmod(0o600)
            check()
            raw = subprocess.check_output(
                ['docker', *plan_command(**asdict(binding), checkout=checkout, runtime=runtime, technical=technical)],
                timeout=30,
            )
            finish._create_once(folder / 'intake.json', raw)
        check()
    finally:
        os.umask(old)
    raw_intakes = tuple(_read_private(state / relative / 'intake.json', 16384) for relative in records.GROUPS)
    return public.qualify_cohort(binding, raw_intakes, datetime.now(UTC))


def run_exchange(project, cluster, root):
    binding, checkout = finish.current_binding(project, cluster, retired=False)
    approved = _read_selection(binding)

    def check():
        if (
            finish.current_binding(project, cluster, retired=False) != (binding, checkout)
            or _read_selection(binding) != approved
        ):
            raise _deny()

    # Only the signed, full-identity host selection is accepted; no ambient
    # flag enables key prep or root-bearing work.
    check()
    if os.listdir(EXCHANGE) != [SELECTION]:
        raise _deny()
    value = prepare_public(binding, checkout, check)
    request = request_wire(value, approved[1])
    check()
    finish._create_once(EXCHANGE / REQUEST, request)
    while True:
        check()
        now = datetime.now(UTC)
        if public.qualify_cohort(binding, value.raw_intakes, now).fingerprint != value.fingerprint:
            raise _deny()
        if _read_private(EXCHANGE / REQUEST, REQUEST_LIMIT) != request or os.path.lexists(EXCHANGE / REFUSED):
            raise _deny()
        if os.path.lexists(EXCHANGE / RESPONSE):
            receipt = _read_private(EXCHANGE / RESPONSE, 4096)
            verify_approval(receipt, value, approved[2], now)
            check()
            if _read_private(EXCHANGE / RESPONSE, 4096) != receipt:
                raise _deny()
            return launch.launch_and_store(value, receipt, root)
        time.sleep(1)


def main():
    try:
        if len(sys.argv) != 3 or os.geteuid() != 1000 or sys.stdin.isatty():
            raise _deny()
        root = sys.stdin.buffer.read(4098)
        text = root.decode('ascii').removesuffix(chr(10))
        if (
            root != (text + chr(10)).encode('ascii')
            or not 1 <= len(text) <= 4096
            or not all(33 <= ord(c) <= 126 for c in text)
        ):
            raise _deny()
        run_exchange(sys.argv[1], sys.argv[2], text)
        print('FRESH_CUSTODY_INSTALLER_PENDING=PASS; native result fenced for canonical retirement')
    except Exception:
        raise SystemExit(
            'ABORT: protected native installer owner exchange refused; preserve target without retry'
        ) from None


if __name__ == '__main__':
    main()
