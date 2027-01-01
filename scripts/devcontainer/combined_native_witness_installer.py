"""Automatic public native witness installation and create-only delivery.

Source candidate only: exact project-private mount contracts are available to
a future separately admitted installer/controller. No mount, signing identity
or producer is registered by this module. Writers possess only public bytes;
they do not have a native signing identity or provider credential.
"""

from __future__ import annotations

import fcntl
import json
import os
import posixpath
import stat
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from app.bootstrap.combined_technical_witness_readback import _PART_BYTES, _SCHEMA
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_dns_policy import qualify_combined_dns_policy
from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
from app.infrastructure_automation.remote_combined_technical_result import verify_combined_technical_handoff
from app.infrastructure_automation.remote_combined_technical_summary import qualify_combined_technical_summary
from app.infrastructure_automation.remote_combined_technical_witness_authority import (
    PURPOSES,
    qualify_combined_witness_appointment,
)
from app.infrastructure_automation.remote_combined_technical_witness_bundle import decode_combined_witness_bundle
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.security.authority_files import list_authority_files, read_authority_file
from scripts.devcontainer.combined_native_provider_readback import provider_reader_mounts, provider_writer_mount
from scripts.devcontainer.combined_native_provider_registration import (
    NativeProviderRegistry,
    current_native_provider_registry,
)
from scripts.devcontainer.combined_native_witness_producer import (
    NativeWitnessInstallation,
    ProducedNativeWitnessBundle,
    _current,
)
from scripts.devcontainer.issuer_receipt import _read_public_install_file, _write_once_public_receipt
from scripts.devcontainer.portable_docker import PROJECT, VOLUME, private_subpath

_PREFIX = 'combined-independent-witness'
_READ = {
    'authority': '/run/kaori/combined-independent-witness-authority',
    'evidence': '/run/kaori/combined-independent-witness-evidence',
    'policy': '/run/kaori/combined-provider-dns-policy',
}
_WRITE = {role: path + '-writer' for role, path in _READ.items()}


@dataclass(frozen=True, slots=True, repr=False)
class NativeWitnessPublication:
    project: str
    attempt_nonce: str
    installation_fingerprint: str
    root_public_key: bytes
    authority_files: tuple[tuple[str, bytes], ...]
    evidence_files: tuple[tuple[str, bytes], ...]


def _deny():
    return AutomationPilotDenied('Native witness public installation or publication refused')


def _subpath(project, role, policy_generation=None):
    if type(project) is not str or PROJECT.fullmatch(project) is None or role not in _READ:
        raise _deny()
    if role == 'policy':
        if not _digest(policy_generation):
            raise _deny()
        return private_subpath(project, f'{_PREFIX}/policy/{policy_generation}')
    return private_subpath(project, f'{_PREFIX}/{role}')


def native_witness_mounts(project: str, role: str, *, policy_generation: str | None = None) -> tuple[str, ...]:
    """Fixed install-owned role mount declarations; no actual Docker invocation."""
    if type(project) is not str or PROJECT.fullmatch(project) is None:
        raise _deny()
    if role == 'provider-reader':
        return provider_reader_mounts(project)
    if type(role) is str and role.startswith('provider-writer:'):
        return (provider_writer_mount(project, role.split(':', 1)[1]),)
    declared = {
        'authority-writer': (('authority', False), ('evidence', True)),
        'evidence-writer': (('evidence', False),),
        'policy-writer': (('policy', False),),
        'policy-reader': (('policy', True),),
        'result-owner': (('authority', True), ('evidence', True), ('policy', True)),
        'passive-worker': (),
    }
    if role not in declared:
        raise _deny()
    mounts = []
    for name, readonly in declared[role]:
        # Result owner may be installed before an approved policy exists; it
        # must see genuine absence, not a caller-controlled placeholder.
        if name == 'policy' and role == 'result-owner' and policy_generation is None:
            continue
        subpath = _subpath(project, name, policy_generation)
        target = _READ[name] if readonly else _WRITE[name]
        mount = f'type=volume,source={VOLUME},volume-subpath={subpath},volume-nocopy,target={target}'
        if readonly:
            mount += ',readonly'
        mounts.append(mount)
    return tuple(mounts)


