"""Protected host service pipe for the fixed portable native setup operation.

The host retains its existing signer, approvals and independently authenticated
public source read ports. Only an exact approved catalog/package or a
read-only preparation request crosses the operator pipe. The operator holds
the deployment lifecycle locks and owns its actual public volume mount probes.
No general command, credential, private key, source selection or live
admission is available through this transport.
"""

from __future__ import annotations

import base64
import os
import runpy
import secrets
import subprocess
import time
from dataclasses import fields
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer.combined_native_setup_launch import CATALOG_PHASES, validate_native_setup_request
from scripts.devcontainer.fresh_native_custody_exchange import _time

ROOT = Path(__file__).resolve().parents[2]
LABEL = 'org.kaori.native-source-owner-setup'
PHASES = CATALOG_PHASES | {'publish-package'}
READS = host.READ_OPS - {'custody', 'roles', 'deployment', 'full_base_context'}


def _deny():
    return ValueError('Protected native source owner operation incomplete; preserve attempt')


def _qualify_request(request):
    validate_native_setup_request(request)
    if request['phase'] not in PHASES:
        raise _deny()


def _current(request, ports, clock):
    if (
        type(ports) is not host.ProtectedNativeSetupHostPorts
        or not all(callable(getattr(ports, f.name)) for f in fields(ports))
        or not _time(request['issued_at']) <= clock() < _time(request['expires_at'])
    ):
        raise _deny()
    context = host.require_current_context(request, ports)
    if not _time(request['issued_at']) <= clock() < _time(request['expires_at']):
        raise _deny()
    return context


def qualify_owner_read(frame, *, allow_deployment=False):
    if frame == {'op': 'current_context', 'argument': None}:
        return 'current_context', None
    if allow_deployment and frame == {'op': 'deployment', 'argument': None}:
        return 'deployment', None
    op, argument = host.qualify_host_read_request(frame)
    if op not in READS | {'pin'}:
        raise _deny()
    return op, argument


def owner_readback(request, ports, frame, *, clock, read_deployment=None, expected_deployment=None):
    _qualify_request(request)
    context = _current(request, ports, clock)
    op, argument = qualify_owner_read(frame, allow_deployment=callable(read_deployment))
    if op == 'current_context':
        return context  # Fresh exact read; no action occurs between the guard and its return.
    if op == 'deployment':
        value = offer.qualify_deployment_context(read_deployment(), scope=request['scope'], now=clock())
        if request['phase'] != 'prepare-package' or value != expected_deployment:
            raise _deny()
    elif op in context:
        value = context[op]
    elif op == 'owner':
        root, excluded = ports.read_owner_authorities()
        if (
            type(root) is not bytes
            or len(root) != 32
            or type(excluded) is not tuple
            or any(type(k) is not bytes or len(k) != 32 for k in excluded)
        ):
            raise _deny()
        value = [root.hex(), [k.hex() for k in excluded]]
    elif op == 'pin':
        value = ports.read_native_pin(argument)
        if value is not None and (
            type(value) is not dict
            or set(value) != {'public_key', 'authority_ref'}
            or not all(host._hex(value[k]) for k in value)
        ):
            raise _deny()
    else:
        value = getattr(ports, 'read_' + op.replace('policy', 'policy_generation'))()
        if value is not None and not host._hex(value):
            raise _deny()
    _current(request, ports, clock)
    return value


def qualify_owner_operation_result(request, result):
    _qualify_request(request)
    expected = (
        request
        if request['phase'] in CATALOG_PHASES
        else dict(
            request,
            phase='read-installed-package',
            package_wire=None,
        )
    )
    return host.qualify_native_setup_result(expected, result)


def metadata_workload_expected(request, purpose, owner, *, now):
    from scripts.devcontainer.combined_native_source_host_signer import _validate_catalog
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.managed_native_owner_registration import PURPOSES, provider_reference

    _qualify_request(request)
    if request['phase'] != 'prepare-package' or type(purpose) is not str or purpose not in PURPOSES:
        raise _deny()
    if not _time(request['issued_at']) <= now < _time(request['expires_at']):
        raise _deny()
    wire = bytes.fromhex(request['catalog_wire'])
    if sha256(wire).hexdigest() != request['catalog_fingerprint']:
        raise _deny()
    catalog = _verify_envelope(wire, owner)
    _validate_catalog(catalog, request['scope'], owner, now)
    source = catalog['sources'][purpose]
    if (
        source.get('state') != 'registered'
        or source.get('authority_ref') != provider_reference(request['scope'], purpose)
        or not _time(catalog['issued_at'])
        <= _time(request['issued_at'])
        < _time(request['expires_at'])
        <= _time(catalog['expires_at'])
    ):
        raise _deny()
    return dict(
        scope=request['scope'], purpose=purpose, catalog_fingerprint=request['catalog_fingerprint'], source=source
    )


