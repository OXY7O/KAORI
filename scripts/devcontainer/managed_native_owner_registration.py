"""Installed native owner selection: existing signed catalog, exact metadata workload.

A separate protected installer must approve this exact selection. No App
configuration, environment variable, ambient token or unapproved source
creates registration. The managed controller can only read this selection
and advance its separately recorded owner review.
"""

from __future__ import annotations

import fcntl
import os
import secrets
import subprocess
import time
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from scripts.devcontainer import combined_native_setup_host_job as host_job
from scripts.devcontainer import combined_native_source_host_signer as source_signer
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.combined_native_setup_launch import validate_native_setup_request
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.portable_worker_custody_setup import _job, _mount

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'kaori.automation.native_source_owner_registration.v1'
ACTIVE = 'native-source-owner-registration.active'
PREFIX = 'native-source-owner-registration-'
PURPOSES = {
    'dns_resolution': 'dns',
    'network_path_policy': 'network',
    'privileged_identity': 'privilege',
    'independent_clock_reference': 'clock',
}
FLAGS = ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')


def _deny():
    return ValueError('Protected managed source owner registration unavailable; preserve selection')


def provider_reference(scope, purpose):
    suffix = scope['project'].removeprefix('kaori-dev-fresh-vscode-')
    return sha256(
        canonical(
            dict(
                cluster=scope['cluster'],
                mount='kaori-native-provider-' + suffix,
                key=PURPOSES[purpose] + '-source',
                version=1,
            )
        )
    ).hexdigest()


def _read_catalog_chain(fd, scope, pin, target, predecessor, now):
    """Re-read actual independently approved host catalogs, never arbitrary input bytes."""
    prefix = 'native-source-initial-' + sha256(canonical(scope)).hexdigest()
    previous = None
    files = []
    for _ in range(32):
        receipt = issuer._read(fd, prefix + '.json', 4096)
        claim = issuer._read(fd, prefix + '.pending', 4096)
        marked = issuer._read(fd, prefix + '.verified', 64)
        fp = sha256(receipt).hexdigest()
        body = _verify_envelope(receipt, pin)
        statement = canonical(body)
        source_signer._validate_catalog(body, scope, pin, _time(body['issued_at']))
        if marked != fp.encode('ascii'):
            raise _deny()
        if previous is None:
            approval = sha256(
                canonical(
                    dict(
                        schema='kaori.automation.native_source_initial_review.v1',
                        owner_public_key=pin.hex(),
                        statement_sha256=sha256(statement).hexdigest(),
                    )
                )
            ).hexdigest()
            expected = dict(
                schema='kaori.automation.native_source_host_initial_attempt.v1',
                scope=scope,
                approval_fingerprint=approval,
                statement_sha256=sha256(statement).hexdigest(),
            )
        else:
            prior = _verify_envelope(previous, pin)
            old_ref = sha256(previous).hexdigest()
            if {k: v for k, v in prior.items() if k not in ('issued_at', 'expires_at')} != {
                k: v for k, v in body.items() if k not in ('issued_at', 'expires_at')
            } or not _time(prior['issued_at']) <= _time(body['issued_at']) < _time(prior['expires_at']) < _time(
                body['expires_at']
            ):
                raise _deny()
            approval = sha256(
                canonical(
                    dict(
                        schema=source_signer.JOB_SCHEMA,
                        operation='renew_exact_existing_sources',
                        scope=scope,
                        owner_public_key=pin.hex(),
                        sources=prior['sources'],
                        maximum_lifetime_seconds=86400,
                        execution_authorized=False,
                        mutation_authorized=False,
                    )
                )
            ).hexdigest()
            expected = dict(
                schema='kaori.automation.native_source_host_signing_attempt.v1',
                scope=scope,
                predecessor_fingerprint=old_ref,
                approval_fingerprint=approval,
                statement_sha256=sha256(statement).hexdigest(),
            )
        if claim != canonical(expected):
            raise _deny()
        files.extend(((prefix + '.json', receipt), (prefix + '.pending', claim), (prefix + '.verified', marked)))
        if fp == target:
            if (None if previous is None else sha256(previous).hexdigest()) != predecessor:
                raise _deny()
            source_signer._validate_catalog(body, scope, pin, now)
            return body, receipt, previous, approval if previous is not None else None, tuple(files)
        previous = receipt
        prefix = 'native-source-renewal-' + fp
    raise _deny()


@dataclass(frozen=True, slots=True, repr=False)
class RegisteredNativeOwner:
    payload: dict
    request: dict
    catalog: dict
    renewal_approval: str | None
    files: tuple
    wire: bytes | None = None


