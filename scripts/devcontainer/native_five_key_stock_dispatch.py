"""Stock operator's fixed private child launch and public relay.

Only existing approved Development scope. The stock operator holds actual
lifecycle locks until native retirement and exact daemon cessation. It never
receives private recovery values or a root token. Failures retain the attempt.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import time
from hashlib import sha256

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_five_key_credential_sequence import qualify_request
from scripts.devcontainer.native_five_key_daemon_exec_transport import transport_mode
from scripts.devcontainer.native_five_key_stock_lifecycle import StockFiveKeyLifecycle, _decode_hex
from scripts.devcontainer.portable_docker import ROOT, VOLUME, source_path
from scripts.devcontainer.portable_native_setup_display import _scope, _utc
from scripts.devcontainer.portable_worker_custody_setup import _job, _read_private

LABEL = 'org.kaori.native-five-key-private'
STOCK = 'native-five-key-stock'
JOURNAL = 'native-five-key-journal'


def _deny():
    return ValueError('Protected stock five-key dispatch refused; preserve attempt')


def _name(lifecycle):
    return 'kaori-native-five-key-' + lifecycle._nonce[:32]


def expected_job_env(lifecycle):
    return [
        'APP_ENV=development',
        'KAORI_LOCAL_RECOVERY_TARGET=' + lifecycle.scope['project'],
        'KAORI_NATIVE_FIVE_KEY_PRIVATE_JOB=1',
        'KAORI_NATIVE_FIVE_KEY_INPUT_TRANSPORT=' + transport_mode(os.getenv('KAORI_PORTABLE_WSL_DISTRO', '')),
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        'PYTHONDONTWRITEBYTECODE=1',
        'FLASK_SKIP_DOTENV=1',
    ]


def _stock_names(lifecycle):
    # The existing single-slot path remains the default for the unchanged
    # short review. Only the explicit timed existing-Development path may
    # consider a separately approved descendant source.
    if 'offer_expires_at' not in getattr(lifecycle, 'begin', {}):
        return STOCK, JOURNAL
    _scope(lifecycle.scope)
    suffix = sha256(canonical(lifecycle.scope)).hexdigest()
    return STOCK + '-' + suffix, JOURNAL + '-' + suffix


def _history_directory(path):
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o700
        or info.st_uid != os.geteuid()
        or path.resolve(strict=True) != path
    ):
        raise _deny()
    return set(os.listdir(path))


def _prior_unstarted(lifecycle, stock, journal, suffix):
    # Only a fully recorded stopped pre-native stock reservation is eligible.
    # Any missing, partial, foreign or native-recovery journal remains held.
    if (_history_directory(stock) != {'claim.json', 'lease.json'}
            or _history_directory(journal) != {'root.pub'}):
        raise _deny()
    if _read_private(journal / 'root.pub', 65) != lifecycle.pin.hex().encode('ascii') + b'\n':
        raise _deny()
    claim_raw = _read_private(stock / 'claim.json', 65536)
    lease_raw = _read_private(stock / 'lease.json', 65536)
    claim, lease = json.loads(claim_raw), json.loads(lease_raw)
    shared = {'scope', 'offer_fingerprint', 'packet_fingerprint', 'lifecycle_ref', *offer.FLAGS}
    if (
        type(claim) is not dict or type(lease) is not dict
        or canonical(claim) != claim_raw or canonical(lease) != lease_raw
        or set(claim) != shared | {'schema', 'socket_nonce'}
        or set(lease) != shared | {'schema', 'project', 'owner_pin', 'permit_ref', 'expires_at'}
        or claim['schema'] != 'kaori.automation.native_five_key_stock_claim.v1'
        or lease['schema'] != 'kaori.automation.native_five_key_stock_lease.v1'
        or any(claim[k] != lease[k] for k in shared)
        or any(claim[f] is not False or lease[f] is not False for f in offer.FLAGS)
        or not all(offer._hex(claim[k]) for k in ('offer_fingerprint', 'packet_fingerprint', 'lifecycle_ref'))
        or not offer._hex(lease['permit_ref'])
        or re.fullmatch(r'[a-f0-9]{32}', claim['socket_nonce']) is None
        or lease['owner_pin'] != lifecycle.pin.hex()
        or lease['project'] != lifecycle.scope['project']
        or not _utc(lease['expires_at']) <= lifecycle._clock()
    ):
        raise _deny()
    previous = claim['scope']
    _scope(previous)
    if (
        previous['source'] == lifecycle.scope['source']
        or dict(previous, source=lifecycle.scope['source']) != lifecycle.scope
        or (suffix and sha256(canonical(previous)).hexdigest() != suffix)
    ):
        raise _deny()
    # An unrelated branch or stale/replaced key pin cannot authorize another
    # attempt. The actual source checkout must contain this historical ancestor.
    subprocess.run(
        ['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', previous['source'], lifecycle.scope['source']],
        check=True, capture_output=True, timeout=15,
    )


def qualify_stock_slot(lifecycle):
    """Read-only refusal gate, before the host presents any private wizard.

    Existing unstarted history stays byte-for-byte in place. Any evidence of
    native recovery, an incomplete pair, live child, or same source is HOLD.
    """
    try:
        lifecycle.current()
        state = lifecycle._state
        stock_name, journal_name = _stock_names(lifecycle)
        stock, journal = state / stock_name, state / journal_name
        if os.path.lexists(stock) or os.path.lexists(journal):
            raise _deny()
        names = os.listdir(state)
        if len(names) > 4096:
            raise _deny()
        pairs = {}
        for name in names:
            if not name.startswith((STOCK, JOURNAL)):
                continue
            match = re.fullmatch(r'(native-five-key-stock|native-five-key-journal)(?:-([a-f0-9]{64}))?', name)
            if match is None:
                raise _deny()
            pairs.setdefault(match.group(2) or '', {})[match.group(1)] = state / name
        if pairs and 'offer_expires_at' not in lifecycle.begin:
            raise _deny()
        for suffix, pair in pairs.items():
            if set(pair) != {STOCK, JOURNAL}:
                raise _deny()
            _prior_unstarted(lifecycle, pair[STOCK], pair[JOURNAL], suffix)
        # A stale daemon job may not be allowed to reach its native journal
        # concurrently with this generation. Scope the check to this project.
        if host._docker('ps', '-a', '-q', '--filter', 'network=' + lifecycle.scope['project'] + '_default',
                        '--filter', 'label=' + LABEL):
            raise _deny()
        lifecycle.current()
        return stock, journal
    except Exception:
        raise _deny() from None


def expected_child_mount_config(lifecycle, socket_nonce):
    if not re.fullmatch(r'[a-f0-9]{32}', socket_nonce):
        raise _deny()
    project = lifecycle.scope['project']
    stock_name, journal_name = _stock_names(lifecycle)
    rows = {}
    for name in ('app', 'scripts'):
        dest = '/workspace/kaori/' + name
        rows[dest] = dict(Type='bind', Source=source_path(lifecycle._checkout, name), Target=dest, ReadOnly=True)
    for relative, dest, readonly in (
        (journal_name, '/run/kaori/five-key-journal', False),
        (stock_name + '/lease.json', '/run/kaori/five-key-lease.json', True),
        ('public-ca.crt', '/run/kaori/operator-ca.crt', True),
    ):
        row = dict(
            Type='volume', Source=VOLUME, Target=dest, VolumeOptions=dict(NoCopy=True, Subpath=project + '/' + relative)
        )
        if readonly:
            row['ReadOnly'] = True
        rows[dest] = row
    dest = '/run/kaori/issuer-authority'
    rows[dest] = dict(
        Type='volume', Source=project + '-issuer-authority', Target=dest, ReadOnly=True, VolumeOptions=dict(NoCopy=True)
    )
    if transport_mode(os.getenv('KAORI_PORTABLE_WSL_DISTRO', '')) == 'unix-peer':
        dest = '/run/kaori/five-key-input'
        rows[dest] = dict(
            Type='bind', Source='/run/user/1000/kaori-five-key-input-' + socket_nonce, Target=dest, ReadOnly=True
        )
    return rows


def _env_map(values):
    if type(values) is not list or any(type(v) is not str or '=' not in v for v in values):
        raise _deny()
    rows = dict(v.split('=', 1) for v in values)
    if len(rows) != len(values):
        raise _deny()
    return rows


def qualify_child_config(value, lifecycle, socket_nonce, *, base_env):
    expected = expected_child_mount_config(lifecycle, socket_nonce)
    mounts = value['HostConfig']['Mounts']
    cfg = value['Config']
    expected_env = _env_map(base_env)
    expected_env.update(_env_map(expected_job_env(lifecycle)))
    if (
        type(mounts) is not list
        or len(mounts) != len(expected)
        or {m['Target']: m for m in mounts} != expected
        or cfg['Entrypoint'] != ['python']
        or cfg['Cmd'] != ['-B', '-m', 'scripts.devcontainer.native_five_key_private_job']
        or cfg['WorkingDir'] != '/workspace/kaori'
        or _env_map(cfg['Env']) != expected_env
        or any(k in expected_env for k in ('BAO_TOKEN', 'VAULT_TOKEN', 'DATABASE_URL', 'ADMIN_PASSWORD'))
    ):
        raise _deny()
    return True


def private_job_command(lifecycle, *, socket_nonce):
    if type(lifecycle) is not StockFiveKeyLifecycle or not re.fullmatch(r'[a-f0-9]{32}', socket_nonce):
        raise _deny()
    lifecycle.current()
    s = lifecycle.scope
    project = s['project']
    stock_name, journal_name = _stock_names(lifecycle)
    args = _job(project, lifecycle._checkout, network=project + '_default')
    args += [
        '--interactive',
        '--name',
        _name(lifecycle),
        '--label',
        LABEL + '=' + lifecycle._nonce,
        '--tmpfs',
        '/tmp:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000',
        '--mount',
        f'type=volume,source={VOLUME},volume-nocopy,volume-subpath={project}/{journal_name},target=/run/kaori/five-key-journal',
        '--mount',
        f'type=volume,source={VOLUME},volume-nocopy,volume-subpath={project}/{stock_name}/lease.json,target=/run/kaori/five-key-lease.json,readonly',
        '--mount',
        f'type=volume,source={VOLUME},volume-nocopy,volume-subpath={project}/public-ca.crt,target=/run/kaori/operator-ca.crt,readonly',
        '--mount',
        f'type=volume,source={project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
        *(['--mount', f'type=bind,source=/run/user/1000/kaori-five-key-input-{socket_nonce},target=/run/kaori/five-key-input,readonly']
          if transport_mode(os.getenv('KAORI_PORTABLE_WSL_DISTRO', '')) == 'unix-peer' else []),
        '--env',
        'APP_ENV=development',
        '--env',
        'KAORI_LOCAL_RECOVERY_TARGET=' + project,
        '--env',
        'KAORI_NATIVE_FIVE_KEY_PRIVATE_JOB=1',
        '--env',
        'KAORI_NATIVE_FIVE_KEY_INPUT_TRANSPORT=' + transport_mode(os.getenv('KAORI_PORTABLE_WSL_DISTRO', '')),
        '--env',
        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '--env',
        'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
        '--env',
        'PYTHONDONTWRITEBYTECODE=1',
        '--env',
        'FLASK_SKIP_DOTENV=1',
    ]
    return [*args, s['image'], '-B', '-m', 'scripts.devcontainer.native_five_key_private_job']


def _write_once(path, raw):
    if not 0 < len(raw) <= 65536:
        raise _deny()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    if _read_private(path, 65536) != raw:
        raise _deny()


def _reserve(lifecycle, packet, socket_nonce):
    lifecycle.qualify_packet(packet)
    state = lifecycle._state
    stock, journal = qualify_stock_slot(lifecycle)
    stock.mkdir(mode=0o700)
    journal.mkdir(mode=0o700)
    state_fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(state_fd)
    finally:
        os.close(state_fd)
    descriptor = lifecycle.presentation()
    claim = canonical(
        dict(
            schema='kaori.automation.native_five_key_stock_claim.v1',
            lifecycle_ref=descriptor['lifecycle_ref'],
            scope=descriptor['scope'],
            offer_fingerprint=descriptor['offer_fingerprint'],
            packet_fingerprint=sha256(packet).hexdigest(),
            socket_nonce=socket_nonce,
            **{f: False for f in offer.FLAGS},
        )
    )
    _write_once(stock / 'claim.json', claim)
    lease = canonical(
        dict(
            schema='kaori.automation.native_five_key_stock_lease.v1',
            **descriptor,
            packet_fingerprint=sha256(packet).hexdigest(),
        )
    )
    _write_once(stock / 'lease.json', lease)
    _write_once(journal / 'root.pub', lifecycle.pin.hex().encode('ascii') + b'\n')
    lifecycle.current()
    return stock, journal, claim, lease


def _child(lifecycle, socket_nonce):
    ident = host._docker('ps', '--no-trunc', '-q', '--filter', 'name=^/' + _name(lifecycle) + '$')
    if not host._hex(ident):
        raise _deny()
    row = json.loads(host._docker('inspect', '--type', 'container', ident))
    if type(row) is not list or len(row) != 1:
        raise _deny()
    value = row[0]
    image_env = json.loads(
        host._docker('image', 'inspect', '--format', '{{json .Config.Env}}', lifecycle.scope['image'])
    )
    qualify_child_config(value, lifecycle, socket_nonce, base_env=image_env)
    declared = expected_child_mount_config(lifecycle, socket_nonce)
    mounts = value['Mounts']
    mode = transport_mode(os.getenv('KAORI_PORTABLE_WSL_DISTRO', ''))
    expected = {
        '/run/kaori/five-key-journal': ('volume', True),
        '/run/kaori/five-key-lease.json': ('volume', False),
        '/run/kaori/issuer-authority': ('volume', False),
        '/run/kaori/operator-ca.crt': ('volume', False),
        '/workspace/kaori/app': ('bind', False),
        '/workspace/kaori/scripts': ('bind', False),
    }
    if mode == 'unix-peer':
        expected['/run/kaori/five-key-input'] = ('bind', False)
    if (
        type(mounts) is not list
        or len(mounts) != len(expected)
        or {m['Destination']: (m['Type'], m['RW']) for m in mounts} != expected
    ):
        raise _deny()
    if (
        value['Id'] != ident
        or value['Name'] != '/' + _name(lifecycle)
        or value['Image'] != lifecycle.scope['image']
        or value['Config']['Labels'].get(LABEL) != lifecycle._nonce
        or value['State']['Running'] is not True
        or type(value['State']['Pid']) is not int
        or value['State']['Pid'] <= 0
        or value['HostConfig']['ReadonlyRootfs'] is not True
        or value['HostConfig']['Privileged'] is not False
        or value['HostConfig']['CapDrop'] != ['ALL']
        or value['HostConfig']['CapAdd'] not in (None, [])
        or value['HostConfig']['SecurityOpt'] != ['no-new-privileges:true']
        or value['HostConfig']['PidMode'] not in ('', 'private')
        or value['Config']['User'] != '1000:1000'
        or set(value['NetworkSettings']['Networks']) != {lifecycle.scope['project'] + '_default'}
        or any('docker.sock' in m['Destination'] or 'root.key' in m['Destination'] for m in value['Mounts'])
        or any(
            v.split('=', 1)[0] in ('BAO_TOKEN', 'VAULT_TOKEN', 'ADMIN_PASSWORD', 'DATABASE_URL')
            for v in value['Config']['Env']
        )
    ):
        raise _deny()

    distro = os.getenv('KAORI_PORTABLE_WSL_DISTRO', '')
    for mount in mounts:
        declaration = declared[mount['Destination']]
        if declaration['Type'] == 'volume':
            if mount.get('Name') != declaration['Source'] or not mount.get('Source', '').endswith(
                '/volumes/' + declaration['Source'] + '/_data'
            ):
                raise _deny()
        else:
            actual = mount.get('Source', '')
            if actual != declaration['Source'] and (
                not distro
                or re.fullmatch(
                    r'/run/desktop/mnt/host/wsl/docker-desktop-bind-mounts/' + re.escape(distro) + r'/[a-f0-9]{64}',
                    actual,
                )
                is None
            ):
                raise _deny()
    paths = [
        '/workspace/kaori/app',
        '/workspace/kaori/scripts',
        '/run/kaori/five-key-journal',
        '/run/kaori/five-key-lease.json',
        '/run/kaori/operator-ca.crt',
    ]
    if mode == 'unix-peer':
        paths.append('/run/kaori/five-key-input/credential.sock')
    code = 'import os,json,sys;print(json.dumps([[os.stat(p).st_dev,os.stat(p).st_ino] for p in sys.argv[1:]]))'
    observed = json.loads(host._docker('exec', '--user', '1000:1000', ident, 'python', '-B', '-c', code, *paths))
    stock_name, journal_name = _stock_names(lifecycle)
    expected_paths = [
        ROOT / 'app',
        ROOT / 'scripts',
        lifecycle._state / journal_name,
        lifecycle._state / stock_name / 'lease.json',
        lifecycle._state / 'public-ca.crt',
    ]
    expected_stats = [[p.stat().st_dev, p.stat().st_ino] for p in expected_paths]
    if (
        type(observed) is not list
        or len(observed) != (6 if mode == 'unix-peer' else 5)
        or observed[:5] != expected_stats
        or (mode == 'unix-peer' and (
            type(observed[5]) is not list
            or len(observed[5]) != 2
            or any(type(v) is not int or v <= 0 for v in observed[5])
        ))
        or host._docker('exec', '--user', '1000:1000', ident, 'cat', '/run/kaori/issuer-authority/root.pub')
        != lifecycle.pin.hex()
    ):
        raise _deny()
    return value, observed[5] if mode == 'unix-peer' else None


def verify_native_retirement_records(lifecycle, journal, packet_row, receipt):
    """Independently read the durable result after daemon cessation."""
    try:
        ref = lifecycle.current()
        body = json.loads(_decode_hex(packet_row['offer_wire'], limit=offer.LIMIT))
        intent = packet_row['approval']['intent_fingerprint']
        name = 'native-five-key-' + sha256(canonical(lifecycle.scope)).hexdigest()
        recovery_claim = canonical(
            dict(
                schema='kaori.automation.native_five_key_lifecycle.v1',
                scope=lifecycle.scope,
                owner_pin=lifecycle.pin.hex(),
                packet_fingerprint=sha256(canonical(packet_row)).hexdigest(),
                offer_fingerprint=sha256(bytes.fromhex(packet_row['offer_wire'])).hexdigest(),
                intent_fingerprint=intent,
                approval_fingerprint=sha256(canonical(packet_row['approval'])).hexdigest(),
                lifecycle_ref=ref,
                issued_at=body['issued_at'],
                expires_at=body['expires_at'],
                **{flag: False for flag in offer.FLAGS},
            )
        )
        expected = {
            name + '.recovery.pending': recovery_claim,
            name + '.pending': canonical(
                dict(
                    schema='kaori.automation.native_five_key_intent.v1',
                    scope=lifecycle.scope,
                    intent_fingerprint=intent,
                )
            ),
            name + '.json': _decode_hex(receipt['result'], limit=16384),
            name + '.recovery.retired': canonical(receipt),
        }
        fd = issuer._directory_fd(journal)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if issuer._pin(fd) != lifecycle.pin or set(os.listdir(fd)) != {'root.pub', *expected}:
                raise _deny()
            if any(issuer._read(fd, path, 65536) != raw for path, raw in expected.items()):
                raise _deny()
        finally:
            os.close(fd)
        if lifecycle.current() != ref:
            raise _deny()
        return True
    except Exception:
        raise _deny() from None


def _retired_public(receipt, lifecycle, packet_row):
    if (
        type(receipt) is not dict
        or set(receipt)
        != {'schema', 'lifecycle_ref', 'intent_fingerprint', 'result', 'temporary_authority', 'operator_authority'}
        or receipt['schema'] != 'kaori.automation.native_five_key_recovery_retirement.v1'
        or receipt['lifecycle_ref'] != lifecycle.local()
        or receipt['temporary_authority'] != 'retired'
        or receipt['operator_authority'] != 'retired'
        or receipt['intent_fingerprint'] != packet_row['approval']['intent_fingerprint']
    ):
        raise _deny()
    raw = _decode_hex(receipt['result'], limit=16384)
    body = json.loads(raw)
    if (
        type(body) is not dict
        or canonical(body) != raw
        or set(body)
        != {
            'schema',
            'intent_fingerprint',
            'authority',
            'provider_keys',
            *offer.FLAGS,
        }
        or body['schema'] != 'kaori.automation.native_five_key_result.v1'
        or body['intent_fingerprint'] != receipt['intent_fingerprint']
        or any(body[f] is not False for f in offer.FLAGS)
        or type(body['provider_keys']) is not dict
        or set(body['provider_keys']) != set(offer.KEYS[1:])
    ):
        raise _deny()
    return receipt


def _qualify_frame(frame, lifecycle, packet_row, sequence):
    if type(frame) is not dict or set(frame) != {'op', 'argument'}:
        raise _deny()
    op, arg = frame['op'], frame['argument']
    if op == 'review':
        if arg != lifecycle.begin['offer_fingerprint']:
            raise _deny()
    elif op == 'lifecycle-proof':
        if arg != lifecycle.local():
            raise _deny()
    elif op in ('intent', 'batch-approval'):
        if arg is not None:
            raise _deny()
    elif op == 'sign-phase':
        if type(arg) is not dict or set(arg) != {'phase', 'payload'} or arg['phase'] not in ('authority', 'provider'):
            raise _deny()
        payload = _decode_hex(arg['payload'], limit=4096)
        value = json.loads(payload)
        if type(value) is not dict or canonical(value) != payload or value.get('scope') != lifecycle.scope:
            raise _deny()
    elif op == 'credential-request':
        request = native._read_request(_decode_hex(arg, limit=native.MAX_REQUEST))
        qualify_request(
            request,
            scope=lifecycle.scope,
            offer_fingerprint=lifecycle.begin['offer_fingerprint'],
            lifecycle_ref=lifecycle.local(),
            sequence=sequence,
        )
        return request
    else:
        raise _deny()
    return None


def _qualify_response(frame, response, lifecycle, packet_row, request):
    op = frame['op']
    if op == 'review':
        if response != {'offer_wire': packet_row['offer_wire'], 'approval': packet_row['approval']}:
            raise _deny()
    elif op == 'intent':
        if response != canonical(packet_row).hex():
            raise _deny()
    elif op in ('batch-approval', 'lifecycle-proof'):
        payload = native._verify_envelope(_decode_hex(response, limit=4096), lifecycle.pin)
        schema = (
            'kaori.automation.native_five_key_approval.v1'
            if op == 'batch-approval'
            else 'kaori.automation.native_five_key_lifecycle.v1'
        )
        if (
            payload.get('schema') != schema
            or payload.get('scope') != lifecycle.scope
            or payload.get('intent_fingerprint') != packet_row['approval']['intent_fingerprint']
        ):
            raise _deny()
        if op == 'lifecycle-proof' and (
            payload.get('lifecycle_ref') != lifecycle.local()
            or payload.get('packet_fingerprint') != sha256(canonical(packet_row)).hexdigest()
        ):
            raise _deny()
    elif op == 'sign-phase':
        signature = _decode_hex(response, limit=64)
        if len(signature) != 64:
            raise _deny()
        payload = json.loads(bytes.fromhex(frame['argument']['payload']))
        if native._verify_envelope(canonical(dict(payload=payload, signature=response)), lifecycle.pin) != payload:
            raise _deny()
    elif op == 'credential-request':
        expected = dict(
            schema='kaori.automation.native_five_key_input_ready.v1',
            request_sha256=sha256(native._wire(request)).hexdigest(),
            ready=True,
            **{f: False for f in offer.FLAGS},
        )
        if response != expected:
            raise _deny()
    return response


def run_stock_five_key_install(begin, *, checkout, exchange, clock):
    """A stock operator action; exchange handles only typed public host frames.

    The caller already owns the actual portable locks. The host's private UI
    starts an independently qualified AF_UNIX input server; credentials are
    read by the child and never relayed here.
    """
    process = None
    frames = None
    lifecycle = StockFiveKeyLifecycle(begin, checkout=checkout, clock=clock)
    active_op = None

    def nested(request):
        if (
            type(request) is not dict
            or set(request) != {'op', 'lifecycle_ref'}
            or request['lifecycle_ref'] != lifecycle.local()
        ):
            raise _deny()
        op = request['op']
        if op == 'lifecycle':
            return lifecycle.local()
        if op == 'native-peer' and active_op == 'credential-request':
            value, socket_identity = _child(lifecycle, socket_nonce)
            return dict(
                container=value['Id'],
                image=value['Image'],
                pid=value['State']['Pid'],
                nonce=lifecycle._nonce,
                socket_identity=socket_identity,
                lifecycle_ref=lifecycle.local(),
                transport=transport_mode(os.getenv('KAORI_PORTABLE_WSL_DISTRO', '')),
            )
        if op == 'network-authority' and active_op == 'sign-phase' and frames is not None:
            frames.send({'native-read': request})
            reply = frames.receive()
            if type(reply) is not dict or set(reply) != {'native-value'}:
                raise _deny()
            row = reply['native-value']
            if row is not None and (
                type(row) is not dict
                or set(row) != {'public_key', 'authority_ref', 'source_fingerprint'}
                or not all(offer._hex(v) for v in row.values())
            ):
                raise _deny()
            return row
        raise _deny()

    try:
        qualify_stock_slot(lifecycle)
        packet = _decode_hex(exchange('five-key-packet', lifecycle.presentation(), nested), limit=65536)
        packet_row = lifecycle.qualify_packet(packet)
        socket_nonce = exchange('five-key-input-ready', lifecycle.presentation(), nested)
        if type(socket_nonce) is not str or re.fullmatch(r'[a-f0-9]{32}', socket_nonce) is None:
            raise _deny()
        stock, journal, claim, lease = _reserve(lifecycle, packet, socket_nonce)
        args = private_job_command(lifecycle, socket_nonce=socket_nonce)
        process = subprocess.Popen(
            ['docker', *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        remaining = (_utc(begin['expires_at']) - clock()).total_seconds()
        if remaining <= 0:
            raise _deny()
        frames = host._Frames(process, time.monotonic() + remaining)
        frames.send({'packet': packet.hex()})
        sequence = 1
        while True:
            lifecycle.local()
            value = frames.receive()
            if type(value) is not dict:
                raise _deny()
            if set(value) == {'result'}:
                if sequence != len(native.FIVE_KEY_STEPS) + 1:
                    raise _deny()
                receipt = _retired_public(value['result'], lifecycle, packet_row)
                break
            if set(value) != {'frame'}:
                raise _deny()
            frame = value['frame']
            request = _qualify_frame(frame, lifecycle, packet_row, sequence)
            active_op = frame['op']
            # Exact current stock source/permit on critical requests; cheap
            # actual lock checks on repeated committed actor readbacks.
            if active_op != 'review':
                lifecycle.current()
                _child(lifecycle, socket_nonce)
            response = exchange('five-key-native', frame, nested)
            frames.send({'value': _qualify_response(frame, response, lifecycle, packet_row, request)})
            if request is not None:
                sequence += 1
            active_op = None
        process.stdin.close()
        if process.wait(timeout=30) != 0 or frames.buffer or process.stdout.read(1):
            raise _deny()
        if host._docker('ps', '-a', '--no-trunc', '-q', '--filter', 'name=^/' + _name(lifecycle) + '$'):
            raise _deny()
        lifecycle.current()
        verify_native_retirement_records(lifecycle, journal, packet_row, receipt)
        result_ref = sha256(canonical(receipt)).hexdigest()
        if exchange('five-key-retired-result', receipt, nested) != result_ref:
            raise _deny()
        if _read_private(stock / 'claim.json', 65536) != claim or _read_private(stock / 'lease.json', 65536) != lease:
            raise _deny()
        _write_once(stock / 'retired.json', canonical(receipt))
        lifecycle.current()
        return dict(state='private-recovery-retired', result_fingerprint=result_ref, **{f: False for f in offer.FLAGS})
    except (Exception, KeyboardInterrupt):
        if process is not None and process.poll() is None:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=300)
            except subprocess.TimeoutExpired:
                raise _deny() from None
        raise _deny() from None
    finally:
        if process is not None:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            if process.stdout is not None:
                process.stdout.close()