def qualify_metadata_workload_result(result):
    try:
        if (
            type(result) is not dict
            or set(result) != {'public_key', 'workload_public_sha256'}
            or not host._hex(result['workload_public_sha256'])
            or type(result['public_key']) is not str
            or not 0 < len(result['public_key']) <= 4096
        ):
            raise _deny()
        pem = result['public_key'].encode('ascii')
        lines = pem.splitlines()
        if (
            not pem.endswith(b'\n')
            or lines[0] != b'-----BEGIN PUBLIC KEY-----'
            or lines[-1] != b'-----END PUBLIC KEY-----'
        ):
            raise _deny()
        der = base64.b64decode(b''.join(lines[1:-1]), validate=True)
        if not 0 < len(der) <= 1024 or sha256(der).hexdigest() != result['workload_public_sha256']:
            raise _deny()
        checked = subprocess.run(
            ['openssl', 'pkey', '-pubin', '-text_pub', '-noout'], input=pem, capture_output=True, timeout=10
        )
        if (
            checked.returncode
            or not checked.stdout.startswith(b'Public-Key: (3072 bit)')
            or b'Modulus:' not in checked.stdout
            or b'Exponent:' not in checked.stdout
        ):
            raise _deny()
        return result
    except Exception:
        raise _deny() from None


def source_generation_expected(request, owner, *, now):
    from scripts.devcontainer.combined_native_source_host_signer import _validate_catalog
    from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
    from scripts.devcontainer.managed_native_owner_registration import PURPOSES

    _qualify_request(request)
    if request['phase'] != 'prepare-package':
        raise _deny()
    catalog = _verify_envelope(bytes.fromhex(request['catalog_wire']), owner)
    _validate_catalog(catalog, request['scope'], owner, now)
    registered = tuple(p for p in sorted(PURPOSES) if catalog['sources'][p]['state'] == 'registered')
    if not registered:
        raise _deny()
    for purpose in registered:
        metadata_workload_expected(request, purpose, owner, now=now)
    return registered