def qualify_catalog_selection(host, payload, fd, now, *, schema, extra_fields):
    permit = host.permit
    if (
        type(payload) is not dict
        or set(payload)
        != {
            'schema',
            'scope',
            'permit_evidence_ref',
            'catalog_fingerprint',
            'predecessor_fingerprint',
            'issued_at',
            'expires_at',
            'policy_generation',
            *FLAGS,
            *extra_fields,
        }
        or payload['schema'] != schema
        or payload['permit_evidence_ref'] != permit.evidence_ref
        or any(payload[k] is not False for k in FLAGS)
        or not host_job._hex(payload['catalog_fingerprint'])
        or (payload['predecessor_fingerprint'] is not None and not host_job._hex(payload['predecessor_fingerprint']))
        or (payload['policy_generation'] is not None and not host_job._hex(payload['policy_generation']))
        or issuer._pin(fd) != host.pin
    ):
        raise _deny()
    scope = payload['scope']
    if (
        scope.get('project'),
        scope.get('source'),
        scope.get('cluster'),
        scope.get('image'),
        scope.get('connection_id'),
    ) != (
        permit.project,
        permit.source_sha,
        permit.cluster_id,
        permit.workspace_image,
        permit.connection_id,
    ) or not _time(payload['issued_at']) <= now < _time(payload['expires_at']) <= permit.expires_at:
        raise _deny()
    catalog, wire, previous, renewal, files = _read_catalog_chain(
        fd, scope, host.pin, payload['catalog_fingerprint'], payload['predecessor_fingerprint'], now
    )
    if (
        not _time(catalog['issued_at'])
        <= _time(payload['issued_at'])
        < _time(payload['expires_at'])
        <= _time(catalog['expires_at'])
    ):
        raise _deny()
    request = dict(
        scope=scope,
        phase='prepare-package',
        catalog_fingerprint=payload['catalog_fingerprint'],
        predecessor_fingerprint=payload['predecessor_fingerprint'],
        catalog_wire=wire.hex(),
        predecessor_wire=None if previous is None else previous.hex(),
        issued_at=payload['issued_at'],
        expires_at=payload['expires_at'],
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    validate_native_setup_request(request)
    return RegisteredNativeOwner(payload, request, catalog, renewal, files)


def _qualify(host, payload, fd, now):
    value = qualify_catalog_selection(host, payload, fd, now, schema=SCHEMA, extra_fields={'readers'})
    scope, catalog = value.request['scope'], value.catalog
    if type(payload['readers']) is not dict or set(payload['readers']) != set(PURPOSES):
        raise _deny()
    for purpose, reader in payload['readers'].items():
        source = catalog['sources'][purpose]
        if source == {'state': 'unavailable'}:
            if reader != {'state': 'unavailable'}:
                raise _deny()
        elif (
            type(reader) is not dict
            or set(reader) != {'state', 'workload_public_sha256'}
            or reader['state'] != 'registered'
            or not host_job._hex(reader['workload_public_sha256'])
            or source['authority_ref'] != provider_reference(scope, purpose)
        ):
            raise _deny()
    registered = [r['workload_public_sha256'] for r in payload['readers'].values() if r['state'] == 'registered']
    if not registered or len(registered) != len(set(registered)):
        raise _deny()
    return value


def _active(host, fd, now):
    raw = journal._optional(fd, ACTIVE)
    if raw is None:
        if any(name.startswith(PREFIX) for name in os.listdir(fd)):
            raise _deny()
        return None
    payload = _verify_envelope(raw, host.pin)
    if journal._optional(fd, PREFIX + payload['catalog_fingerprint'] + '.json') != raw or journal._optional(
        fd, PREFIX + payload['catalog_fingerprint'] + '.pending'
    ) != canonical(dict(schema=SCHEMA, approval=sha256(canonical(payload)).hexdigest())):
        raise _deny()
    value = _qualify(host, payload, fd, now)
    return RegisteredNativeOwner(value.payload, value.request, value.catalog, value.renewal_approval, value.files, raw)


def read_registered_native_owner(host, *, now):
    fd = issuer._directory_fd(host.directory)
    try:
        return _active(host, fd, now)
    finally:
        os.close(fd)


def require_registered_current(host, selected, *, now):
    fd = issuer._directory_fd(host.directory)
    try:
        if (
            issuer._pin(fd) != host.pin
            or journal._optional(fd, ACTIVE) != selected.wire
            or journal._optional(fd, PREFIX + selected.payload['catalog_fingerprint'] + '.json') != selected.wire
            or journal._optional(fd, PREFIX + selected.payload['catalog_fingerprint'] + '.pending')
            != canonical(dict(schema=SCHEMA, approval=sha256(canonical(selected.payload)).hexdigest()))
            or selected.payload['permit_evidence_ref'] != host.permit.evidence_ref
            or not _time(selected.payload['issued_at'])
            <= now
            < _time(selected.payload['expires_at'])
            <= host.permit.expires_at
            or any(issuer._read(fd, name, 4096) != raw for name, raw in selected.files)
        ):
            raise _deny()
    finally:
        os.close(fd)


def install_native_owner_registration(host, payload, *, read_approval, clock):
    """Protected installer-side write-once registration after exact approval and actual native metadata.

    Rotation permitted only to an independently signed exact same-scope successor.
    No background creation, retry of an uncertain registration, or source enrollment.
    """
    fd = issuer._directory_fd(host.directory)
    stage = 'selection'
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host.runtime()
        prior = _active(host, fd, clock())
        value = _qualify(host, payload, fd, clock())
        exact = canonical(payload)
        approval = sha256(exact).hexdigest()
        if read_approval() != approval:
            raise _deny()
        if prior is None:
            if payload['predecessor_fingerprint'] is not None:
                raise _deny()
        elif (
            payload['predecessor_fingerprint'] != prior.payload['catalog_fingerprint']
            or payload['scope'] != prior.payload['scope']
            or payload['readers'] != prior.payload['readers']
        ):
            raise _deny()
        if value.request['predecessor_wire'] is not None:
            predecessor = _verify_envelope(bytes.fromhex(value.request['predecessor_wire']), host.pin)
            source_signer._validate_catalog(predecessor, payload['scope'], host.pin, clock())
        name = PREFIX + payload['catalog_fingerprint']
        if journal._optional(fd, name + '.pending') is not None or journal._optional(fd, name + '.json') is not None:
            raise _deny()
        stage = 'native-metadata-readback'
        qualify_readers(host, value, clock=clock)
        stage = 'selection-recheck'
        if read_approval() != approval or _qualify(host, payload, fd, clock()) != value or canonical(payload) != exact:
            raise _deny()
        stage = 'registration-claim'
        claim = canonical(dict(schema=SCHEMA, approval=approval))
        journal._create(fd, name + '.pending', claim)
        stage = 'registration-signature'
        host.runtime()
        if (
            _qualify(host, payload, fd, clock()) != value
            or canonical(payload) != exact
            or journal._optional(fd, name + '.pending') != claim
            or issuer._pin(fd) != host.pin
            or journal._optional(fd, ACTIVE) != (None if prior is None else prior.wire)
            or read_approval() != approval
            or not _time(payload['issued_at']) <= clock() < _time(payload['expires_at'])
        ):
            raise _deny()
        signature = issuer.sign_with_existing_host_key(host.directory, exact, host.pin)
        raw = canonical(dict(payload=payload, signature=signature.hex()))
        if _verify_envelope(raw, host.pin) != payload or read_approval() != approval:
            raise _deny()
        stage = 'registration-publication'
        journal._create(fd, name + '.json', raw)
        host.runtime()
        if read_approval() != approval or _qualify(host, payload, fd, clock()) != value:
            raise _deny()
        if prior is None:
            journal._create(fd, ACTIVE, raw)
        else:
            if issuer._read(fd, ACTIVE, 4096) != prior.wire:
                raise _deny()
            staged = name + '.active.pending'
            journal._create(fd, staged, raw)
            os.replace(staged, ACTIVE, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        if _active(host, fd, clock()).wire != raw:
            raise _deny()
        host.runtime()
        return _active(host, fd, clock())
    except Exception:
        raise ValueError(
            'Protected managed source owner registration refused at ' + stage + '; preserve selection'
        ) from None
    finally:
        os.close(fd)


class NativeProviderMetadataReaders:
    """Warm exact native metadata job, one role credential mounted per child."""

    def __init__(self, host, selected, clock, *, unit_content=None):
        self.host, self.selected, self.clock = host, selected, clock
        self.unit_content = unit_content
        self.sessions = {}

    def current(self):
        if self.unit_content is not None:
            permit = self.host.permit
            fd = issuer._directory_fd(self.host.directory)
            try:
                if (
                    sha256(issuer._read(fd, f'managed-issuer-{permit.source_sha}.json', 16384)).hexdigest()
                    != permit.evidence_ref
                    or issuer._read(fd, f'managed-issuer-active-{permit.source_sha}.json', 16384)
                    != issuer.activation_bytes(permit)
                    or issuer._read(fd, SERVICE_ACTIVATION, 4096)
                    != controller_activation_statement(self.host, self.unit_content)
                    or issuer._read(fd, SERVICE_ACTIVATION + '.pending', 4096)
                    != controller_activation_statement(self.host, self.unit_content)
                ):
                    raise _deny()
            finally:
                os.close(fd)
        if self.selected.wire is not None:
            require_registered_current(self.host, self.selected, now=self.clock())
        else:
            if (
                not _time(self.selected.payload['issued_at'])
                <= self.clock()
                < _time(self.selected.payload['expires_at'])
            ):
                raise _deny()
            fd = issuer._directory_fd(self.host.directory)
            try:
                if any(issuer._read(fd, name, 4096) != raw for name, raw in self.selected.files):
                    raise _deny()
            finally:
                os.close(fd)

    def __enter__(self):
        self.host.runtime()
        self.current()
        return self

    def read_pin(self, role):
        self.current()
        if type(role) is not str or not role.startswith('provider:') or role[9:] not in PURPOSES:
            raise _deny()
        purpose = role[9:]
        reader = self.selected.payload['readers'][purpose]
        source = self.selected.catalog['sources'][purpose]
        if reader == source == {'state': 'unavailable'}:
            # Signed independent owner selection explicitly excludes this role;
            # the networkless source receipt reader separately qualifies absence.
            return None
        if reader['state'] != 'registered' or source['state'] != 'registered':
            raise _deny()
        scope = self.selected.request['scope']
        packet = dict(
            project=scope['project'],
            purpose=purpose,
            cluster_id=scope['cluster'],
            expected_public_sha256=reader['workload_public_sha256'],
            public_key=source['public_key'],
            authority_ref=source['authority_ref'],
        )
        if purpose not in self.sessions:
            from scripts.devcontainer.combined_native_setup_owner_transport import LABEL

            self.host.runtime()
            nonce = secrets.token_hex(16)
            name = 'kaori-native-provider-meta-' + nonce
            image = self.host.permit.job_image
            args = _job(scope['project'], str(ROOT), network=scope['project'] + '_default')
            args[1:1] = ['--interactive', '--name', name, '--label', LABEL + '=' + nonce]
            args.extend(
                [
                    '--mount',
                    _mount(
                        scope['project'],
                        'combined-independent-witness/provider-metadata/' + purpose + '/identity.pem',
                        '/run/kaori/native-provider-metadata/identity.pem',
                    ),
                    '--mount',
                    _mount(scope['project'], 'public-ca.crt', '/run/kaori/operator-ca.crt'),
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                    image,
                    '-B',
                    '-m',
                    'scripts.devcontainer.native_provider_metadata_job',
                ]
            )
            proc = subprocess.Popen(
                ['docker', '--context', self.host.context, *args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self.sessions[purpose] = (proc, name, nonce, image, host_job._Frames(proc, time.monotonic() + 1200))
        proc, _, _, _, frames = self.sessions[purpose]
        if proc.poll() is not None:
            raise _deny()
        frames.send(packet)
        observed = frames.receive()
        expected = {'value': {k: source[k] for k in ('public_key', 'authority_ref')}}
        if observed != expected:
            raise _deny()
        self.current()
        return observed['value']

    def __exit__(self, exc_type, exc, tb):
        from scripts.devcontainer.combined_native_setup_owner_transport import _stop

        failed = False
        for proc, name, nonce, image, frames in self.sessions.values():
            try:
                if not proc.stdin.closed:
                    proc.stdin.close()
                if proc.wait(timeout=15) != 0 or frames.buffer or proc.stdout.read(1):
                    raise _deny()
            except Exception:
                failed = True
                _stop(proc, context=self.host.context, name=name, nonce=nonce, image=image)
            finally:
                proc.stdout.close()
        if exc is None:
            if failed:
                raise _deny()
            self.current()
            self.host.runtime()
        return False


def qualify_readers(host, selected, *, clock):
    with NativeProviderMetadataReaders(host, selected, clock) as readers:
        for purpose in sorted(PURPOSES):
            readers.read_pin('provider:' + purpose)


def _dns_policy_required(selected):
    registered = selected.catalog['sources']['dns_resolution']['state'] == 'registered'
    generation = selected.payload['policy_generation']
    if not registered and generation is not None:
        raise _deny()
    return registered and generation is None


def run_registered_native_owner_cycle(host, *, clock, unit_content=None):
    """Existing host service entrypoint; absent activation is an entirely read-only no-op."""
    from scripts.devcontainer.managed_native_owner_host_review import advance_managed_owner_review

    selected = read_registered_native_owner(host, now=clock())
    if selected is None or unit_content is None or not native_owner_controller_active(host, unit_content):
        return 'disabled'
    from scripts.devcontainer.native_dns_stock_adoption import registered_dns_policy_port

    # A source registration is not independent DNS policy approval. In
    # particular a running controller must leave the one-shot owner
    # preparation unclaimed while this prerequisite is absent.
    with registered_dns_policy_port(host, selected, clock=clock) as read_policy:
        if selected.catalog['sources']['dns_resolution']['state'] == 'registered' and read_policy() is None:
            return 'dns_policy_required'
        with NativeProviderMetadataReaders(host, selected, clock, unit_content=unit_content) as readers:
            if selected.request['predecessor_fingerprint'] is not None:
                from scripts.devcontainer import managed_native_owner_review_journal as review_journal

                state, _ = review_journal.read_owner_preparation(host.directory, selected.request, now=clock())
                if state not in ('completed', 'attempt_uncertain'):
                    # Do not consume the one-shot owner preparation/approval on
                    # incomplete adoption or a no-longer-current predecessor.
                    read_registered_source_renewal(host, selected, clock=clock)
                readers.current()

            def current(value):
                readers.current()
                return value

            ports = host_job.ProtectedNativeSetupHostPorts(
                read_scope=lambda: current(selected.request['scope']),
                read_owner_authorities=lambda: current(
                    (host.pin, ())
                ),  # stock operator independently reads prior custody roots
                read_native_pin=readers.read_pin,
                read_policy_generation=lambda: current(read_policy()),
                read_catalog_fingerprint=lambda: current(selected.request['catalog_fingerprint']),
                read_catalog_approval=lambda: current(selected.request['catalog_fingerprint']),
                read_intent_approval=lambda: None,
                read_package_fingerprint=lambda: None,
                read_renewal_approval=lambda: current(selected.renewal_approval),
                read_role_mounts=lambda: {},
            )
            return advance_managed_owner_review(
                host,
                selected.request,
                ports=ports,
                read_catalog=lambda: current(bytes.fromhex(selected.request['catalog_wire'])),
                clock=clock,
            )


SERVICE_ACTIVATION = 'native-source-owner-controller.activation'


def prepare_registered_full_attachment(host, *, clock, unit_content):
    return _registered_full_owner_operation(host, clock=clock, unit_content=unit_content, review_only=False)


def prepare_registered_full_artifact_review(host, *, clock, unit_content):
    return _registered_full_owner_operation(host, clock=clock, unit_content=unit_content, review_only=True)


def _registered_full_owner_operation(host, *, clock, unit_content, review_only):
    """Explicit private entry after installed owner setup; never auto-called by the service loop."""
    from scripts.devcontainer.managed_native_owner_host_review import (
        prepare_managed_full_artifact_review,
        prepare_managed_full_attachment,
    )
    from scripts.devcontainer.native_dns_stock_adoption import registered_dns_policy_port

    selected = read_registered_native_owner(host, now=clock())
    if (
        selected is None
        or unit_content is None
        or not native_owner_controller_active(host, unit_content)
        or any(selected.catalog['sources'][p]['state'] != 'registered' for p in PURPOSES)
    ):
        raise _deny()
    with registered_dns_policy_port(host, selected, clock=clock) as read_policy:
        if read_policy() is None:
            raise _deny()
        with NativeProviderMetadataReaders(host, selected, clock, unit_content=unit_content) as readers:

            def current(value):
                readers.current()
                return value

            ports = host_job.ProtectedNativeSetupHostPorts(
                read_scope=lambda: current(selected.request['scope']),
                read_owner_authorities=lambda: current((host.pin, ())),
                read_native_pin=readers.read_pin,
                read_policy_generation=lambda: current(read_policy()),
                read_catalog_fingerprint=lambda: current(selected.request['catalog_fingerprint']),
                read_catalog_approval=lambda: current(selected.request['catalog_fingerprint']),
                read_intent_approval=lambda: None,
                read_package_fingerprint=lambda: None,
                read_renewal_approval=lambda: current(selected.renewal_approval),
                read_role_mounts=lambda: {},
            )
            inputs = dict(
                ports=ports, read_catalog=lambda: current(bytes.fromhex(selected.request['catalog_wire'])), clock=clock
            )
            if review_only:
                result = prepare_managed_full_artifact_review(host, selected.request, **inputs)
            else:
                result = prepare_managed_full_attachment(host, selected.request, **inputs)
            readers.current()
            return result


def controller_activation_statement(host, unit_content):
    permit = host.permit
    return canonical(
        dict(
            schema='kaori.automation.native_source_owner_controller_activation.v1',
            project=permit.project,
            source=permit.source_sha,
            cluster=permit.cluster_id,
            connection_id=permit.connection_id,
            permit_evidence_ref=permit.evidence_ref,
            source_owner_id=permit.source_owner_id,
            checker_id=permit.checker_id,
            unit_sha256=sha256(unit_content.encode()).hexdigest(),
            execution_authorized=False,
            mutation_authorized=False,
        )
    )


def native_owner_controller_active(host, unit_content):
    fd = issuer._directory_fd(host.directory)
    try:
        if issuer._pin(fd) != host.pin:
            raise _deny()
        expected = controller_activation_statement(host, unit_content)
        return (
            journal._optional(fd, SERVICE_ACTIVATION) == expected
            and journal._optional(fd, SERVICE_ACTIVATION + '.pending') == expected
        )
    finally:
        os.close(fd)


def qualify_source_package_readiness(host, selected, *, clock):
    """Read-only stock native intent probe before any controller startup claim.

    An enrolled metadata workload alone is not an independently attested
    source. Missing source receipts or custody must stop before activation,
    leaving the signed catalog and preparation attempt available for repair.
    """
    from scripts.devcontainer.combined_native_setup_owner_service import prepare_owner_package_review
    from scripts.devcontainer.native_dns_stock_adoption import registered_dns_policy_port

    with registered_dns_policy_port(host, selected, clock=clock) as read_policy:
        if selected.catalog['sources']['dns_resolution']['state'] == 'registered' and read_policy() is None:
            raise ValueError('Protected DNS policy generation required before native owner activation')
        if selected.request['predecessor_fingerprint'] is None:
            read_registered_source_enrollment(host, selected, clock=clock)
        else:
            read_registered_source_renewal(host, selected, clock=clock)
        with NativeProviderMetadataReaders(host, selected, clock) as readers:

            def current(value):
                readers.current()
                return value

            ports = host_job.ProtectedNativeSetupHostPorts(
                read_scope=lambda: current(selected.request['scope']),
                read_owner_authorities=lambda: current((host.pin, ())),
                read_native_pin=readers.read_pin,
                read_policy_generation=lambda: current(read_policy()),
                read_catalog_fingerprint=lambda: current(selected.request['catalog_fingerprint']),
                read_catalog_approval=lambda: current(selected.request['catalog_fingerprint']),
                read_intent_approval=lambda: None,
                read_package_fingerprint=lambda: None,
                read_renewal_approval=lambda: current(selected.renewal_approval),
                read_role_mounts=lambda: {},
            )
            result = prepare_owner_package_review(
                selected.request,
                ports=ports,
                read_catalog=lambda: current(bytes.fromhex(selected.request['catalog_wire'])),
                clock=clock,
            )
            count = sum(row['state'] == 'registered' for row in selected.catalog['sources'].values())
            if (
                result.offer_wire is not None
                or result.prepared_request != canonical(selected.request)
                or (result.registered_count, result.unavailable_count) != (count, len(PURPOSES) - count)
            ):
                raise _deny()
            current(None)
            return result


def activate_registered_controller(host, unit_content, *, read_approval, start, active, clock):
    """Installer's explicit startup decision. Existing issuer service remains separate.

    The service may be started before this marker; it cannot prepare an offer
    or sign anything until the exact protected marker is committed.
    """
    selection = read_registered_native_owner(host, now=clock())
    if selection is None:
        raise _deny()
    statement = controller_activation_statement(host, unit_content)
    fingerprint = sha256(statement).hexdigest()
    if read_approval() != fingerprint:
        raise _deny()
    if native_owner_controller_active(host, unit_content):
        if not active():
            raise _deny()
        return
    host.runtime()
    qualify_source_package_readiness(host, selection, clock=clock)
    if read_approval() != fingerprint or read_registered_native_owner(host, now=clock()) != selection:
        raise _deny()
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (
            journal._optional(fd, SERVICE_ACTIVATION) is not None
            or _active(host, fd, clock()) != selection
            or read_approval() != fingerprint
        ):
            raise _deny()
        journal._create(fd, SERVICE_ACTIVATION + '.pending', statement)
        host.runtime()
        if (
            _active(host, fd, clock()) != selection
            or issuer._read(fd, SERVICE_ACTIVATION + '.pending', 4096) != statement
            or read_approval() != fingerprint
            or not _time(selection.payload['issued_at']) <= clock() < _time(selection.payload['expires_at'])
        ):
            raise _deny()
    finally:
        os.close(fd)
    start()
    if not active() or read_approval() != fingerprint or read_registered_native_owner(host, now=clock()) != selection:
        raise _deny()
    host.runtime()
    fd = issuer._directory_fd(host.directory)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (
            _active(host, fd, clock()) != selection
            or read_approval() != fingerprint
            or issuer._read(fd, SERVICE_ACTIVATION + '.pending', 4096) != statement
        ):
            raise _deny()
        journal._create(fd, SERVICE_ACTIVATION, statement)
    finally:
        os.close(fd)
    if not native_owner_controller_active(host, unit_content):
        raise _deny()


def source_generation_approval(selected):
    if type(selected) is not RegisteredNativeOwner or selected.wire is None:
        raise _deny()
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_generation_preparation_approval.v1',
                scope=selected.request['scope'],
                catalog_fingerprint=selected.request['catalog_fingerprint'],
                registration_fingerprint=sha256(selected.wire).hexdigest(),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def prepare_registered_source_generation(host, *, read_approval, clock):
    """Prepare public receipt/selection directories from an exact enrolled metadata role.

    A signed catalog does not create a source receipt. Actual native pin
    readback, a current registration and explicit preparation consent are
    mandatory. The stock operator receives no root token or private key.
    """
    from scripts.devcontainer import combined_native_setup_owner_transport as transport

    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    approval = source_generation_approval(selected)
    if read_approval() != approval:
        raise _deny()
    with NativeProviderMetadataReaders(host, selected, clock) as readers:

        def current(result):
            readers.current()
            if read_approval() != approval:
                raise _deny()
            return result

        for purpose in sorted(PURPOSES):
            expected = selected.catalog['sources'][purpose]
            observed = readers.read_pin('provider:' + purpose)
            if observed != (
                None
                if expected['state'] == 'unavailable'
                else {k: expected[k] for k in ('public_key', 'authority_ref')}
            ):
                raise _deny()
        ports = host_job.ProtectedNativeSetupHostPorts(
            read_scope=lambda: current(selected.request['scope']),
            read_owner_authorities=lambda: current((host.pin, ())),
            read_native_pin=readers.read_pin,
            read_policy_generation=lambda: None,
            read_catalog_fingerprint=lambda: current(selected.request['catalog_fingerprint']),
            read_catalog_approval=lambda: current(selected.request['catalog_fingerprint']),
            read_intent_approval=lambda: None,
            read_package_fingerprint=lambda: None,
            read_renewal_approval=lambda: None,
            read_role_mounts=lambda: {},
        )
        result = transport.invoke_native_setup_operator(
            selected.request, ports=ports, clock=clock, prepare_generation=True
        )
        return current(transport.qualify_source_generation_result(selected.request, result))


def source_enrollment_approval(selected):
    """Exact initial enrollment consent; directory preparation is not consent."""
    if (
        type(selected) is not RegisteredNativeOwner
        or selected.wire is None
        or selected.request['predecessor_fingerprint'] is not None
    ):
        raise _deny()
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_initial_enrollment_approval.v1',
                scope=selected.request['scope'],
                catalog_fingerprint=selected.request['catalog_fingerprint'],
                registration_fingerprint=sha256(selected.wire).hexdigest(),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def source_renewal_adoption_approval(selected):
    """Exact registered host successor and independently approved predecessor."""
    if (
        type(selected) is not RegisteredNativeOwner
        or selected.wire is None
        or selected.request['predecessor_fingerprint'] is None
        or not host_job._hex(selected.renewal_approval)
    ):
        raise _deny()
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_renewal_adoption_approval.v1',
                scope=selected.request['scope'],
                predecessor_fingerprint=selected.request['predecessor_fingerprint'],
                catalog_fingerprint=selected.request['catalog_fingerprint'],
                registration_fingerprint=sha256(selected.wire).hexdigest(),
                renewal_approval=selected.renewal_approval,
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def _registered_source_enrollment(host, selected, *, read_approval, clock, read_only, renewal=False):
    from scripts.devcontainer import combined_native_setup_owner_transport as transport

    approval = source_renewal_adoption_approval(selected) if renewal else source_enrollment_approval(selected)
    if not read_only and (not callable(read_approval) or read_approval() != approval):
        raise _deny()
    phase = ('read-' if read_only else 'prepare-') + ('renewal' if renewal else 'enrollment')
    request = dict(selected.request, phase=phase)
    with NativeProviderMetadataReaders(host, selected, clock) as readers:

        def current(value):
            readers.current()
            if not read_only and read_approval() != approval:
                raise _deny()
            return value

        ports = host_job.ProtectedNativeSetupHostPorts(
            read_scope=lambda: current(request['scope']),
            read_owner_authorities=lambda: current((host.pin, ())),
            read_native_pin=readers.read_pin,
            read_policy_generation=lambda: None,
            read_catalog_fingerprint=lambda: current(request['catalog_fingerprint']),
            read_catalog_approval=lambda: current(request['catalog_fingerprint']),
            read_intent_approval=lambda: None,
            read_package_fingerprint=lambda: None,
            read_renewal_approval=lambda: current(selected.renewal_approval if renewal else None),
            read_role_mounts=lambda: {},
        )
        result = transport.qualify_owner_operation_result(
            request, transport.invoke_native_setup_operator(request, ports=ports, clock=clock)
        )
        count = sum(source['state'] == 'registered' for source in selected.catalog['sources'].values())
        if (result['registered_count'], result['unavailable_count']) != (count, 4 - count):
            raise _deny()
        return current(result)


def prepare_registered_source_enrollment(host, *, read_approval, clock):
    """Prepare the initial owner record after source receipts independently verify."""
    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    return _registered_source_enrollment(host, selected, read_approval=read_approval, clock=clock, read_only=False)


def read_registered_source_enrollment(host, selected, *, clock):
    """Read-only requalification before controller activation; no write or retry."""
    if read_registered_native_owner(host, now=clock()) != selected:
        raise _deny()
    return _registered_source_enrollment(host, selected, read_approval=None, clock=clock, read_only=True)


def prepare_registered_source_renewal(host, *, read_approval, clock):
    """Adopt the exact signed successor only while its admitted predecessor is current."""
    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    return _registered_source_enrollment(
        host, selected, read_approval=read_approval, clock=clock, read_only=False, renewal=True
    )


def read_registered_source_renewal(host, selected, *, clock):
    """Read-only successor journal qualification before package activation."""
    if read_registered_native_owner(host, now=clock()) != selected:
        raise _deny()
    return _registered_source_enrollment(host, selected, read_approval=None, clock=clock, read_only=True, renewal=True)


def source_receipt_approval(selected, purpose, receipt, *, now):
    """Review one native source's independently signed public receipt."""
    if (
        type(selected) is not RegisteredNativeOwner
        or selected.wire is None
        or type(purpose) is not str
        or purpose not in PURPOSES
        or type(receipt) is not bytes
        or not 0 < len(receipt) <= 4096
    ):
        raise _deny()
    source = selected.catalog['sources'][purpose]
    if source['state'] != 'registered':
        raise _deny()
    payload = _verify_envelope(receipt, bytes.fromhex(source['public_key']))
    if set(payload) != {
        'schema',
        'scope',
        'purpose',
        'source_fingerprint',
        'catalog_fingerprint',
        'public_key',
        'authority_ref',
        'issued_at',
        'expires_at',
        'execution_authorized',
        'mutation_authorized',
    }:
        raise _deny()
    if (
        payload['schema'] != 'kaori.automation.combined_native_provider_source_identity.v2'
        or payload['scope'] != selected.request['scope']
        or payload['purpose'] != purpose
        or payload['catalog_fingerprint'] != selected.request['catalog_fingerprint']
        or any(payload[key] != source[key] for key in ('source_fingerprint', 'public_key', 'authority_ref'))
        or payload['execution_authorized'] is not False
        or payload['mutation_authorized'] is not False
        or not _time(selected.request['issued_at']) <= now < _time(selected.request['expires_at'])
        or not _time(payload['issued_at']) <= now < _time(payload['expires_at'])
    ):
        raise _deny()
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_receipt_publication_approval.v1',
                scope=selected.request['scope'],
                catalog_fingerprint=selected.request['catalog_fingerprint'],
                registration_fingerprint=sha256(selected.wire).hexdigest(),
                purpose=purpose,
                receipt_fingerprint=sha256(receipt).hexdigest(),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def publish_registered_source_receipt(host, purpose, receipt, *, read_approval, clock):
    """Fixed installer operation; it never creates a source key or signs a receipt."""
    from scripts.devcontainer import combined_native_setup_owner_transport as transport

    selected = read_registered_native_owner(host, now=clock())
    if selected is None:
        raise _deny()
    approval = source_receipt_approval(selected, purpose, receipt, now=clock())
    if not callable(read_approval) or read_approval() != approval:
        raise _deny()
    request = dict(
        selected.request, phase='publish-source-identity', source_purpose=purpose, source_receipt_wire=receipt.hex()
    )
    with NativeProviderMetadataReaders(host, selected, clock) as readers:

        def current(value):
            readers.current()
            if read_approval() != approval or not _time(selected.request['issued_at']) <= clock() < _time(
                selected.request['expires_at']
            ):
                raise _deny()
            return value

        def read_pin(role):
            if role != 'provider:' + purpose:
                raise _deny()
            current(None)
            return current(readers.read_pin(role))

        ports = host_job.ProtectedNativeSetupHostPorts(
            read_scope=lambda: current(request['scope']),
            read_owner_authorities=lambda: current((host.pin, ())),
            read_native_pin=read_pin,
            read_policy_generation=lambda: None,
            read_catalog_fingerprint=lambda: current(request['catalog_fingerprint']),
            read_catalog_approval=lambda: current(request['catalog_fingerprint']),
            read_intent_approval=lambda: None,
            read_package_fingerprint=lambda: None,
            read_renewal_approval=lambda: None,
            read_role_mounts=lambda: {},
        )
        result = transport.qualify_owner_operation_result(
            request, transport.invoke_native_setup_operator(request, ports=ports, clock=clock)
        )
        if source_receipt_approval(selected, purpose, receipt, now=clock()) != approval:
            raise _deny()
        return current(result)


def source_batch_approval(selected, receipts, *, now):
    """One owner decision for exact independently signed source receipts.

    This combines existing phase permissions without creating any signer,
    endpoint, material grant, host access, or execution. Empty/changed
    receipt cohorts cannot be silently prepared as successful enrollment.
    """
    if type(selected) is not RegisteredNativeOwner or type(receipts) is not dict:
        raise _deny()
    registered = {p for p, row in selected.catalog['sources'].items() if row['state'] == 'registered'}
    if not registered or set(receipts) != registered:
        raise _deny()
    renewal = selected.request['predecessor_fingerprint'] is not None
    return sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_batch_preparation_approval.v1',
                scope=selected.request['scope'],
                catalog_fingerprint=selected.request['catalog_fingerprint'],
                registration_fingerprint=sha256(selected.wire).hexdigest(),
                generation=source_generation_approval(selected),
                receipts={p: source_receipt_approval(selected, p, receipts[p], now=now) for p in sorted(registered)},
                enrollment=source_renewal_adoption_approval(selected)
                if renewal
                else source_enrollment_approval(selected),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def prepare_registered_source_batch(host, receipts, *, read_approval, clock):
    """Fixed installer batch; exact one-shot phases, no uncertain mutation retry.

    On completion a later call only verifies the durable record and actual
    owner enrollment readback. A pending but unconfirmed batch is not replayed.
    Activation and user-facing package review remain separate decisions.
    """
    try:
        selected = read_registered_native_owner(host, now=clock())
        if selected is None or type(receipts) is not dict or not callable(read_approval):
            raise _deny()
        receipts = dict(receipts)
        approval = source_batch_approval(selected, receipts, now=clock())
        renewal = selected.request['predecessor_fingerprint'] is not None

        # Exact immutable receipt bytes were verified above. Their windows
        # remain binding on every nested authorization read. Requalify the
        # complete signed registration and receipt cohort at phase boundaries;
        # the stock role already verifies current native pins independently.
        windows = []
        for purpose, receipt in receipts.items():
            body = _verify_envelope(receipt, bytes.fromhex(selected.catalog['sources'][purpose]['public_key']))
            windows.append((_time(body['issued_at']), _time(body['expires_at'])))
        windows = tuple(windows)

        def fast_current():
            now = clock()
            if (
                read_approval() != approval
                or not _time(selected.request['issued_at']) <= now < _time(selected.request['expires_at'])
                or any(not issued <= now < expires for issued, expires in windows)
            ):
                raise _deny()
            # Re-read the exact protected immutable selection and catalog
            # chain bytes, instead of re-verifying every signature thousands
            # of times inside the stock owner's independently guarded phase.
            require_registered_current(host, selected, now=now)

        def current():
            fast_current()
            if (
                read_registered_native_owner(host, now=clock()) != selected
                or source_batch_approval(selected, receipts, now=clock()) != approval
            ):
                raise _deny()
            fast_current()

        def phase_approval(value):
            current()

            def read():
                fast_current()
                return value

            return read

        current()
        prefix = 'native-source-owner-batch-' + selected.request['catalog_fingerprint']
        claim = canonical(
            dict(
                schema='kaori.automation.native_source_batch_claim.v1',
                approval=approval,
                registration_fingerprint=sha256(selected.wire).hexdigest(),
            )
        )
        fd = issuer._directory_fd(host.directory)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _active(host, fd, clock()) != selected or read_approval() != approval:
                raise _deny()
            pending = journal._optional(fd, prefix + '.pending')
            completed = journal._optional(fd, prefix + '.completed')
            if pending is not None or completed is not None:
                if pending != claim or completed is None:
                    raise _deny()
            else:
                journal._create(fd, prefix + '.pending', claim)
        finally:
            os.close(fd)

        def readback():
            current()
            actual = (
                read_registered_source_renewal(host, selected, clock=clock)
                if renewal
                else read_registered_source_enrollment(host, selected, clock=clock)
            )
            if (
                type(actual) is not dict
                or actual.get('registered_count') != len(receipts)
                or actual.get('unavailable_count') != len(PURPOSES) - len(receipts)
            ):
                raise _deny()
            current()
            return actual

        if completed is not None:
            actual = readback()
            if completed != canonical(
                dict(schema='kaori.automation.native_source_batch_completed.v1', approval=approval, readback=actual)
            ):
                raise _deny()
            return actual

        generation = prepare_registered_source_generation(
            host, read_approval=phase_approval(source_generation_approval(selected)), clock=clock
        )
        if generation.get('leaf_count') != 6:
            raise _deny()
        for purpose, receipt in sorted(receipts.items()):
            result = publish_registered_source_receipt(
                host,
                purpose,
                receipt,
                read_approval=phase_approval(source_receipt_approval(selected, purpose, receipt, now=clock())),
                clock=clock,
            )
            if result.get('state') != 'published' or result.get('receipt_fingerprint') != sha256(receipt).hexdigest():
                raise _deny()
        if renewal:
            prepare_registered_source_renewal(
                host, read_approval=phase_approval(source_renewal_adoption_approval(selected)), clock=clock
            )
        else:
            prepare_registered_source_enrollment(
                host, read_approval=phase_approval(source_enrollment_approval(selected)), clock=clock
            )
        actual = readback()
        completion = canonical(
            dict(schema='kaori.automation.native_source_batch_completed.v1', approval=approval, readback=actual)
        )
        fd = issuer._directory_fd(host.directory)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if (
                _active(host, fd, clock()) != selected
                or read_approval() != approval
                or journal._optional(fd, prefix + '.pending') != claim
                or journal._optional(fd, prefix + '.completed') is not None
            ):
                raise _deny()
            journal._create(fd, prefix + '.completed', completion)
        finally:
            os.close(fd)
        current()
        return actual
    except Exception:
        raise _deny() from None
