"""Fixed public-only pre-key review pipe for the installed portable owner.

The stock operator can prepare or publish only the redacted mailbox. It cannot
create keys, grant access, sign, select a provider, or run a general command.
"""

import json
from datetime import timedelta
from hashlib import sha256

from scripts.devcontainer import combined_native_review_mailbox as mailbox
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _scope, _utc

PREPARE = 'prepare-five-key-mailbox'
PUBLISH = 'publish-five-key-review'
PUBLISH_LEGACY = 'publish-existing-development-five-key-review'


def _deny():
    return ValueError('Protected five-key public review refused; preserve attempt')


def qualify_request(request, *, now):
    try:
        if (
            type(request) is not dict
            or request.get('operation') not in (PREPARE, PUBLISH, PUBLISH_LEGACY)
            or set(request)
            != (
                {'operation', 'scope', 'issued_at', 'expires_at', 'intent_wire'}
                | ({'legacy_selection_wire', 'legacy_binding'} if request['operation'] == PUBLISH_LEGACY else set())
            )
        ):
            raise _deny()
        _scope(request['scope'])
        issued, expires = _utc(request['issued_at']), _utc(request['expires_at'])
        if not issued <= now < expires:
            raise _deny()
        if request['operation'] != PUBLISH_LEGACY and expires > issued + timedelta(minutes=15):
            raise _deny()
        wire = request['intent_wire']
        if request['operation'] == PREPARE:
            if wire is not None:
                raise _deny()
        else:
            if type(wire) is not str or not 0 < len(wire) <= 32768:
                raise _deny()
            raw = bytes.fromhex(wire)
            if raw.hex() != wire:
                raise _deny()
            data = json.loads(raw)
            if canonical(data) != raw or any(data[k] != request[k] for k in ('scope', 'issued_at', 'expires_at')):
                raise _deny()
            approval_expires = _utc(data['approval_expires_at']) if 'approval_expires_at' in data else None
            if (approval_expires is not None and request['operation'] != PUBLISH_LEGACY
                    or not offer.valid_window(issued, expires, approval_expires)
                    or approval_expires is not None and not now < approval_expires):
                raise _deny()
        if request['operation'] == PUBLISH_LEGACY:
            offer.qualify_legacy_binding(request['legacy_binding'])
            value = request['legacy_selection_wire']
            if type(value) is not str or not 0 < len(value) <= 8192 or bytes.fromhex(value).hex() != value:
                raise _deny()
        return json.loads(canonical(request))
    except Exception:
        raise _deny() from None


def _current(request, read_owner, clock):
    if qualify_request(request, now=clock()) != request or read_owner('scope', None) != request['scope']:
        raise _deny()
    deployment = dict(
        offer.qualify_deployment_context(read_owner('deployment', None), scope=request['scope'], now=clock())
    )
    if _utc(request['expires_at']) > _utc(deployment['expires_at']):
        raise _deny()
    if request['operation'] in (PUBLISH, PUBLISH_LEGACY):
        if read_owner('key-intent', None) != request['intent_wire']:
            raise _deny()
        raw = offer.build_key_offer_from_intent_wire(
            bytes.fromhex(request['intent_wire']), deployment, now=clock(), legacy_binding=request.get('legacy_binding')
        )
        if request['operation'] == PUBLISH_LEGACY:
            from scripts.devcontainer import native_existing_custody_selection as legacy

            if read_owner('legacy-selection', None) != request['legacy_selection_wire']:
                raise _deny()
            legacy.qualify_wire(bytes.fromhex(request['legacy_selection_wire']), raw, now=clock())
    else:
        raw = None
    return deployment, raw


def _current_frozen(request, read_owner, clock, baseline):
    """Host-only adjacent orchestration read; never an operator mutation guard.

    The immutable intent was already independently derived for ``baseline``.
    Recheck request expiry, current scope/deployment and exact legacy selection
    without another native cohort traversal. The operator still independently
    derives live intent before staging and before canonical commit, and the
    host rederives it after actual process cessation. Never expose this reader
    as an operator frame handler.
    """
    def frozen(op, arg):
        if op == 'key-intent' and arg is None:
            return request['intent_wire']
        return read_owner(op, arg)

    observed = _current(request, frozen, clock)
    if observed != baseline:
        raise _deny()
    return observed