def qualify_source_generation_result(request, result):
    from scripts.devcontainer.combined_native_setup_host_mounts import source_generation_leaves

    expected = dict(
        state='generation_directories_prepared',
        catalog_fingerprint=request['catalog_fingerprint'],
        leaf_count=len(source_generation_leaves(request)),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    if type(result) is not dict or result != expected:
        raise _deny()
    return expected


def _stop(process, *, context, name, nonce, image):
    if process.poll() is not None:
        return
    try:
        process.stdin.close()
    except OSError:
        pass
    try:
        process.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    args = ['docker', '--context', context]
    probe = subprocess.run(
        [
            *args,
            'inspect',
            '--type',
            'container',
            '--format',
            '{{.Name}}|{{.Image}}|{{.Id}}|{{index .Config.Labels "' + LABEL + '"}}',
            name,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if probe.returncode == 0:
        observed, found_image, ident, found_nonce = probe.stdout.strip().split('|')
        if observed != '/' + name or found_image != image or found_nonce != nonce or not host._hex(ident):
            raise _deny()
        subprocess.run([*args, 'rm', '-f', ident], check=True, capture_output=True, timeout=30)
    process.wait(timeout=15)


def invoke_native_setup_operator(
    request,
    *,
    ports,
    clock,
    read_deployment=None,
    metadata_purpose=None,
    metadata_read_only=False,
    workload_kind='metadata',
    prepare_generation=False,
):
    """Fixed installed operator from the exact existing trusted host checkout.

    The independently activated managed owner must supply the ports and the
    already reviewed approval. This function never builds an operator, creates
    a state volume, signs a package, installs a service or chooses providers.
    Local metadata workload preparation is limited to an exact registered catalog source; no native role is enrolled.
    """
    process = None
    nonce = secrets.token_hex(16)
    try:
        if os.name != 'posix':
            raise _deny()
        _qualify_request(request)
        _current(request, ports, clock)
        if read_deployment is not None and (not callable(read_deployment) or request['phase'] != 'prepare-package'):
            raise _deny()
        metadata = None
        generation = None
        if type(prepare_generation) is not bool or (
            prepare_generation and (metadata_purpose is not None or read_deployment is not None)
        ):
            raise _deny()
        if prepare_generation:
            generation = source_generation_expected(request, ports.read_owner_authorities()[0], now=clock())
        if (
            type(metadata_read_only) is not bool
            or workload_kind not in ('metadata', 'signer')
            or ((metadata_read_only or workload_kind != 'metadata') and metadata_purpose is None)
        ):
            raise _deny()
        if metadata_purpose is not None:
            if read_deployment is not None:
                raise _deny()
            metadata = metadata_workload_expected(
                request, metadata_purpose, ports.read_owner_authorities()[0], now=clock()
            )
        deployment = (
            offer.qualify_deployment_context(read_deployment(), scope=request['scope'], now=clock())
            if read_deployment is not None
            else None
        )
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        context, socket, identity, source = portable['preflight']()
        scope = request['scope']
        if scope['project'] != 'kaori-dev-fresh-vscode-' + identity[:16] or scope['source'] != source:
            raise _deny()
        tag = 'kaori-dev-portable-operator:' + source
        cmd = ['docker', '--context', context]
        record = (
            subprocess.check_output(
                [
                    *cmd,
                    'image',
                    'inspect',
                    '--format',
                    '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}',
                    tag,
                ],
                text=True,
                timeout=20,
            )
            .strip()
            .split('|')
        )
        if (
            len(record) != 2
            or not record[0].startswith('sha256:')
            or not host._hex(record[0][7:])
            or record[1] != source
        ):
            raise _deny()
        image = record[0]
        volume = portable['STATE_VOLUME']
        if (
            subprocess.check_output(
                [*cmd, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', volume],
                text=True,
                timeout=15,
            ).strip()
            != portable['VOLUME_LABEL'].split('=', 1)[1]
        ):
            raise _deny()
        args = portable['operator_args'](socket, identity, image, 'native-source-owner-setup')
        name = 'kaori-portable-operator-' + identity[:16]
        if args[args.index('--name') + 1] != name or '--tty' in args or '--interactive' not in args:
            raise _deny()
        args[1:1] = ['--pull', 'never', '--log-driver', 'none', '--label', LABEL + '=' + nonce]
        _current(request, ports, clock)
        process = subprocess.Popen(
            [*cmd, *args], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        window = min(1200, (_time(request['expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = host._Frames(process, time.monotonic() + window)
        if generation is not None:
            frames.send({'request': request, 'prepare_generation': True})
        elif metadata is not None:
            frames.send(
                {
                    'request': request,
                    'metadata_purpose': metadata_purpose,
                    'metadata_read_only': metadata_read_only,
                    **({'workload_kind': 'signer'} if workload_kind == 'signer' else {}),
                }
            )
        else:
            frames.send(request if deployment is None else {'request': request, 'publish_review': True})
        while True:
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                raw = row['result']
                if generation is not None:
                    result = qualify_source_generation_result(request, raw)
                    if (
                        source_generation_expected(request, ports.read_owner_authorities()[0], now=clock())
                        != generation
                    ):
                        raise _deny()
                elif metadata is not None:
                    result = qualify_metadata_workload_result(raw)
                    if (
                        metadata_workload_expected(
                            request, metadata_purpose, ports.read_owner_authorities()[0], now=clock()
                        )
                        != metadata
                    ):
                        raise _deny()
                elif deployment is not None:
                    if type(raw) is not dict or not host._hex(raw.get('offer_fingerprint')):
                        raise _deny()
                    result = qualify_owner_operation_result(
                        request, {k: v for k, v in raw.items() if k != 'offer_fingerprint'}
                    )
                    if (
                        read_deployment() != deployment
                        or sha256(offer.build_review_offer(request, result, deployment, now=clock())).hexdigest()
                        != raw['offer_fingerprint']
                    ):
                        raise _deny()
                    result = dict(result, offer_fingerprint=raw['offer_fingerprint'])
                else:
                    result = qualify_owner_operation_result(request, raw)
                _current(request, ports, clock)
                process.stdin.close()
                if process.wait(timeout=20) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                _current(request, ports, clock)
                if portable['preflight']() != (context, socket, identity, source):
                    raise _deny()
                return result
            if generation is not None:
                op, arg = qualify_owner_read(row)
                if (
                    op not in ('scope', 'owner', 'catalog_fingerprint', 'catalog_approval', 'current_context')
                    or arg is not None
                    or source_generation_expected(request, ports.read_owner_authorities()[0], now=clock()) != generation
                ):
                    raise _deny()
            if metadata is not None:
                op, arg = qualify_owner_read(row)
                if (
                    op not in ('scope', 'owner', 'catalog_fingerprint', 'catalog_approval', 'current_context')
                    or arg is not None
                ):
                    raise _deny()
                if (
                    metadata_workload_expected(
                        request, metadata_purpose, ports.read_owner_authorities()[0], now=clock()
                    )
                    != metadata
                ):
                    raise _deny()
            frames.send(
                {
                    'value': owner_readback(
                        request,
                        ports,
                        row,
                        clock=clock,
                        read_deployment=read_deployment,
                        expected_deployment=deployment,
                    )
                }
            )
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            _stop(process, context=context, name=name, nonce=nonce, image=image)
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            if process.stdout is not None:
                process.stdout.close()
