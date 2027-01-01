"""Stock protected portable owner: publish one exact DNS input review.

The fixed networkless operator holds lifecycle locks, independently verifies
registered source receipts and completed technical custody, and mirrors public
scope only. Actual policy input and independent approvals remain in the App.
No native signature, privilege grant or host access is available here.
"""

from __future__ import annotations

import json
from datetime import timedelta
from hashlib import sha256

from scripts.devcontainer import combined_native_review_mailbox as mailbox
from scripts.devcontainer import combined_native_setup_host_job as phase
from scripts.devcontainer import managed_native_owner_registration as registration
from scripts.devcontainer import native_dns_base_context as base
from scripts.devcontainer import native_dns_policy_input_offer as offer
from scripts.devcontainer.combined_native_setup_launch import validate_native_setup_request
from scripts.devcontainer.combined_native_source_host_signer import _validate_catalog
from scripts.devcontainer.fresh_native_custody_exchange import _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_native_setup_display import _hex, _scope, _utc
from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES, qualify_public_handoff

SCHEMA = 'kaori.automation.native_dns_policy_stock_review.v1'
_FIELDS = {'schema', 'scope', 'selection', 'base_packet', 'issued_at', 'expires_at'}
_SELECTION = {'registration_wire', 'native_request', 'owner_public_key', 'permit_evidence_ref', 'renewal_approval'}


def _deny():
    return ValueError('Protected native DNS input offer unavailable or changed')


def selection_for(host, selected, *, now):
    if (
        type(selected) is not registration.RegisteredNativeOwner
        or type(selected.wire) is not bytes
        or registration.read_registered_native_owner(host, now=now) != selected
    ):
        raise _deny()
    registration.require_registered_current(host, selected, now=now)
    return dict(
        registration_wire=selected.wire.hex(),
        native_request=selected.request,
        owner_public_key=host.pin.hex(),
        permit_evidence_ref=host.permit.evidence_ref,
        renewal_approval=selected.renewal_approval,
    )


def qualify_selection(selection, *, scope, now):
    try:
        _scope(scope)
        if (
            type(selection) is not dict
            or set(selection) != _SELECTION
            or not _hex(selection['owner_public_key'])
            or not _hex(selection['permit_evidence_ref'])
        ):
            raise _deny()
        owner = bytes.fromhex(selection['owner_public_key'])
        raw = bytes.fromhex(selection['registration_wire'])
        if raw.hex() != selection['registration_wire']:
            raise _deny()
        payload = _verify_envelope(raw, owner)
        request = selection['native_request']
        validate_native_setup_request(request)
        if (
            set(payload)
            != {
                'schema',
                'scope',
                'permit_evidence_ref',
                'catalog_fingerprint',
                'predecessor_fingerprint',
                'issued_at',
                'expires_at',
                'policy_generation',
                'readers',
                *registration.FLAGS,
            }
            or payload['schema'] != registration.SCHEMA
            or payload['scope'] != scope
            or payload['permit_evidence_ref'] != selection['permit_evidence_ref']
            or payload['policy_generation'] is not None
            or any(payload[k] is not False for k in registration.FLAGS)
            or not _utc(payload['issued_at']) <= now < _utc(payload['expires_at'])
            or request['scope'] != scope
            or request['phase'] != 'prepare-package'
            or any(
                request[k] != payload[k]
                for k in ('catalog_fingerprint', 'predecessor_fingerprint', 'issued_at', 'expires_at')
            )
            or any(request[k] is not None for k in ('intent_fingerprint', 'package_fingerprint', 'package_wire'))
            or (request['predecessor_fingerprint'] is None and selection['renewal_approval'] is not None)
            or (request['predecessor_fingerprint'] is not None and not _hex(selection['renewal_approval']))
        ):
            raise _deny()
        wire = bytes.fromhex(request['catalog_wire'])
        catalog = _verify_envelope(wire, owner)
        _validate_catalog(catalog, scope, owner, now)
        if (
            sha256(wire).hexdigest() != payload['catalog_fingerprint']
            or not _utc(catalog['issued_at'])
            <= _utc(payload['issued_at'])
            < _utc(payload['expires_at'])
            <= _utc(catalog['expires_at'])
            or type(payload['readers']) is not dict
            or set(payload['readers']) != set(registration.PURPOSES)
            or catalog['sources']['dns_resolution']['state'] != 'registered'
        ):
            raise _deny()
        for purpose, reader in payload['readers'].items():
            source = catalog['sources'][purpose]
            if source == {'state': 'unavailable'}:
                if reader != source:
                    raise _deny()
            elif (
                type(reader) is not dict
                or set(reader) != {'state', 'workload_public_sha256'}
                or reader['state'] != 'registered'
                or not _hex(reader['workload_public_sha256'])
                or source['authority_ref'] != registration.provider_reference(scope, purpose)
            ):
                raise _deny()
        return dict(payload=payload, catalog=catalog, registration_fingerprint=sha256(raw).hexdigest())
    except Exception:
        raise _deny() from None


