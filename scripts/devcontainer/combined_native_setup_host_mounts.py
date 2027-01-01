"""Stock portable owner: prepare public leaves and qualify actual role mounts.

Only the separately approved native package generation is accepted. Directory
claims are exact narrow local volume mounts, never a root job on the entire
deployment volume. Role probes are transient, networkless and read metadata
only; they do not start a provider, controller, worker or operational service.
The in-process readback is bound to the same protected lifecycle and current
directory identities. A partial claim is preserved and cannot be retried.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from dataclasses import replace
from hashlib import sha256

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer.combined_native_setup_host_cycle import (
    ProtectedNativeSetupCyclePorts,
    install_approved_native_setup,
)
from scripts.devcontainer.combined_native_setup_launch import PURPOSES, canonical, validate_native_setup_request
from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.portable_worker_custody_setup import _binding

PREFIX = 'combined-independent-witness/'
TARGET = '/run/kaori/native-setup-directory'
READ_TARGETS = {
    'authority': '/run/kaori/combined-independent-witness-authority',
    'evidence': '/run/kaori/combined-independent-witness-evidence',
    'policy': '/run/kaori/combined-provider-dns-policy',
}


def _deny():
    return ValueError('Protected native setup public mount incomplete; preserve attempt')


def _leaf(relative):
    return type(relative) is str and (
        relative in ('authority', 'evidence', 'owner-review-public')
        or re.fullmatch(r'(?:installation|setup-status|policy|full-selection)/[a-f0-9]{64}', relative) is not None
        or relative in {'providers/' + p for p in PURPOSES}
        or re.fullmatch(r'source-identity/[a-f0-9]{64}/[a-f0-9]{64}/(?:' + '|'.join(PURPOSES) + r')', relative)
        is not None
        or re.fullmatch(r'source-owner-job/[a-f0-9]{64}/[a-f0-9]{64}', relative) is not None
        or re.fullmatch(r'source-active-selection/[a-f0-9]{64}', relative) is not None
    )


def source_generation_leaves(request):
    validate_native_setup_request(request)
    if request['phase'] != 'prepare-package':
        raise _deny()
    scope = request['scope']
    ref = sha256(canonical(scope)).hexdigest()
    catalog = request['catalog_fingerprint']
    initial = sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_owner_renewal_job.v1',
                operation='initial_enrollment',
                scope=scope,
                catalog_fingerprint=catalog,
            )
        )
    ).hexdigest()
    predecessor = request['predecessor_fingerprint']
    leaves = [f'source-identity/{ref}/{catalog}/{p}' for p in PURPOSES]
    leaves.extend((f'source-owner-job/{ref}/{predecessor or initial}', f'source-active-selection/{ref}'))
    if not all(_leaf(p) for p in leaves):
        raise _deny()
    return tuple(sorted(leaves))


def _mount(scope, relative, target, *, readonly):
    if not _leaf(relative):
        raise _deny()
    return (
        f'type=volume,source={VOLUME},volume-subpath={private_subpath(scope["project"], PREFIX + relative)},'
        f'volume-nocopy,target={target}' + (',readonly' if readonly else '')
    )


def qualify_public_role_plan(scope, plan):
    """The independent package phase supplies topology; reject even plausible extras."""
    plan = host._roles(plan, scope)
    _binding(scope['project'], scope['cluster'], scope['source'], scope['image'])
    registered = {role.split(':', 1)[1] for role in plan if role.startswith('provider-writer:')}
    policy = None
    if 'dns_resolution' in registered:
        rows = plan.get('policy-writer', [])
        if len(rows) != 1:
            raise _deny()
        match = re.search(
            r',volume-subpath=' + re.escape(scope['project'] + '/' + PREFIX) + r'(policy/[a-f0-9]{64}),', rows[0]
        )
        if match is None:
            raise _deny()
        policy = match.group(1)

    def read(role, ro):
        relative = policy if role == 'policy' else role
        return _mount(scope, relative, READ_TARGETS[role] + ('' if ro else '-writer'), readonly=ro)

    expected = {
        'authority-writer': [read('authority', False), read('evidence', True)],
        'evidence-writer': [read('evidence', False)],
        'result-owner': [read('authority', True), read('evidence', True)] + ([read('policy', True)] if policy else []),
        'provider-reader': [
            _mount(scope, 'providers/' + p, '/run/kaori/combined-native-provider-observation/' + p, readonly=True)
            for p in sorted(PURPOSES)
        ],
        'passive-worker': [],
    }
    if policy is not None:
        expected.update({'policy-writer': [read('policy', False)], 'policy-reader': [read('policy', True)]})
    for p in registered:
        expected['provider-writer:' + p] = [
            _mount(scope, 'providers/' + p, '/run/kaori/combined-native-provider-writer/' + p, readonly=False)
        ]
    expected['coordinator'] = expected['provider-reader'] + expected['result-owner']
    if plan != expected:
        raise _deny()
    return expected


def _mount_data(row, scope):
    parts = dict(p.split('=', 1) if '=' in p else (p, True) for p in row.split(','))
    subpath = parts['volume-subpath']
    prefix = scope['project'] + '/' + PREFIX
    if not subpath.startswith(prefix) or not _leaf(subpath[len(prefix) :]):
        raise _deny()
    return subpath[len(prefix) :], parts['target'], bool(parts.get('readonly', False))


def public_role_leaves(scope, plan):
    return {_mount_data(row, scope)[0] for rows in qualify_public_role_plan(scope, plan).values() for row in rows}


def _job(*, root, claim=False):
    return [
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--user',
        '0:0' if root else '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        *(['--cap-add', 'CHOWN'] if claim else []),
        '--security-opt',
        'no-new-privileges:true',
        '--log-driver',
        'none',
        '--label',
        'com.docker.compose.project=',
        '--label',
        'com.docker.compose.service=',
        '--label',
        'com.docker.compose.version=',
        '--entrypoint',
        'python',
    ]


# No checkout or socket enters this narrow root child. Validate the actual
# mount source and inode before transferring ownership of one new empty leaf.
_CLAIM = """
import os,stat,sys
from pathlib import Path
target,volume,subpath,dev,ino=sys.argv[1:]
rows=[r for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
      if len(r:=line.split())>8 and (r[4]==target or r[4].startswith(target+'/'))]