@dataclass(frozen=True, slots=True, repr=False)
class NativeWitnessTopology:
    installation: NativeWitnessInstallation
    registry: NativeProviderRegistry
    policy_generation: str | None
    roles: tuple[tuple[str, tuple[str, ...]], ...]


def _native_witness_topology_projection(installation, registry, *, policy_generation):
    # Pure projection of a package whose signature, native source and pin
    # currentness have already been independently qualified by its caller.
    # This cannot be used alone as authority or mounted-installation proof.
    if policy_generation is not None and not _digest(policy_generation):
        raise _deny()
    if any(r.purpose == 'dns_resolution' for r in registry.registrations) and policy_generation is None:
        raise _deny()
    project = installation.scope.project
    names = ['authority-writer', 'evidence-writer', 'result-owner', 'provider-reader', 'passive-worker']
    if policy_generation is not None:
        names.extend(('policy-writer', 'policy-reader'))
    names.extend('provider-writer:' + r.purpose for r in registry.registrations)
    roles = {role: native_witness_mounts(project, role, policy_generation=policy_generation) for role in names}
    roles['coordinator'] = roles['provider-reader'] + roles['result-owner']
    return NativeWitnessTopology(installation, registry, policy_generation, tuple(sorted(roles.items())))


def prepare_native_witness_topology(
    installation, registry, *, read_installation, read_registry, clock, policy_generation=None
):
    """Exact public mount plan for protected installer composition, not a launch."""
    try:
        current_native_provider_registry(
            registry, installation, read_registry=read_registry, read_installation=read_installation, clock=clock
        )
        topology = _native_witness_topology_projection(installation, registry, policy_generation=policy_generation)
        current_native_provider_registry(
            registry, installation, read_registry=read_registry, read_installation=read_installation, clock=clock
        )
        return topology
    except Exception:
        raise _deny() from None


def qualify_native_witness_topology(topology, *, read_installation, read_registry, clock, read_role_mounts):
    """Read back exact protected witness mounts; passive worker must have none."""
    try:
        if type(topology) is not NativeWitnessTopology:
            raise _deny()
        expected = prepare_native_witness_topology(
            topology.installation,
            topology.registry,
            read_installation=read_installation,
            read_registry=read_registry,
            clock=clock,
            policy_generation=topology.policy_generation,
        )
        if expected != topology or read_role_mounts() != dict(expected.roles):
            raise _deny()
        current_native_provider_registry(
            topology.registry,
            topology.installation,
            read_registry=read_registry,
            read_installation=read_installation,
            clock=clock,
        )
        if read_role_mounts() != dict(expected.roles):
            raise _deny()
        return expected
    except Exception:
        raise _deny() from None


def _open_writer(project, role, policy_generation=None):
    if os.geteuid() != 0:
        raise _deny()
    source = _subpath(project, role, policy_generation)
    destination = _WRITE[role]
    suffix = '/volumes/' + VOLUME + '/_data/' + source
    rows = [
        f
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(f := line.split()) > 8 and f[4] == destination
    ]
    if (
        len(rows) != 1
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or 'rw' not in rows[0][5].split(',')
        or 'ro' in rows[0][5].split(',')
    ):
        raise _deny()
    fd = os.open(destination, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or os.fstatvfs(fd).f_flag & os.ST_RDONLY
        ):
            raise _deny()
        return fd
    except BaseException:
        os.close(fd)
        raise


def _current_installation(installation, clock, read_current):
    if (
        type(installation) is not NativeWitnessInstallation
        or read_current() != installation
        or not installation.issued_at <= clock() < installation.expires_at
    ):
        raise _deny()
    return dict(installation.pins)


def _read(fd, name, limit):
    try:
        return _read_public_install_file(fd, name, limit)
    except FileNotFoundError:
        return None


def _write(fd, name, raw, check):
    check()
    if _write_once_public_receipt(fd, name, raw, check) != raw:
        raise _deny()
    check()