def qualify_request(request, *, now):
    try:
        if type(request) is not dict or set(request) != _FIELDS or request['schema'] != SCHEMA:
            raise _deny()
        scope = request['scope']
        signed = qualify_selection(request['selection'], scope=scope, now=now)
        packet = request['base_packet']
        checked = base.qualify_base_context(packet, scope=scope, deployment=packet['deployment'], now=now)
        issued, expires = _utc(request['issued_at']), _utc(request['expires_at'])
        if (
            not _utc(signed['payload']['issued_at']) <= issued <= now < expires <= _utc(signed['payload']['expires_at'])
            or expires > issued + timedelta(minutes=15)
            or checked != base.freeze_base_context(checked, until=expires, now=now)
        ):
            raise _deny()
        return json.loads(canonical(request))
    except Exception:
        raise _deny() from None


def prepare_offer_request(host, selected, packet, *, issued_at, expires_at, now):
    scope = selected.request['scope']
    return qualify_request(
        dict(
            schema=SCHEMA,
            scope=scope,
            selection=selection_for(host, selected, now=now),
            base_packet=base.freeze_base_context(packet, until=expires_at, now=now),
            issued_at=issued_at.isoformat(),
            expires_at=expires_at.isoformat(),
        ),
        now=now,
    )


def derive_offer_basis(request, signed, custody, *, dns_metadata):
    try:
        scope = request['scope']
        owner = request['selection']['owner_public_key']
        if type(custody) is not CompletedTechnicalCustody or type(custody.prior) is not PriorCustody:
            raise _deny()
        public = qualify_public_handoff(
            custody.intake,
            custody.proof,
            project=scope['project'],
            cluster=scope['cluster'],
            source=custody.origin,
            image=scope['image'],
        )
        prior = custody.prior
        roots = dict(zip(TECHNICAL_PURPOSES, public.roots, strict=True))
        pins = {purpose: (key, ref) for purpose, key, ref in custody.pins}
        row = signed['catalog']['sources']['dns_resolution']
        if (
            len(custody.pins) != 6
            or set(pins) != set(TECHNICAL_PURPOSES)
            or any(key != roots[purpose] or not _hex(ref) for purpose, (key, ref) in pins.items())
            or len({ref for _, ref in pins.values()}) != 6
            or type(prior.workloads) is not tuple
            or type(prior.roots) is not tuple
            or len(prior.workloads) != 4
            or len(prior.roots) != 4
            or len(set(prior.workloads)) != 4
            or len(set(prior.roots)) != 4
            or any(not _hex(k) for k in prior.workloads + prior.roots)
            or set(prior.workloads) & set(public.workloads)
            or set(prior.roots) & set(public.roots)
            or owner in {*public.roots, *prior.roots}
            or row['public_key'] in {owner, *public.roots, *prior.roots}
            or row['authority_ref'] in {ref for _, ref in pins.values()}
            or dns_metadata != {k: row[k] for k in ('public_key', 'authority_ref')}
        ):
            raise _deny()
        return dict(
            scope=scope,
            registration_fingerprint=signed['registration_fingerprint'],
            catalog_fingerprint=signed['payload']['catalog_fingerprint'],
            owner_public_key=owner,
            source_public_key=row['public_key'],
            source_authority_ref=row['authority_ref'],
            source_fingerprint=row['source_fingerprint'],
            custody_fingerprint=sha256(custody.proof).hexdigest(),
            prior_custody_fingerprint=sha256(
                canonical({'workloads': sorted(prior.workloads), 'roots': sorted(prior.roots)})
            ).hexdigest(),
            dns_policy_root=roots['technical-dns-policy'],
        )
    except Exception:
        raise _deny() from None