assert len(rows)==1 and rows[0][4]==target and rows[0][3].endswith('/volumes/'+volume+'/_data/'+subpath)
assert 'rw' in rows[0][5].split(',') and 'ro' not in rows[0][5].split(',')
fd=os.open(target,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
    info=os.fstat(fd)
    assert os.geteuid()==0 and stat.S_ISDIR(info.st_mode) and info.st_uid==1000
    assert stat.S_IMODE(info.st_mode)==0o755 and (info.st_dev,info.st_ino)==(int(dev),int(ino))
    assert not os.listdir(fd) and not os.fstatvfs(fd).f_flag & os.ST_RDONLY
    os.fchown(fd,0,0)
    os.fsync(fd)
    after=os.fstat(fd)
    assert after.st_uid==after.st_gid==0 and stat.S_IMODE(after.st_mode)==0o755 and not os.listdir(fd)
finally:
    os.close(fd)
print('NATIVE_PUBLIC_DIRECTORY=PASS')
"""

# Only inspect the exact declared mounts and directory identity/permissions;
# this Python process does not read any provider or evidence contents.
_PROBE = """
import json,os,stat,sys
from pathlib import Path
volume,expected=sys.argv[1:]; expected=json.loads(expected)
rows=[r for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
      if len(r:=line.split())>8 and r[4].startswith('/run/kaori/')]
assert len(rows)==len(expected)
for subpath,target,readonly in expected:
    matches=[r for r in rows if r[4]==target]
    assert len(matches)==1 and matches[0][3].endswith('/volumes/'+volume+'/_data/'+subpath)
    flags=matches[0][5].split(',')
    assert ('ro' if readonly else 'rw') in flags and ('rw' if readonly else 'ro') not in flags
    path=Path(target); info=path.lstat()
    assert path.resolve(strict=True)==path and stat.S_ISDIR(info.st_mode) and info.st_uid==0
    assert stat.S_IMODE(info.st_mode)==0o755 and bool(os.statvfs(path).f_flag & os.ST_RDONLY)==readonly
assert not Path('/var/run/docker.sock').exists()
print('NATIVE_PUBLIC_ROLE_MOUNTS=PASS')
"""


def directory_claim_command(scope, relative, *, device, inode):
    _binding(scope['project'], scope['cluster'], scope['source'], scope['image'])
    if not _leaf(relative) or type(device) is not int or device < 0 or type(inode) is not int or inode <= 0:
        raise _deny()
    subpath = private_subpath(scope['project'], PREFIX + relative)
    return [
        *_job(root=True, claim=True),
        '--mount',
        _mount(scope, relative, TARGET, readonly=False),
        scope['image'],
        '-B',
        '-c',
        _CLAIM,
        TARGET,
        VOLUME,
        subpath,
        str(device),
        str(inode),
    ]


def role_probe_command(scope, role, plan):
    rows = qualify_public_role_plan(scope, plan).get(role)
    if rows is None:
        raise _deny()
    expected = []
    args = _job(root=any(not r.endswith(',readonly') for r in rows))
    for row in rows:
        relative, target, readonly = _mount_data(row, scope)
        expected.append([private_subpath(scope['project'], PREFIX + relative), target, readonly])
        args += ['--mount', row]
    return [*args, scope['image'], '-B', '-c', _PROBE, VOLUME, canonical(expected).decode('ascii')]


def _run(command, outcome):
    result = subprocess.run(['docker', *command], capture_output=True, text=True, check=False, timeout=45)
    if result.returncode != 0 or result.stdout.strip() != outcome:
        raise _deny()


def _dir_identity(path, *, owner, mode):
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != owner
        or info.st_gid != owner
        or stat.S_IMODE(info.st_mode) != mode
    ):
        raise _deny()
    return info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)


class ProtectedNativePublicMounts:
    """A single locked setup attempt with real local volume mount qualification."""

    def __init__(self, request, *, checkout, ports, clock, source_generation=False, full_selection=False):
        if (
            type(ports) is not host.ProtectedNativeSetupHostPorts
            or type(source_generation) is not bool
            or type(full_selection) is not bool
            or source_generation
            and full_selection
            or request.get('phase')
            != (
                'prepare-package'
                if source_generation
                else 'prepare-full-selection'
                if full_selection
                else 'publish-package'
            )
        ):
            raise _deny()
        validate_native_setup_request(request)
        self.source_generation = source_generation
        self.full_selection = full_selection
        self.request = json.loads(canonical(request))
        self.source = request
        self.scope = self.request['scope']
        self.checkout, self.ports, self.clock = checkout, ports, clock
        self.state = host._require_host_context(self.scope, checkout)
        self.base = self.state / PREFIX.removesuffix('/')
        self.directories = {}
        self.plan = None
        self.started = False
        self.current()
        self._record(self.base, owner=1000, mode=0o700)

    def current(self):
        host._locks(self.state)
        if canonical(self.source) != canonical(self.request) or not _time(
            self.request['issued_at']
        ) <= self.clock() < _time(self.request['expires_at']):
            raise _deny()
        host.require_current_context(self.request, self.ports)
        if self.full_selection:
            host.require_full_deployment(self.request, self.ports)

    def _record(self, path, *, owner, mode):
        value = _dir_identity(path, owner=owner, mode=mode)
        if path in self.directories and self.directories[path] != value:
            raise _deny()
        self.directories[path] = value
        return value

    def _recheck(self):
        self.current()
        for path, expected in self.directories.items():
            if _dir_identity(path, owner=expected[2], mode=expected[4]) != expected:
                raise _deny()
        self.current()

    def _create(self, parent, name, mode):
        # Create through the already-qualified directory descriptor. A
        # pre-existing symlink or changed parent is never followed or repaired.
        expected = self.directories[parent]
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != expected:
                raise _deny()
            self.current()
            os.mkdir(name, mode=mode, dir_fd=fd)
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            try:
                info = os.fstat(child)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != 1000 or info.st_gid != 1000:
                    raise _deny()
                os.fchmod(child, mode)
                os.fsync(child)
            finally:
                os.close(child)
            os.fsync(fd)
        finally:
            os.close(fd)
        self._recheck()

    def _prepare(self, relative):
        if not _leaf(relative):
            raise _deny()
        self._recheck()
        path = self.base
        parts = relative.split('/')
        for part in parts[:-1]:
            parent = path
            path /= part
            if not os.path.lexists(path):
                self._create(parent, part, 0o700)
            self._record(path, owner=1000, mode=0o700)
        leaf = path / parts[-1]
        if os.path.lexists(leaf):
            # A root-owned exact prior directory is preserved, not repaired.
            # An interrupted UID1000 leaf must not be adopted automatically.
            self._record(leaf, owner=0, mode=0o755)
        else:
            self._create(path, parts[-1], 0o755)
            before = _dir_identity(leaf, owner=1000, mode=0o755)
            self.current()
            _run(
                directory_claim_command(self.scope, relative, device=before[0], inode=before[1]),
                'NATIVE_PUBLIC_DIRECTORY=PASS',
            )
            after = self._record(leaf, owner=0, mode=0o755)
            if before[:2] != after[:2]:
                raise _deny()
        parent = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        self._recheck()

    def prepare_public_directories(self, mounts):
        if self.source_generation or self.full_selection:
            raise _deny()
        expected = (
            validate_native_setup_request(self.request)[-1],
            validate_native_setup_request(dict(self.request, phase='publish-status', package_wire=None))[-1],
        )
        if tuple(mounts) != expected:
            raise _deny()
        for row in expected:
            relative, _, ro = _mount_data(row, self.scope)
            if ro:
                raise _deny()
            self._prepare(relative)

    def install_public_role_mounts(self, plan):
        if self.started or self.source_generation or self.full_selection:
            raise _deny()
        self.started = True
        approved = qualify_public_role_plan(self.scope, plan)
        self._recheck()
        for relative in sorted(public_role_leaves(self.scope, approved)):
            self._prepare(relative)
        # The actual mount proof is generated only with the independently
        # planned exact rows. No role code or long-lived dummy container.
        for role in sorted(approved):
            self._recheck()
            _run(role_probe_command(self.scope, role, approved), 'NATIVE_PUBLIC_ROLE_MOUNTS=PASS')
        self._recheck()
        self.plan = approved

    def read_role_mounts(self):
        if self.source_generation or self.full_selection or self.plan is None:
            raise _deny()
        self._recheck()
        return json.loads(canonical(self.plan))


def install_approved_native_setup_stock(request, *, checkout, ports, clock):
    """Real stock host cycle, using only qualified existing owner read ports."""
    mounts = ProtectedNativePublicMounts(request, checkout=checkout, ports=ports, clock=clock)
    return install_approved_native_setup(
        request,
        checkout=checkout,
        ports=ProtectedNativeSetupCyclePorts(
            host=replace(ports, read_role_mounts=mounts.read_role_mounts),
            prepare_public_directories=mounts.prepare_public_directories,
            install_public_role_mounts=mounts.install_public_role_mounts,
            clock=clock,
        ),
    )


def prepare_source_generation_directories_stock(request, *, checkout, ports, clock):
    """Only exact root-owned public generation leaves; no native role, receipt or active selection."""
    mounts = ProtectedNativePublicMounts(request, checkout=checkout, ports=ports, clock=clock, source_generation=True)
    leaves = source_generation_leaves(request)
    for relative in leaves:
        mounts._prepare(relative)
    mounts._recheck()
    return dict(
        state='generation_directories_prepared',
        catalog_fingerprint=request['catalog_fingerprint'],
        leaf_count=len(leaves),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )


def prepare_approved_full_selection_stock(request, *, checkout, ports, clock):
    """A separate stock phase; existing package installation is never replayed.

    The protected deployment owner provides the independently admitted exact
    plan reader. Merely installing a four-provider package is not admission.
    Before allocating even a public directory, a networkless read phase must
    qualify the signed active package, status, topology and deployment.
    """
    try:
        validate_native_setup_request(request)
        if request.get('phase') != 'prepare-full-selection' or type(ports) is not host.ProtectedNativeSetupHostPorts:
            raise _deny()
        approved = json.loads(canonical(request))
        mounts = ProtectedNativePublicMounts(request, checkout=checkout, ports=ports, clock=clock, full_selection=True)

        def current():
            if canonical(request) != canonical(approved):
                raise _deny()
            mounts.current()

        def run(phase):
            current()
            exact = dict(approved, phase=phase)
            result = host.qualify_native_setup_result(
                exact, host.launch_native_setup_phase(exact, checkout=checkout, ports=ports)
            )
            current()
            return result

        prepared = run('prepare-full-selection')
        mounts._prepare('full-selection/' + approved['intent_fingerprint'])
        current()
        published = run('publish-full-selection')
        if published['selection_fingerprint'] != prepared['selection_fingerprint']:
            raise _deny()
        mounts._recheck()
        recorded = run('read-full-selection')
        if recorded['selection_fingerprint'] != prepared['selection_fingerprint']:
            raise _deny()
        mounts._recheck()
        return recorded
    except Exception:
        raise _deny() from None


def prepare_approved_full_attachment_stock(request, *, checkout, ports, clock):
    """Read existing selection and actual policy; return exact projections only.

    This never applies Compose, launches a worker, or writes any new material.
    The protected caller must already hold the lifecycle locks and selected
    admitted deployment, and independently read the current App target context.
    """
    try:
        validate_native_setup_request(request)
        if request.get('phase') != 'read-full-attachment' or type(ports) is not host.ProtectedNativeSetupHostPorts:
            raise _deny()
        approved = json.loads(canonical(request))
        scope = approved['scope']
        state = host._require_host_context(scope, checkout)

        def current():
            host._locks(state)
            if canonical(request) != canonical(approved) or not _time(approved['issued_at']) <= clock() < _time(
                approved['expires_at']
            ):
                raise _deny()
            host.require_current_context(approved, ports)
            host.require_full_deployment(approved, ports)

        current()
        read_base = host.bind_current_full_base(approved, ports.read_full_base_context, clock=clock)
        read_base()
        guarded_ports = replace(ports, read_full_base_context=read_base)
        result = host.launch_native_setup_phase(approved, checkout=checkout, ports=guarded_ports)
        current()
        result = host.qualify_full_attachment_result(approved, result, guarded_ports)
        read_base()
        current()
        return result
    except Exception:
        raise _deny() from None


def read_existing_full_role_mounts_stock(request, *, checkout, ports, clock):
    """Independently probe the signed current topology, without recreating it."""
    try:
        # The full deployment plan is checked before/after ordinary package
        # readback. This read cannot publish, activate or touch provider keys.
        validate_native_setup_request(request)
        if request['phase'] != 'read-full-attachment':
            raise _deny()
        host.require_full_deployment(request, ports)
        full = json.loads(canonical(request))
        prepared = {k: v for k, v in full.items() if k != 'policy_generation'}
        prepared['phase'] = 'prepare-full-selection'
        validate_native_setup_request(prepared)
        mounts = ProtectedNativePublicMounts(prepared, checkout=checkout, ports=ports, clock=clock, full_selection=True)
        package_request = {k: v for k, v in prepared.items() if k != 'deployment_fingerprint'}
        package_request['phase'] = 'read-package'
        mounts.current()
        result = host.qualify_native_setup_result(
            package_request, host.launch_native_setup_phase(package_request, checkout=checkout, ports=ports)
        )
        if result['registered_count'] != 4 or result['unavailable_count'] != 0:
            raise _deny()
        plan = qualify_public_role_plan(prepared['scope'], result['roles'])
        if not all('provider-writer:' + p in plan for p in PURPOSES):
            raise _deny()
        policy = full.get('policy_generation')
        if (
            not host._hex(policy)
            or _mount(prepared['scope'], 'policy/' + policy, READ_TARGETS['policy'], readonly=True)
            not in plan['coordinator']
        ):
            raise _deny()
        # Only qualify existing root-owned leaves and exact actual mounts;
        # unlike initial setup, absence is refusal rather than creation.
        for relative in sorted(public_role_leaves(prepared['scope'], plan)):
            mounts._recheck()
            path = mounts.base
            for part in relative.split('/')[:-1]:
                path /= part
                mounts._record(path, owner=1000, mode=0o700)
            mounts._record(mounts.base / relative, owner=0, mode=0o755)
        for role in sorted(plan):
            mounts._recheck()
            _run(role_probe_command(prepared['scope'], role, plan), 'NATIVE_PUBLIC_ROLE_MOUNTS=PASS')
        mounts._recheck()

        def read():
            mounts._recheck()
            if canonical(request) != canonical(full):
                raise _deny()
            host.require_full_deployment(full, ports)
            return json.loads(canonical(plan))

        return read
    except Exception:
        raise _deny() from None