def install_native_public_root(
    installation: NativeWitnessInstallation,
    role: str,
    *,
    clock: Callable[[], datetime],
    read_current: Callable[[], NativeWitnessInstallation | None],
    policy_generation: str | None = None,
) -> None:
    """Install only the exact independently authenticated public pin, once."""
    fd = None
    try:
        if role not in ('authority', 'policy'):
            raise _deny()
        pin_role, name = ('appointment', 'root.pub') if role == 'authority' else ('dns-policy', 'policy-root.pub')
        pin = _current_installation(installation, clock, read_current)[pin_role]

        def check():
            if _current_installation(installation, clock, read_current)[pin_role] != pin:
                raise _deny()

        fd = _open_writer(installation.scope.project, role, policy_generation)
        fcntl.flock(fd, fcntl.LOCK_EX)
        prior = _read(fd, name, 32)
        if prior is not None and prior != pin.public_key:
            raise _deny()
        _write(fd, name, pin.public_key, check)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def prepare_native_witness_publication(
    *,
    installation,
    produced,
    context,
    binding,
    targets,
    result_wire,
    root_key,
    receipt_wire,
    not_before,
    not_after,
    clock,
    read_current,
    excluded_keys,
) -> NativeWitnessPublication:
    """Independent owner recomputes exact public evidence before either writer."""
    try:
        now = clock()
        if type(produced) is not ProducedNativeWitnessBundle:
            raise _deny()
        signed = verify_combined_technical_handoff(
            result_wire,
            binding=binding,
            targets=targets,
            root_key=root_key,
            receipt_wire=receipt_wire,
            not_before=not_before,
            not_after=not_after,
            now=now,
        )
        receipt = verify_combined_technical_key_receipt(
            receipt_wire, binding=binding, root_key=root_key, not_before=not_before, not_after=not_after, now=now
        )
        excluded = tuple(set((*excluded_keys, root_key.public_bytes_raw(), receipt.result_key)))
        pins = _current(installation, binding, now, read_current, excluded)
        if produced.appointment.root_public_key != pins['appointment'].public_key:
            raise _deny()
        appointment = qualify_combined_witness_appointment(
            produced.appointment,
            binding=binding,
            not_before=not_before,
            not_after=not_after,
            now=now,
            excluded_keys=excluded,
        )
        if appointment.expires_at > installation.expires_at or any(
            (appointment.pins[p].public_key, appointment.pins[p].authority_ref)
            != (pins['witness:' + p].public_key, pins['witness:' + p].authority_ref)
            for p in PURPOSES
        ):
            raise _deny()
        decoded = decode_combined_witness_bundle(
            produced.bundle_wire,
            appointment=produced.appointment,
            binding=binding,
            result_fingerprint=signed.fingerprint,
            not_before=not_before,
            not_after=not_after,
            now=now,
            excluded_keys=excluded,
        )
        summary = qualify_combined_technical_summary(
            result_wire,
            context=context,
            binding=binding,
            targets=targets,
            root_key=root_key,
            receipt_wire=receipt_wire,
            not_before=not_before,
            not_after=not_after,
            now=now,
            witness_appointment=produced.appointment,
            independent_witnesses=decoded.witnesses,
            clock_reference_wire=decoded.clock_reference_wire,
            clock_observer_key=decoded.clock_observer_key,
            clock_reference_authority_ref=decoded.clock_reference_authority_ref,
            excluded_observer_keys=excluded,
        )
        if (
            summary != produced.summary
            or summary['full_preflight_verified'] is not False
            or summary['execution_authorized'] is not False
        ):
            raise _deny()
        _current(installation, binding, clock(), read_current, excluded)
        prefix = 'attempt-' + binding.attempt_nonce
        bundle = produced.bundle_wire
        manifest = canonical_statement(
            {
                'schema': _SCHEMA,
                'binding': binding.statement(),
                'result_fingerprint': signed.fingerprint,
                'appointment_fingerprint': produced.appointment.expected_fingerprint,
                'bundle_fingerprint': sha256(bundle).hexdigest(),
                'bundle_bytes': len(bundle),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
        return NativeWitnessPublication(
            installation.scope.project,
            binding.attempt_nonce,
            installation.fingerprint,
            pins['appointment'].public_key,
            ((prefix + '.appointment', produced.appointment.wire), (prefix + '.json', manifest)),
            tuple(
                (f'{prefix}-part-{i:02d}.bin', bundle[offset : offset + _PART_BYTES])
                for i, offset in enumerate(range(0, len(bundle), _PART_BYTES))
            ),
        )
    except Exception:
        raise _deny() from None


def _validate_publication(project, publication, read_current):
    if (
        type(publication) is not NativeWitnessPublication
        or project != publication.project
        or not _digest(publication.attempt_nonce)
        or read_current() != publication
    ):
        raise _deny()
    prefix = 'attempt-' + publication.attempt_nonce
    if (
        tuple(n for n, _ in publication.authority_files) != (prefix + '.appointment', prefix + '.json')
        or not 1 <= len(publication.evidence_files) <= 16
        or any(
            type(raw) is not bytes or not 0 < len(raw) <= _PART_BYTES
            for _, raw in publication.authority_files + publication.evidence_files
        )
        or tuple(n for n, _ in publication.evidence_files)
        != tuple(f'{prefix}-part-{i:02d}.bin' for i in range(len(publication.evidence_files)))
    ):
        raise _deny()
    manifest = json.loads(publication.authority_files[-1][1])
    bundle = b''.join(raw for _, raw in publication.evidence_files)
    if (
        canonical_statement(manifest) != publication.authority_files[-1][1]
        or manifest['schema'] != _SCHEMA
        or manifest['binding']['attempt_nonce'] != publication.attempt_nonce
        or manifest['appointment_fingerprint'] != sha256(publication.authority_files[0][1]).hexdigest()
        or manifest['bundle_fingerprint'] != sha256(bundle).hexdigest()
        or manifest['bundle_bytes'] != len(bundle)
    ):
        raise _deny()
    return prefix


def _write_batch(fd, prefix, files, check):
    check()
    names = tuple(sorted(name for name in os.listdir(fd) if name.startswith(prefix)))
    expected = tuple(sorted(name for name, _ in files))
    if names:
        # Already complete matching immutable evidence can be reconciled.
        # A partial attempt is never automatically resumed or overwritten.
        if names != expected or any(_read(fd, name, len(raw)) != raw for name, raw in files):
            raise _deny()
        check()
        return 'already-recorded'
    for name, raw in files:
        _write(fd, name, raw, check)
    if tuple(sorted(name for name in os.listdir(fd) if name.startswith(prefix))) != expected or any(
        _read(fd, name, len(raw)) != raw for name, raw in files
    ):
        raise _deny()
    check()
    return 'published'


def publish_native_witness_evidence(project, publication, *, read_current):
    fd = None
    try:
        prefix = _validate_publication(project, publication, read_current)
        fd = _open_writer(project, 'evidence')
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _write_batch(
            fd, prefix, publication.evidence_files, lambda: _validate_publication(project, publication, read_current)
        )
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def publish_native_witness_authority(project, publication, *, read_current):
    fd = None
    try:
        prefix = _validate_publication(project, publication, read_current)
        fd = _open_writer(project, 'authority')
        fcntl.flock(fd, fcntl.LOCK_EX)

        def check():
            _validate_publication(project, publication, read_current)
            if _read(fd, 'root.pub', 32) != publication.root_public_key:
                raise _deny()
            path = Path(_READ['evidence'])
            if list_authority_files(path, prefix, max_matches=16) != tuple(
                name for name, _ in publication.evidence_files
            ) or any(
                read_authority_file(path, name, max_bytes=len(raw)) != raw for name, raw in publication.evidence_files
            ):
                raise _deny()

        # Evidence writer must complete first. Appointment is attached next,
        # and exact owner pin manifest becomes visible last. No replacement.
        return _write_batch(fd, prefix, publication.authority_files, check)
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def publish_native_dns_policy(
    *,
    installation,
    base_context,
    targets,
    wire,
    expected_fingerprint,
    scope_expires_at,
    clock,
    read_current,
    read_provider_policy,
):
    """Publish one immutable provider-owned policy generation before request.

    A changed policy uses a newly installed generation subpath. The existing
    consumer mount never gets overwritten in the middle of an attempt.
    """
    fd = None
    try:
        pins = _current_installation(installation, clock, read_current)
        root = pins['dns-policy'].public_key
        if base_context.connection_id != installation.scope.connection_id or read_provider_policy() != (
            wire,
            expected_fingerprint,
        ):
            raise _deny()

        def check():
            if _current_installation(installation, clock, read_current)[
                'dns-policy'
            ].public_key != root or read_provider_policy() != (wire, expected_fingerprint):
                raise _deny()
            qualify_combined_dns_policy(
                wire,
                root_public_key=root,
                expected_fingerprint=expected_fingerprint,
                base_context=base_context,
                targets=targets,
                scope_expires_at=scope_expires_at,
                now=clock(),
            )
            if _read(fd, 'policy-root.pub', 32) != root:
                raise _deny()

        fd = _open_writer(installation.scope.project, 'policy', expected_fingerprint)
        fcntl.flock(fd, fcntl.LOCK_EX)
        prefix = f'connection-{base_context.connection_id}-'
        return _write_batch(
            fd, prefix, ((prefix + 'policy.json', wire), (prefix + 'pin', expected_fingerprint.encode('ascii'))), check
        )
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def publish_preinstall_native_dns_policy(
    *,
    intent,
    expected_generation,
    read_current_intent,
    read_signed,
    read_context,
    read_active_generation,
    clock,
):
    """Deliver the exact native-signed policy before installation composition.

    This public-only writer consumes a separately completed, independently
    approved signer record and exact current owner/custody/source intent.
    It never creates a fake installation, acquires a role or updates an
    active generation. Partial or foreign content is preserved and refused.
    """
    from app.infrastructure_automation.remote_result_handoff import _timestamp
    from scripts.devcontainer.combined_native_installation_package import _window
    from scripts.devcontainer.native_preinstall_dns_policy_signer import (
        NativePreinstallDnsPolicyIntent,
        SignedPreinstallDnsPolicy,
    )

    fd = None
    try:
        if type(intent) is not NativePreinstallDnsPolicyIntent or not _digest(expected_generation):
            raise _deny()
        signed = read_signed()
        if (
            type(signed) is not SignedPreinstallDnsPolicy
            or signed.intent_fingerprint != intent.fingerprint
            or signed.generation != expected_generation
            or type(signed.wire) is not bytes
            or sha256(signed.wire).hexdigest() != expected_generation
            or canonical_statement(json.loads(signed.wire)['payload']) != intent.review.statement
        ):
            raise _deny()
        payload = json.loads(intent.review.statement)
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        started = clock()
        active = read_active_generation()
        base_context, targets, scope_expires_at = read_context()
        if (active is not None and not _digest(active)) or base_context.connection_id != intent.scope.connection_id:
            raise _deny()
        writing = False

        def check():
            if (
                read_current_intent() != intent
                or read_signed() != signed
                or read_context() != (base_context, targets, scope_expires_at)
                or read_active_generation() != active
                or writing
                and active == expected_generation
            ):
                raise _deny()
            current = clock()
            if not _window(issued, expires, current) or current < started:
                raise _deny()
            result = qualify_combined_dns_policy(
                signed.wire,
                root_public_key=intent.pin.public_key,
                expected_fingerprint=expected_generation,
                base_context=base_context,
                targets=targets,
                scope_expires_at=scope_expires_at,
                now=current,
            )
            finished = clock()
            if result != signed.policy or not _window(issued, expires, finished) or finished < current:
                raise _deny()

        check()
        fd = _open_writer(intent.scope.project, 'policy', expected_generation)
        fcntl.flock(fd, fcntl.LOCK_EX)
        writing = not os.listdir(fd)
        check()
        prefix = f'connection-{base_context.connection_id}-'
        return _write_batch(
            fd,
            '',
            (
                ('policy-root.pub', intent.pin.public_key),
                (prefix + 'policy.json', signed.wire),
                (prefix + 'pin', expected_generation.encode('ascii')),
            ),
            check,
        )
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)