def qualify_result(request, result, *, now):
    try:
        if type(result) is not dict or set(result) != {'state', 'offer_wire', 'offer_fingerprint', *offer.FLAGS}:
            raise _deny()
        raw = bytes.fromhex(result['offer_wire'])
        data = offer.parse_input_offer(raw, now=now)
        signed = qualify_selection(request['selection'], scope=request['scope'], now=now)
        source = signed['catalog']['sources']['dns_resolution']
        packet = request['base_packet']
        if (
            raw.hex() != result['offer_wire']
            or result['state'] != 'dns_policy_review_required'
            or result['offer_fingerprint'] != sha256(raw).hexdigest()
            or any(result[k] is not False for k in offer.FLAGS)
            or data['scope'] != request['scope']
            or data['registration_fingerprint'] != signed['registration_fingerprint']
            or data['catalog_fingerprint'] != signed['payload']['catalog_fingerprint']
            or data['owner_public_key'] != request['selection']['owner_public_key']
            or data['source_public_key'] != source['public_key']
            or data['source_authority_ref'] != source['authority_ref']
            or data['source_fingerprint'] != source['source_fingerprint']
            or data['base_context_fingerprint'] != packet['fingerprint']
            or data['targets'] != packet['targets']
            or any(
                data[k] != packet['deployment'][k]
                for k in ('deployment_ref', 'deployment_evidence_ref', 'source_owner_id', 'checker_id')
            )
            or data['issued_at'] != request['issued_at']
            or data['expires_at'] != request['expires_at']
        ):
            raise _deny()
        return result
    except Exception:
        raise _deny() from None


def _run_stock_context(request, *, checkout, read_owner, clock, operation):
    """Internal fixed owner operation within the portable lifecycle lease."""
    from scripts.devcontainer.combined_native_setup_operator import StockTechnicalMetadata

    request = qualify_request(request, now=clock())
    scope = request['scope']
    state = phase._require_host_context(scope, checkout)
    expected = request['selection']
    selected = qualify_selection(expected, scope=scope, now=clock())
    metadata = StockTechnicalMetadata(scope, checkout)
    catalog_fp = selected['payload']['catalog_fingerprint']
    native = expected['native_request']
    enrollment = dict(native, phase='read-enrollment' if native['predecessor_fingerprint'] is None else 'read-renewal')
    owner = bytes.fromhex(expected['owner_public_key'])

    def current_selection():
        phase._locks(state)
        if read_owner('selection', None) != expected or not _utc(request['issued_at']) <= clock() < _utc(
            request['expires_at']
        ):
            raise _deny()
        # The protected host independently rereads the signed active registration
        # and permit for every frame. Immutable expected bytes never select a new source.
        return scope

    def native_pin(role):
        current_selection()
        if role not in {'provider:' + p for p in registration.PURPOSES}:
            raise _deny()
        value = read_owner('pin', role)
        row = selected['catalog']['sources'][role[9:]]
        expected_pin = None if row['state'] == 'unavailable' else {k: row[k] for k in ('public_key', 'authority_ref')}
        if value != expected_pin:
            raise _deny()
        current_selection()
        return value

    def current_catalog():
        current_selection()
        return dict(
            scope=scope,
            catalog_fingerprint=catalog_fp,
            catalog_approval=catalog_fp,
            intent_approval=None,
            package_fingerprint=None,
        )

    ports = phase.ProtectedNativeSetupHostPorts(
        read_scope=current_selection,
        read_owner_authorities=lambda: (owner, ()),
        read_native_pin=native_pin,
        read_policy_generation=lambda: None,
        read_catalog_fingerprint=lambda: current_catalog()['catalog_fingerprint'],
        read_catalog_approval=lambda: current_catalog()['catalog_approval'],
        read_intent_approval=lambda: None,
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: expected['renewal_approval'],
        read_role_mounts=lambda: {},
        read_current_context=current_catalog,
    )

    def read_current_offer(*, deep=True):
        current_selection()
        if phase._require_host_context(scope, checkout) != state:
            raise _deny()
        live = read_owner('base', None)
        if (
            base.freeze_base_context(
                base.qualify_base_context(
                    live, scope=scope, deployment=request['base_packet']['deployment'], now=clock()
                ),
                until=_utc(request['expires_at']),
                now=clock(),
            )
            != request['base_packet']
        ):
            raise _deny()
        if deep:
            # Exact source enrollment/renewal read-only native receipt check under same lease.
            result = phase.qualify_native_setup_result(
                enrollment, phase.launch_native_setup_phase(enrollment, checkout=checkout, ports=ports)
            )
            count = sum(row['state'] == 'registered' for row in selected['catalog']['sources'].values())
            if (result['registered_count'], result['unavailable_count']) != (count, 4 - count):
                raise _deny()
        complete = metadata.current()
        basis = derive_offer_basis(request, selected, complete, dns_metadata=native_pin('provider:dns_resolution'))
        if metadata.current() != complete:
            raise _deny()
        current_selection()
        return offer.build_input_offer_from_base_packet(
            basis=basis,
            packet=request['base_packet'],
            issued_at=_utc(request['issued_at']),
            expires_at=_utc(request['expires_at']),
            now=clock(),
        )

    try:
        raw = read_current_offer()
        return operation(raw, read_current_offer, metadata, native_pin, ports)
    finally:
        metadata.close()