def expected_result(request, raw):
    if request['operation'] == PREPARE:
        return dict(state='mailbox_prepared', execution_authorized=False, mutation_authorized=False)
    return dict(
        state='approval_required',
        offer_fingerprint=sha256(raw).hexdigest(),
        **{flag: False for flag in offer.FLAGS},
        **(
            {'legacy_selection_ref': sha256(bytes.fromhex(request['legacy_selection_wire'])).hexdigest()}
            if request['operation'] == PUBLISH_LEGACY
            else {}
        ),
    )


def run_mailbox_request(request, *, checkout, read_owner, clock):
    """The portable caller must hold the canonical lifecycle locks."""
    try:
        request = qualify_request(request, now=clock())
        deployment, raw = _current(request, read_owner, clock)

        def current():
            observed = _current(request, read_owner, clock)
            if observed != (deployment, raw):
                raise _deny()
            return observed

        def read_scope():
            current()
            return request['scope']

        def read_context():
            refreshed_deployment, _ = current()
            return bytes.fromhex(request['intent_wire']), refreshed_deployment

        if request['operation'] == PREPARE:
            result = mailbox.prepare_five_key_review_mailbox(
                scope=request['scope'],
                checkout=checkout,
                read_scope=read_scope,
                clock=clock,
                expires_at=_utc(request['expires_at']),
            )
            if result != expected_result(request, raw):
                raise _deny()
        else:
            digest = mailbox.publish_five_key_review(
                bytes.fromhex(request['intent_wire']),
                checkout=checkout,
                read_current_context=read_context,
                clock=clock,
                **(
                    {
                        'legacy_selection_wire': bytes.fromhex(request['legacy_selection_wire']),
                        'legacy_binding': request['legacy_binding'],
                    }
                    if request['operation'] == PUBLISH_LEGACY
                    else {}
                ),
            )
            if digest != sha256(raw).hexdigest():
                raise _deny()
        current()
        return expected_result(request, raw)
    except Exception:
        raise _deny() from None


def owner_reader(request, *, read_scope, read_deployment, read_prepared, clock, read_legacy_selection=None):
    """Host pipe readback; only the typed freshly prepared private intent may cross."""
    request = qualify_request(request, now=clock())
    if (
        request['operation'] == PREPARE
        and read_prepared is not None
        or (request['operation'] == PUBLISH_LEGACY) != callable(read_legacy_selection)
    ):
        raise _deny()
    deployment = dict(offer.qualify_deployment_context(read_deployment(), scope=request['scope'], now=clock()))

    def reader(op, arg):
        if arg is not None or op not in ('scope', 'deployment', 'key-intent', 'legacy-selection'):
            raise _deny()
        if (
            qualify_request(request, now=clock()) != request
            or read_scope() != request['scope']
            or offer.qualify_deployment_context(read_deployment(), scope=request['scope'], now=clock()) != deployment
            or _utc(request['expires_at']) > _utc(deployment['expires_at'])
        ):
            raise _deny()
        if op == 'scope':
            return dict(request['scope'])
        if op == 'deployment':
            return dict(deployment)
        if op == 'legacy-selection':
            if (
                request['operation'] != PUBLISH_LEGACY
                or read_legacy_selection().hex() != request['legacy_selection_wire']
            ):
                raise _deny()
            return request['legacy_selection_wire']
        if request['operation'] not in (PUBLISH, PUBLISH_LEGACY) or not callable(read_prepared):
            raise _deny()
        from scripts.devcontainer.native_five_key_review import PreparedFiveKeyOffer, public_intent_wire

        prepared = read_prepared()
        if type(prepared) is not PreparedFiveKeyOffer:
            raise _deny()
        raw = public_intent_wire(prepared.intent)
        if (
            raw.hex() != request['intent_wire']
            or offer.build_key_offer_from_intent_wire(
                raw, deployment, now=clock(), legacy_binding=request.get('legacy_binding')
            )
            != prepared.offer_wire
            or read_scope() != request['scope']
            or read_deployment() != deployment
        ):
            raise _deny()
        return raw.hex()

    return reader


