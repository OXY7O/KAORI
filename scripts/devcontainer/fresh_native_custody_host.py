"""Protected fresh installer public-intake preparation, no native authority.

The native bootstrap already owns the exact target, locks and schema
receipt. This adapter generates only ten independent local workload keys
and renders three public plans through the canonical offline child job.
It does not accept a root credential, start a provider, send a request,
or grant authority. The independent owner must approve the resulting exact
cohort before any native provisioning.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from uuid import UUID

from scripts import worker_custody_recovery as recovery
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer.managed_technical_custody_once import _require_lifecycle_locks
from scripts.devcontainer.portable_docker import PARENT, PROJECT, source_path
from scripts.devcontainer.portable_worker_custody_setup import (
    MANAGED_TECHNICAL_CLAIM,
    RELATIVE,
    RUNTIME_RELATIVE,
    TECHNICAL_RELATIVE,
    _docker,
    _git,
    _read_private,
    plan_command,
)

GROUPS = ((RELATIVE, False, False), (RUNTIME_RELATIVE, True, False), (TECHNICAL_RELATIVE, False, True))
PREPARATION_CLAIM = records.PREPARATION_CLAIM


@dataclass(frozen=True, slots=True, repr=False)
class FreshHostSelectionPorts:
    """Authenticated initial installer option, not an application feature flag."""

    read_selected_binding: Callable
    clock: Callable


def _deny():
    return ValueError('Fresh protected custody preparation unqualified or incomplete; preserve target, no retry')


def _state(project):
    if type(project) is not str or PROJECT.fullmatch(project) is None:
        raise _deny()
    state = PARENT / project
    info = state.lstat()
    if (
        state.resolve(strict=True) != state
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 1000
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise _deny()
    return state


def _read_fresh_binding(project, cluster, *, retired=False):
    """Re-derive current exact native fresh bootstrap state, never an installed target."""
    if os.geteuid() != 1000 or os.getenv('KAORI_PORTABLE_PROJECT') != project or str(UUID(cluster)) != cluster:
        raise _deny()
    state = _state(project)
    _require_lifecycle_locks(state)
    if any(os.path.lexists(state / name) for name in ('installed-source', 'cluster-id')):
        raise _deny()
    if not retired and os.path.lexists(state / 'native-local-recovery-verified'):
        raise _deny()
    preinit = state / 'native-preinit'
    info = preinit.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 1000
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size != 0
    ):
        raise _deny()
    source = _git('rev-parse', 'HEAD')
    if (
        _git('status', '--porcelain', '--untracked-files=all')
        or _read_private(state / 'prepared-source', 128) != (source + chr(10)).encode('ascii')
        or _read_private(state / 'native-schema-ready', 128) != (source + ' ' + cluster + chr(10)).encode('ascii')
    ):
        raise _deny()
    if retired:
        receipt = state / 'native-local-recovery-verified'
        if not os.path.lexists(receipt) or _read_private(receipt, 128) != (source + ' ' + cluster + chr(10)).encode(
            'ascii'
        ):
            raise _deny()
    cid = _docker(
        'ps',
        '--no-trunc',
        '-q',
        '--filter',
        'label=com.docker.compose.project=' + project,
        '--filter',
        'label=com.docker.compose.service=workspace',
    )
    if re.fullmatch(r'[a-f0-9]{64}', cid) is None:
        raise _deny()
    image = _docker('inspect', '--type', 'container', '--format', '{{.Image}}', cid)
    binding = cohort.FreshCustodyBinding(project, cluster, source, image)
    if (
        not cohort._binding_valid(binding)
        or _docker(
            'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
        )
        != project
    ):
        raise _deny()
    checkout = os.environ['KAORI_PORTABLE_SOURCE']
    source_path(checkout, 'app')
    source_path(checkout, 'scripts')
    _require_lifecycle_locks(state)
    return binding, checkout


def _create_once(path, raw):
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


def _render_intake(binding, checkout, *, runtime, technical):
    args = plan_command(
        project=binding.project,
        cluster=binding.cluster,
        source=binding.source,
        image=binding.image,
        checkout=checkout,
        runtime=runtime,
        technical=technical,
    )
    return subprocess.check_output(['docker', *args], timeout=30)


def prepare_fresh_custody_host(*, project, cluster, ports):
    """One initial installer selection; create protected workload plans only.

    Requires a qualified virgin native bootstrap, explicit selection from the
    independent installer, and the existing target locks. An interrupted
    creation retains the claim and partial local state. No automatic retry.
    """
    try:
        if type(ports) is not FreshHostSelectionPorts or not all(
            callable(p) for p in (ports.read_selected_binding, ports.clock)
        ):
            raise _deny()
        binding, checkout = _read_fresh_binding(project, cluster)
        state = _state(project)

        def current():
            if _read_fresh_binding(project, cluster) != (binding, checkout) or ports.read_selected_binding() != binding:
                raise _deny()

        current()
        if any(
            os.path.lexists(state / name)
            for name in (
                PREPARATION_CLAIM,
                records.PROVISION_CLAIM,
                MANAGED_TECHNICAL_CLAIM,
                RELATIVE,
                RUNTIME_RELATIVE,
                TECHNICAL_RELATIVE,
                'combined-independent-witness',
            )
        ):
            raise _deny()
        _create_once(state / PREPARATION_CLAIM, records.preparation_record(asdict(binding)))
        old_umask = os.umask(0o077)
        try:
            # Narrow, empty destination for a root-only public receipt job.
            # Never expose the project state or workload key directories to it.
            approval_root = state / 'combined-independent-witness'
            approval_root.mkdir(mode=0o700)
            (approval_root / 'fresh-custody-approval').mkdir(mode=0o700)
            for directory in (approval_root, state):
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            for relative, runtime, technical in GROUPS:
                current()
                folder = state / relative
                folder.mkdir(mode=0o700, exist_ok=False)
                (folder / 'output').mkdir(mode=0o700)
                private = folder / 'identities'
                private.mkdir(mode=0o700)
                for purpose in recovery.purposes(runtime, technical):
                    current()
                    pem = private / (purpose + '.pem')
                    pub = folder / (purpose + '.pub')
                    with pem.open('xb') as stream:
                        subprocess.run(
                            ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072'],
                            stdout=stream,
                            stderr=subprocess.DEVNULL,
                            check=True,
                            timeout=60,
                        )
                    pem.chmod(0o600)
                    with pub.open('xb') as stream:
                        subprocess.run(
                            ['openssl', 'pkey', '-in', str(pem), '-pubout'],
                            stdout=stream,
                            stderr=subprocess.DEVNULL,
                            check=True,
                            timeout=15,
                        )
                    pub.chmod(0o600)
                current()
                raw = _render_intake(binding, checkout, runtime=runtime, technical=technical)
                recovery.parse_intake(
                    raw,
                    project=project,
                    cluster=cluster,
                    source=binding.source,
                    image=binding.image,
                    now=ports.clock(),
                    runtime=runtime,
                    technical=technical,
                )
                _create_once(folder / 'intake.json', raw)
                current()
        finally:
            os.umask(old_umask)

        def read_binding():
            current()
            return binding

        def read_intakes():
            current()
            return tuple(_read_private(state / relative / 'intake.json', 16384) for relative, _, _ in GROUPS)

        result = cohort.prepare_fresh_custody_cohort(
            binding=binding, ports=cohort.FreshCustodyReadPorts(read_binding, read_intakes, ports.clock, lambda: None)
        )
        current()
        return result
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class FreshHostApprovalPorts:
    # Independently authenticated existing installer approval, never a UI flag.
    read_approved_fingerprint: Callable


def reserve_fresh_native_provision(value, *, ports):
    """Consume the independently approved exact native attempt before launching it."""
    try:
        if (
            type(value) is not cohort.FreshCustodyCohort
            or type(ports) is not FreshHostApprovalPorts
            or not callable(ports.read_approved_fingerprint)
        ):
            raise _deny()
        binding = value.binding
        state = _state(binding.project)
        checkout = _read_fresh_binding(binding.project, binding.cluster)[1]

        # The authenticated owner verifier checks its independently pinned
        # signed receipt and current expiry. Native child rechecks it too.
        def current():
            if (
                _read_fresh_binding(binding.project, binding.cluster) != (binding, checkout)
                or ports.read_approved_fingerprint() != value.fingerprint
                or _read_private(state / PREPARATION_CLAIM, 4096) != records.preparation_record(asdict(binding))
                or tuple(_read_private(state / relative / 'intake.json', 16384) for relative in records.GROUPS)
                != value.raw_intakes
            ):
                raise _deny()

        current()
        if os.path.lexists(state / records.PROVISION_CLAIM):
            raise _deny()
        _create_once(state / records.PROVISION_CLAIM, records.provision_claim(asdict(binding), value.fingerprint))
        current()
        if _read_private(state / records.PROVISION_CLAIM, 4096) != records.provision_claim(
            asdict(binding), value.fingerprint
        ):
            raise _deny()
    except Exception:
        raise _deny() from None


@dataclass(frozen=True, slots=True, repr=False)
class FreshHostRetirementPorts:
    read_retirement: Callable
    read_native_pin: Callable


def publish_fresh_custody_host(value, pending, *, ports):
    """Only the protected installer after existing native retirement/readback.

    Publish the three historical public handoffs once. Until the final
    exact cohort marker is recorded all readers must regard any partial
    publication as unqualified. Never delete partial state or automatically
    retry through another entry point.
    """
    try:
        if (
            type(value) is not cohort.FreshCustodyCohort
            or type(ports) is not FreshHostRetirementPorts
            or not all(callable(p) for p in (ports.read_retirement, ports.read_native_pin))
        ):
            raise _deny()
        binding = value.binding
        state = _state(binding.project)
        checkout = _read_fresh_binding(binding.project, binding.cluster, retired=True)[1]

        def current():
            if (
                _read_fresh_binding(binding.project, binding.cluster, retired=True) != (binding, checkout)
                or _read_private(state / PREPARATION_CLAIM, 4096) != records.preparation_record(asdict(binding))
                or _read_private(state / records.PROVISION_CLAIM, 4096)
                != records.provision_claim(asdict(binding), value.fingerprint)
                or tuple(_read_private(state / relative / 'intake.json', 16384) for relative in records.GROUPS)
                != value.raw_intakes
            ):
                raise _deny()

        current()
        if any(os.path.lexists(state / name) for name in (records.PUBLICATION_PENDING, records.PUBLICATION_VERIFIED)):
            raise _deny()
        for relative in records.GROUPS:
            out = state / relative / 'output'
            info = out.lstat()
            if (
                out.resolve(strict=True) != out
                or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 1000
                or stat.S_IMODE(info.st_mode) != 0o700
                or list(out.iterdir())
            ):
                raise _deny()
        result = cohort.finalize_fresh_custody(
            value, pending, read_retirement=ports.read_retirement, read_native_pin=ports.read_native_pin
        )
        raw = records.publication_record(asdict(binding), value.fingerprint, value.raw_intakes, result)
        current()
        _create_once(state / records.PUBLICATION_PENDING, raw)
        for relative, proof in zip(records.GROUPS, result, strict=True):
            current()
            _create_once(state / relative / 'output' / 'public-pins.json', proof)
        current()
        if (
            tuple(_read_private(state / relative / 'output' / 'public-pins.json', 16384) for relative in records.GROUPS)
            != result
            or cohort.finalize_fresh_custody(
                value, pending, read_retirement=ports.read_retirement, read_native_pin=ports.read_native_pin
            )
            != result
        ):
            raise _deny()
        _create_once(state / records.PUBLICATION_VERIFIED, raw)
        records.require_completed_fresh_custody(state, binding.project, binding.cluster, binding.source, binding.image)
    except Exception:
        raise _deny() from None