def run_stock_offer(request, *, checkout, read_owner, clock):
    """Called only within the existing portable operator and lifecycle locks."""

    def publish(raw, read_current_offer, metadata, native_pin, ports):
        digest = mailbox.publish_dns_policy_input_offer(
            raw, checkout=checkout, read_current_offer=read_current_offer, clock=clock
        )
        if digest != sha256(raw).hexdigest():
            raise _deny()
        return qualify_result(
            request,
            dict(
                state='dns_policy_review_required',
                offer_wire=raw.hex(),
                offer_fingerprint=digest,
                **{flag: False for flag in offer.FLAGS},
            ),
            now=clock(),
        )

    return _run_stock_context(request, checkout=checkout, read_owner=read_owner, clock=clock, operation=publish)


def host_reader(host, selected, request, workspace, native_readers, *, clock):
    """Fixed host response port, only independently read public current values."""
    request = qualify_request(request, now=clock())
    if selection_for(host, selected, now=clock()) != request['selection']:
        raise _deny()
    baseline = host.runtime()

    def current():
        if not _utc(request['issued_at']) <= clock() < _utc(request['expires_at']):
            raise _deny()
        workspace._current()
        native_readers.current()
        # Currentness guard rereads the exact active, pending and signed
        # catalog chain files. Full signature/chain qualification at the
        # entry and exit boundaries avoids repeated cryptographic work on
        # immutable bytes inside the nested read-only phase.
        registration.require_registered_current(host, selected, now=clock())
        refreshed = dict(
            registration_wire=selected.wire.hex(),
            native_request=selected.request,
            owner_public_key=host.pin.hex(),
            permit_evidence_ref=host.permit.evidence_ref,
            renewal_approval=selected.renewal_approval,
        )
        if refreshed != request['selection']:
            raise _deny()
        return refreshed

    def read(op, argument):
        before = current()
        if op == 'selection' and argument is None:
            return before
        if op == 'base' and argument is None:
            if host.runtime() != baseline:
                raise _deny()
            packet = workspace.read_dns_base_context()
            if packet is None:
                raise _deny()
            value = base.freeze_base_context(packet, until=_utc(request['expires_at']), now=clock())
            if value != request['base_packet']:
                raise _deny()
        elif op == 'pin' and argument in {'provider:' + p for p in registration.PURPOSES}:
            value = native_readers.read_pin(argument)
        else:
            raise _deny()
        if current() != before:
            raise _deny()
        return value

    return read