def cleanup_mailbox_operator(process, *, context, name, nonce, image):
    """Retire the exact attempt and independently verify daemon cessation.

    An attached Docker client exiting is not proof that the daemon removed
    its operator. A surviving owned container makes the outcome uncertain,
    even when cleanup succeeds. Never remove a different attempt.
    """
    import re
    import subprocess

    from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, _stop

    args = ['docker', '--context', context]

    def inventory():
        result = subprocess.run(
            [*args, 'ps', '-a', '--no-trunc', '--filter', 'name=^/' + name + '$', '--format', '{{.ID}}|{{.Names}}'],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if result.returncode != 0:
            raise _deny()
        return result.stdout.strip().splitlines() if result.stdout.strip() else []

    try:
        try:
            _stop(process, context=context, name=name, nonce=nonce, image=image)
        finally:
            rows = inventory()
            if rows:
                if len(rows) != 1:
                    raise _deny()
                ident, found_name = rows[0].split('|')
                if found_name != name or re.fullmatch(r'[a-f0-9]{64}', ident) is None:
                    raise _deny()
                found = subprocess.run(
                    [
                        *args,
                        'inspect',
                        '--type',
                        'container',
                        '--format',
                        '{{.Name}}|{{.Image}}|{{.Id}}|{{index .Config.Labels "' + LABEL + '"}}',
                        ident,
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )
                if found.returncode != 0 or found.stdout.strip().split('|') != ['/' + name, image, ident, nonce]:
                    raise _deny()
                subprocess.run([*args, 'rm', '-f', ident], check=True, capture_output=True, timeout=30)
                if inventory():
                    raise _deny()
                raise _deny()  # successful repair cannot make the previous result certain
    except Exception:
        raise _deny() from None


def invoke_mailbox_operator(request, *, read_scope, read_deployment, read_prepared, clock, read_legacy_selection=None):
    """Use only the stock source-bound, networkless portable operator pipe."""
    import os
    import runpy
    import secrets
    import subprocess
    import time

    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, ROOT

    process = None
    nonce = secrets.token_hex(16)
    try:
        if os.name != 'posix':
            raise _deny()
        request = qualify_request(request, now=clock())
        read_owner = owner_reader(
            request,
            read_scope=read_scope,
            read_deployment=read_deployment,
            read_prepared=read_prepared,
            clock=clock,
            read_legacy_selection=read_legacy_selection,
        )
        baseline = _current(request, read_owner, clock)
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        context, socket, identity, source = portable['preflight']()
        scope = request['scope']
        name = 'kaori-portable-operator-' + identity[:16]
        if scope['project'] != 'kaori-dev-fresh-vscode-' + identity[:16] or scope['source'] != source:
            raise _deny()
        cmd = ['docker', '--context', context]
        record = (
            subprocess.check_output(
                [
                    *cmd,
                    'image',
                    'inspect',
                    '--format',
                    '{{.Id}}|{{index .Config.Labels "org.opencontainers.image.revision"}}',
                    'kaori-dev-portable-operator:' + source,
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
        if (
            subprocess.check_output(
                [*cmd, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', portable['STATE_VOLUME']],
                text=True,
                timeout=15,
            ).strip()
            != portable['VOLUME_LABEL'].split('=', 1)[1]
        ):
            raise _deny()
        args = portable['operator_args'](socket, identity, image, 'native-source-owner-setup')
        if (
            args[args.index('--name') + 1] != name
            or '--tty' in args
            or '--interactive' not in args
            or args[args.index('--network') + 1] != 'none'
        ):
            raise _deny()
        args[1:1] = ['--pull', 'never', '--log-driver', 'none', '--label', LABEL + '=' + nonce]
        _current_frozen(request, read_owner, clock, baseline)
        process = subprocess.Popen(
            [*cmd, *args], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        window = min(900, (_utc(request['expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = host._Frames(process, time.monotonic() + window)
        frames.send({'five_key_review': request})
        while True:
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                result = expected_result(request, baseline[1])
                if row['result'] != result:
                    raise _deny()
                _current_frozen(request, read_owner, clock, baseline)
                process.stdin.close()
                if process.wait(timeout=20) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                if (
                    portable['preflight']() != (context, socket, identity, source)
                    or _current(request, read_owner, clock) != baseline
                ):
                    raise _deny()
                return result
            if type(row) is not dict or set(row) != {'op', 'argument'}:
                raise _deny()
            frames.send({'value': read_owner(row['op'], row['argument'])})
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                cleanup_mailbox_operator(process, context=context, name=name, nonce=nonce, image=image)
            finally:
                if process.stdin is not None and not process.stdin.closed:
                    process.stdin.close()
                if process.stdout is not None:
                    process.stdout.close()