def invoke_stock_offer_operator(request, *, read_owner, clock, operation='review'):
    """Launch exactly the trusted installed networkless portable operator."""
    import os
    import runpy
    import secrets
    import subprocess
    import time

    from scripts.devcontainer.combined_native_setup_owner_transport import LABEL, ROOT
    from scripts.devcontainer.native_five_key_mailbox_transport import cleanup_mailbox_operator

    process = None
    nonce = secrets.token_hex(16)
    try:
        if os.name != 'posix' or operation not in ('review', 'deliver'):
            raise _deny()
        request = qualify_request(request, now=clock())
        scope = request['scope']
        if read_owner('selection', None) != request['selection'] or read_owner('base', None) != request['base_packet']:
            raise _deny()
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        context, socket, identity, source = portable['preflight']()
        if scope['project'] != 'kaori-dev-fresh-vscode-' + identity[:16] or scope['source'] != source:
            raise _deny()
        name = 'kaori-portable-operator-' + identity[:16]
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
        if len(record) != 2 or not record[0].startswith('sha256:') or not _hex(record[0][7:]) or record[1] != source:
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
        process = subprocess.Popen(
            [*cmd, *args], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        window = min(900, (_utc(request['expires_at']) - clock()).total_seconds())
        if window <= 0:
            raise _deny()
        frames = phase._Frames(process, time.monotonic() + window)
        frames.send({('dns_policy_review' if operation == 'review' else 'dns_policy_approved_delivery'): request})
        for _ in range(4096):
            row = frames.receive()
            if type(row) is dict and set(row) == {'result'}:
                result = (
                    qualify_result(request, row['result'], now=clock())
                    if operation == 'review'
                    else read_owner('delivery-result', row['result'])
                )
                if result != row['result']:
                    raise _deny()
                process.stdin.close()
                if process.wait(timeout=20) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                if (
                    portable['preflight']() != (context, socket, identity, source)
                    or read_owner('selection', None) != request['selection']
                    or read_owner('base', None) != request['base_packet']
                ):
                    raise _deny()
                return result
            if type(row) is not dict or set(row) != {'op', 'argument'}:
                raise _deny()
            frames.send({'value': read_owner(row['op'], row['argument'])})
        raise _deny()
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


def prepare_registered_dns_policy_input_review(host, selected, *, clock, refresh=None, prior=None):
    """Explicit installer operation after registration; never signs or grants."""
    from scripts.devcontainer.managed_native_owner_host_review import ManagedNativeOwnerWorkspaceRead

    scope = selected.request['scope']
    with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:
        with registration.NativeProviderMetadataReaders(host, selected, clock) as native_readers:
            packet = workspace.read_dns_base_context()
            if packet is None:
                raise _deny()
            issued = clock()
            expires = min(
                _utc(packet['expires_at']),
                _utc(selected.request['expires_at']),
                host.permit.expires_at,
                issued + timedelta(minutes=15),
            )
            if (refresh is None) != (prior is None):
                raise _deny()
            if refresh is not None:
                old_raw = bytes.fromhex(prior)
                old = offer.parse_input_offer(old_raw, now=_utc(json.loads(old_raw)['issued_at']))
                old_fp = sha256(old_raw).hexdigest()
                if (
                    workspace.read_dns_refresh_request(old_fp, prior=old) != refresh
                    or packet['fingerprint'] != refresh['base_context_fingerprint']
                    or refresh['registration_fingerprint'] != sha256(selected.wire).hexdigest()
                ):
                    raise _deny()
                expires = min(expires, _utc(refresh['expires_at']))
            request = prepare_offer_request(host, selected, packet, issued_at=issued, expires_at=expires, now=clock())
            read = host_reader(host, selected, request, workspace, native_readers, clock=clock)
            result = invoke_stock_offer_operator(request, read_owner=read, clock=clock)
            if workspace.read_dns_input_offer(result['offer_fingerprint']) != bytes.fromhex(result['offer_wire']):
                raise _deny()
            if read('selection', None) != selection_for(host, selected, now=clock()):
                raise _deny()
            return result


def complete_registered_dns_policy_review(host, selected, *, offer_fingerprint, clock):
    """Explicit exact previously committed dual review; one locked stock delivery."""
    from scripts.devcontainer.managed_native_owner_host_review import ManagedNativeOwnerWorkspaceRead
    from scripts.devcontainer.native_dns_stock_journal import signing_owner_reader

    scope = selected.request['scope']
    with ManagedNativeOwnerWorkspaceRead(host, scope=scope, clock=clock) as workspace:
        with registration.NativeProviderMetadataReaders(host, selected, clock) as native_readers:
            approved = workspace.read_dns_approved_context(offer_fingerprint)
            packet = workspace.read_dns_base_context()
            if approved is None or packet is None:
                raise _deny()
            raw = approved[0]
            if sha256(raw).hexdigest() != offer_fingerprint:
                raise _deny()
            data = offer.parse_input_offer(raw, now=clock())
            request = prepare_offer_request(
                host,
                selected,
                packet,
                issued_at=_utc(data['issued_at']),
                expires_at=_utc(data['expires_at']),
                now=clock(),
            )
            read = signing_owner_reader(
                host, selected, request, workspace, native_readers, offer_fingerprint=offer_fingerprint, clock=clock
            )
            result = invoke_stock_offer_operator(request, read_owner=read, clock=clock, operation='deliver')
            if read('delivery-result', result) != result:
                raise _deny()
            return result
