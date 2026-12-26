"""Prepare publisher review from the running local installation (public inputs only)."""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
_RECEIPT = """
import json,sys
from pathlib import Path
p=Path("/kaori-state")/sys.argv[1]
assert p.is_dir() and not p.is_symlink()
names=("installed-source","cluster-id")
files=[p/n for n in names]
assert all(f.is_file() and not f.is_symlink() and 0 < f.stat().st_size < 100 for f in files)
print(json.dumps([f.read_text(encoding="ascii").strip() for f in files]))
"""


class ReviewUnavailable(ValueError):
    pass


def load_latest_review(connection: int):
    from app.infrastructure_automation.kubernetes.inventory_publication_audit import _latest

    return _latest(connection, lock=False)


def prepare_live_candidate(**kwargs):
    from scripts.devcontainer.inventory_enrollment_candidate import prepare_candidate

    return prepare_candidate(**kwargs)


def current_candidate(*, connection: int, now: datetime, **kwargs) -> dict:
    event = load_latest_review(connection)
    data = event.metadata_json if event is not None else None
    if not isinstance(data, dict) or data.get('state') != 'reviewed':
        raise ReviewUnavailable('No current inventory review.')
    requester = data.get('requester_id')
    expiry = datetime.fromisoformat(str(data.get('expires_at') or ''))
    if type(requester) is not int or requester < 1 or expiry.utcoffset() != timedelta(0) or now >= expiry:
        raise ReviewUnavailable('Inventory review is no longer current.')
    candidate = prepare_live_candidate(
        connection=connection, now=now, requester=requester, review_event=event.id, **kwargs
    )
    return {'requester': requester, 'candidate': candidate}


def workspace_prepare(args) -> int:
    if os.environ.get('APP_ENV') != 'development' or os.geteuid() != 1000:
        raise ValueError('Local workspace required.')
    launcher = ROOT / '.vscode/automation-review.py'
    os.environ.update(runpy.run_path(str(launcher))['publisher_review_scope']())
    provider = int(os.environ.get('KAORI_LOCAL_INVENTORY_PROVIDER_ID', '0'))
    if provider < 1 or os.environ.get('KAORI_LOCAL_INVENTORY_KV_MOUNT') != 'kaori-automation':
        raise ValueError('Approved local inventory scope unavailable.')
    public = sys.stdin.buffer.read(1025)
    if not 0 < len(public) <= 1024 or not public.startswith(b'-----BEGIN PUBLIC KEY-----\n'):
        raise ValueError('Publisher public PEM unavailable.')
    with redirect_stdout(sys.stderr):
        from run import app

        with app.app_context():
            try:
                bundle = current_candidate(
                    target=args.target,
                    source=args.source,
                    image=args.image,
                    cluster=args.cluster,
                    provider=provider,
                    connection=args.connection,
                    public_pem=public.decode('ascii'),
                    now=datetime.now(UTC),
                )
            except ReviewUnavailable:
                return 42
    sys.stdout.write(json.dumps(bundle, sort_keys=True, separators=(',', ':'), ensure_ascii=True))
    return 0


def _stage_source_clean() -> bool:
    """Apply the existing staging prerequisites before asking the signer to act."""
    for mode in ([], ['--cached']):
        status = subprocess.run(
            ['git', 'diff', '--quiet', *mode, '--'], cwd=ROOT, check=False, timeout=10
        ).returncode
        if status == 1:
            return False
        if status != 0:
            raise ValueError('Could not verify publisher stage source.')
    untracked = subprocess.check_output(
        ['git', 'ls-files', '--others', '--exclude-standard', '-z', '--', 'app', 'scripts'],
        cwd=ROOT, timeout=10,
    )
    return not untracked


def _publisher_stage_source_compatible(installed: str, candidate: str) -> bool:
    result = subprocess.run(
        [
            'bash', '-c',
            'source scripts/devcontainer/fresh-common.sh && publisher_tooling_source_compatible "$1" "$2"',
            'publisher-stage-source', installed, candidate,
        ],
        cwd=ROOT,
        check=False,
        timeout=20,
    )
    if result.returncode not in (0, 1):
        raise ValueError('Could not verify publisher stage source.')
    return result.returncode == 0


def local_handoff(connection: int, *, review: bool) -> int:
    from scripts.devcontainer.inventory_publisher_identity import ensure_publisher_identity

    if review and not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise ValueError('Use the private deployment terminal for approval.')
    if not _stage_source_clean():
        print('PUBLISHER_HANDOFF=BLOCKED_UNREVIEWED_LOCAL_SOURCE', file=sys.stderr)
        return 43
    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    context, _, identity, tool_source = host['preflight']()
    project = 'kaori-dev-fresh-vscode-' + identity[:16]
    volume = host['STATE_VOLUME']
    dkr = ['docker', '--context', context]
    role = subprocess.check_output(
        [*dkr, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', volume], text=True, timeout=10
    ).strip()
    if role != 'portable-operator-state-v1':
        raise ValueError('Exact existing installation required.')
    operator_image = host['prepare_operator'](context, tool_source)
    receipts = subprocess.check_output(
        [
            *dkr,
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--user',
            '1000:1000',
            '--entrypoint',
            'python',
            '--mount',
            f'type=volume,source={volume},target=/kaori-state,readonly,volume-nocopy',
            operator_image,
            '-I',
            '-B',
            '-c',
            _RECEIPT,
            project,
        ],
        text=True,
        timeout=20,
    )
    source, cluster = json.loads(receipts)
    if re.fullmatch(r'[a-f0-9]{40}', source) is None or str(UUID(cluster)) != cluster:
        raise ValueError('Exact installation receipt required.')
    if not _publisher_stage_source_compatible(source, tool_source):
        print('PUBLISHER_HANDOFF=BLOCKED_PUBLISHER_STAGE_SOURCE', file=sys.stderr)
        return 44
    workspace = subprocess.check_output(
        [
            *dkr,
            'ps',
            '-q',
            '--no-trunc',
            '--filter',
            'label=com.docker.compose.project=' + project,
            '--filter',
            'label=com.docker.compose.service=workspace',
        ],
        text=True,
        timeout=10,
    ).strip()
    if re.fullmatch(r'[a-f0-9]{64}', workspace) is None:
        raise ValueError('Unique running workspace required.')
    image = subprocess.check_output(
        [*dkr, 'inspect', '--format', '{{.Image}}', workspace], text=True, timeout=10
    ).strip()
    if re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None:
        raise ValueError('Immutable workspace image required.')
    custody = Path.home() / '.kaori-publisher-identities' / identity / cluster / str(connection)
    if not (custody / 'publisher.pem').is_file() or not (custody / 'publisher.pub').is_file():
        raise ValueError('Prepare the exact publisher identity first.')
    public = ensure_publisher_identity(custody)
    result = subprocess.run(
        [
            *dkr,
            'exec',
            '-i',
            '-u',
            '1000:1000',
            '-w',
            '/workspace/kaori',
            '-e',
            'APP_ENV=development',
            '-e',
            'FLASK_SKIP_DOTENV=1',
            workspace,
            'python',
            '-B',
            '-m',
            'scripts.devcontainer.inventory_publisher_handoff',
            'workspace',
            '--connection',
            str(connection),
            '--target',
            project,
            '--source',
            source,
            '--image',
            image,
            '--cluster',
            cluster,
        ],
        input=public,
        stdout=subprocess.PIPE,
        check=False,
        timeout=30,
    )
    if result.returncode == 42:
        print('PUBLISHER_HANDOFF=NEEDS_CURRENT_INVENTORY_REVIEW')
        return 42
    if result.returncode or not 0 < len(result.stdout) <= 32768:
        raise ValueError('Could not derive current public publisher candidate.')
    packet = json.loads(result.stdout)
    if not review:
        print('PUBLISHER_HANDOFF=READY_FOR_PRIVATE_DEPLOYMENT_REVIEW')
        return 0
    return subprocess.run(
        [
            sys.executable,
            '-m',
            'scripts.devcontainer.inventory_publisher_deployment_review',
            '--requester',
            str(packet['requester']),
        ],
        input=json.dumps(packet['candidate'], separators=(',', ':'), sort_keys=True).encode('ascii'),
        cwd=ROOT,
        check=False,
    ).returncode




def setup_observation_command(*, target: str, volume: str, tool_image: str, installed_image: str,
                              installed: str, cluster: str, db_version: int,
                              preview_connection: int | None = None) -> list[str]:
    """Use the same protected immutable observation for proposal and intake."""
    if (
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
        or volume != 'kaori-dev-native-portable-state-v1'
        or any(re.fullmatch(r'sha256:[a-f0-9]{64}', value) is None for value in (tool_image, installed_image))
        or re.fullmatch(r'[a-f0-9]{40}', installed) is None or str(UUID(cluster)) != cluster
        or type(db_version) is not int or not 0 < db_version < 2**31
        or (preview_connection is not None and (type(preview_connection) is not int
                                                or not 0 < preview_connection < 2**31))
    ):
        raise ValueError('Exact isolated initial setup observer binding required.')
    return [
        'run', '--rm', '-i', '--pull', 'never', '--network', target+'_default', '--read-only',
        '--user', '1000:1000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=32m',
        '--mount', f'type=volume,source={volume},target=/run/kaori/setup-db/postgresql-runtime.json,readonly,'
                   f'volume-nocopy,volume-subpath={target}/startup/postgresql-runtime.json',
        '--mount', f'type=volume,source={volume},target=/run/kaori/postgres-ca.crt,readonly,'
                   f'volume-nocopy,volume-subpath={target}/ca/ca.crt',
        '--mount', f'type=volume,source={volume},target=/run/kaori/setup-provider-ca.crt,readonly,'
                   f'volume-nocopy,volume-subpath={target}/public-ca.crt',
        '--mount', f'type=volume,source={target}-issuer-authority,target=/run/kaori/issuer-authority,readonly,volume-nocopy',
        '-e', 'APP_ENV=development', '-e', 'FLASK_SKIP_DOTENV=1',
        '-e', 'KAORI_INTERNAL_SECRET_STORE_PROVIDER=openbao',
        '-e', 'KAORI_INTERNAL_SECRET_STORE_ENDPOINT=https://secret-store:8200',
        '-e', 'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
        '-e', 'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/setup-provider-ca.crt',
        '--entrypoint', 'python', tool_image, '-B', '-m', 'scripts.devcontainer.inventory_enrollment_intake',
        '--target', target, '--source', installed, '--image', installed_image, '--cluster', cluster,
        '--setup-only', '--db-version', str(db_version),
        *(['--preview-connection', str(preview_connection)] if preview_connection is not None else []),
    ]


_SETUP_METADATA = r"""
import json
from pathlib import Path
from scripts.devcontainer.inventory_publisher_activation import read_protected
p=Path("/state")
source,_=read_protected(p,"installed-source",0o600,size=100)
cluster,_=read_protected(p,"cluster-id",0o600,size=100)
proof,_=read_protected(p,"native-local-recovery-verified",0o600,size=100)
src,cl=source.decode("ascii").strip(),cluster.decode("ascii").strip()
assert proof==f"{src} {cl}\n".encode("ascii")
raw,_=read_protected(p/"startup","postgresql-runtime.json",0o600)
version=json.loads(raw)["version"]
assert type(version) is int and 0<version<2**31
print(json.dumps([src,cl,version]))
"""


def initial_setup_handoff(connection: int) -> int:
    """Independent deployment setup, deliberately before the single checker decision."""
    from scripts.devcontainer.inventory_publisher_identity import ensure_publisher_identity

    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)) or not _stage_source_clean():
        raise ValueError('Clean exact checkout and private deployment terminal required.')
    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    context, _, identity, revision = host['preflight']()
    target = 'kaori-dev-fresh-vscode-' + identity[:16]
    volume = host['STATE_VOLUME']
    docker = ['docker', '--context', context]
    for name, label, expected in (
        (volume, 'io.kaori.role', 'portable-operator-state-v1'),
        (target+'-issuer-authority', 'org.kaori.issuer-authority.project', target),
    ):
        value = subprocess.check_output([*docker, 'volume', 'inspect', '--format',
                                         '{{index .Labels "'+label+'"}}', name], text=True, timeout=10).strip()
        if value != expected:
            raise ValueError('Existing exact installer or independent deployment pin unavailable.')
    tool_image = host['prepare_publisher_tooling_image'](context, revision)
    metadata = subprocess.check_output([
        *docker, 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only', '--user', '1000:1000',
        '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--mount', f'type=volume,source={volume},target=/state,readonly,volume-nocopy,volume-subpath={target}',
        '--entrypoint', 'python', tool_image, '-B', '-c', _SETUP_METADATA,
    ], text=True, timeout=20)
    installed, cluster, version = json.loads(metadata)
    if not _publisher_stage_source_compatible(installed, revision):
        raise ValueError('Exact reviewed publisher tooling transition required.')
    workspace = subprocess.check_output([
        *docker, 'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={target}',
        '--filter', 'label=com.docker.compose.service=workspace',
    ], text=True, timeout=10).strip()
    if re.fullmatch(r'[a-f0-9]{64}', workspace) is None:
        raise ValueError('Unique existing Development workspace required.')
    image = subprocess.check_output([*docker,'inspect','--format','{{.Image}}',workspace], text=True, timeout=10).strip()
    label = subprocess.check_output([*docker,'image','inspect','--format',
                                     '{{index .Config.Labels "org.opencontainers.image.revision"}}',image],
                                     text=True, timeout=10).strip()
    if label != installed:
        raise ValueError('Existing installation image differs.')
    custody = Path.home() / '.kaori-publisher-identities' / identity / cluster / str(connection)
    if not (custody/'publisher.pem').is_file() or not (custody/'publisher.pub').is_file():
        raise ValueError('Prepare the exact deployment publisher identity first.')
    public = ensure_publisher_identity(custody)
    args = setup_observation_command(target=target, volume=volume, tool_image=tool_image, installed_image=image,
                                     installed=installed, cluster=cluster, db_version=version,
                                     preview_connection=connection)
    observed = subprocess.run([*docker, *args], input=public, stdout=subprocess.PIPE, check=False, timeout=40)
    if observed.returncode != 0 or not 0 < len(observed.stdout) <= 32768:
        raise ValueError('No current protected pending inventory setup proposal.')
    packet = json.loads(observed.stdout)
    return subprocess.run([sys.executable, '-m', 'scripts.devcontainer.inventory_publisher_deployment_review',
                           '--requester', str(packet['requester'])],
                          input=json.dumps(packet['candidate'], sort_keys=True).encode('ascii'),
                          cwd=ROOT, check=False).returncode


def pending_material_command(*, target: str, volume: str, tool_image: str, installed_image: str,
                             installed: str, tooling: str, cluster: str, db_version: int, connection: int,
                             key: Path, reconcile: bool = False) -> list[str]:
    """One immutable local installer, without the editor checkout or daemon socket."""
    if (
        re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', target) is None
        or volume != 'kaori-dev-native-portable-state-v1'
        or any(re.fullmatch(r'sha256:[a-f0-9]{64}', value) is None for value in (tool_image, installed_image))
        or any(re.fullmatch(r'[a-f0-9]{40}', value) is None for value in (installed, tooling))
        or str(UUID(cluster)) != cluster
        or any(type(value) is not int or not 0 < value < 2**31 for value in (db_version, connection))
        or not key.is_absolute() or any(char in str(key) for char in (',', '\n', '\r', '$'))
    ):
        raise ValueError('Exact pending material installer binding required.')
    return [
        'run', '--rm', '-i', '--pull', 'never', '--network', target + '_default',
        '--read-only', '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'DAC_OVERRIDE', '--cap-add', 'CHOWN',
        '--security-opt', 'no-new-privileges:true', '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=32m',
        '--mount', f'type=volume,source={volume},target=/kaori-global.lock,readonly,volume-nocopy,volume-subpath=lifecycle.lock',
        '--mount', f'type=volume,source={volume},target=/kaori-state/{target},readonly,volume-nocopy,volume-subpath={target}',
        '--mount', f'type=volume,source={volume},target=/kaori-publisher-target/{target},volume-nocopy,volume-subpath={target}',
        '--mount', f'type=bind,source={key},target=/run/kaori/publisher-input/publisher.pem,readonly',
        '--entrypoint', 'python', tool_image, '-B', '-m', 'scripts.devcontainer.inventory_publisher_activation',
        '--target', target, '--source', installed, '--tooling', tooling, '--image', installed_image,
        '--cluster', cluster, '--plan-db-version', str(db_version), '--expected-connection', str(connection),
        '--stage-editor-pending', '--prepare-authentication-budget',
        *(['--reconcile-expired'] if reconcile else []),
    ]


_PENDING_METADATA = """
import json,sys
from pathlib import Path
from scripts.devcontainer.inventory_publisher_activation import read_protected
p=Path("/state")
source,_=read_protected(p,"installed-source",0o600,size=100)
cluster,_=read_protected(p,"cluster-id",0o600,size=100)
staged,_=read_protected(p,"local-inventory-enrollment-staged",0o444,size=512)
src,tool,cl,image,digest=staged.decode("ascii").strip().split(" ")
assert (src,cl)==(source.decode("ascii").strip(),cluster.decode("ascii").strip())
raw,_=read_protected(p/"startup","postgresql-runtime.json",0o600)
version=json.loads(raw)["version"]
assert type(version) is int and 0<version<2**31
signed=None
if (p/"publisher-web-switch.verified").exists() or (p/"publisher-web-switch.verified").is_symlink():
    from scripts.devcontainer.portable_docker import qualified_canonical_switch_receipt
    receipt,_=read_protected(p,"publisher-web-switch.verified",0o600,size=512)
    original,revision,cluster,runtime,fingerprint,authority=receipt.decode("ascii").strip().split(" ")
    assert (original,cluster)==(src,cl)
    assert qualified_canonical_switch_receipt(p,installed=src,revision=revision,cluster=cl,image=runtime,fingerprint=fingerprint)
    signed=[revision,runtime]
print(json.dumps([src,tool,cl,image,version,signed]))
"""


def _signed_pending_host_compatible(recorded: str, current: str) -> bool:
    if not all(re.fullmatch(r'[a-f0-9]{40}', value) for value in (recorded, current)):
        return False
    if recorded == current:
        return True
    ancestor = subprocess.run(['git', 'merge-base', '--is-ancestor', recorded, current],
                              cwd=ROOT, check=False, timeout=10)
    if ancestor.returncode != 0:
        return False
    changed = subprocess.check_output(['git', 'diff', '--name-only', '--no-renames', recorded, current],
                                      cwd=ROOT, text=True, timeout=10).splitlines()
    return set(changed) <= {
        'scripts/devcontainer/inventory_publisher_handoff.py',
        'scripts/devcontainer/lifecycle.sh',
        'scripts/devcontainer/portable_docker.py',
        'scripts/devcontainer/inventory_editor_overlap_observation.py',
        'tests/unit/test_devcontainer_publisher_activation.py',
        'tests/unit/test_publisher_web_overlap_observation.py',
        'tests/unit/test_devcontainer_inventory_publisher_handoff.py',
        'deploy/server/secret-store/INVENTORY_PUBLISHER.md',
    }


def _qualify_signed_pending_runtime(*, signed: list[str], current: str, observed: str, read_only: bool,
                                    live_revision: str, reconcile: bool) -> str:
    if len(signed) != 2:
        raise ValueError('Exact signed workspace receipt required.')
    recorded, image = signed
    if (not reconcile or not read_only or observed != image or live_revision != recorded
            or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
            or not _signed_pending_host_compatible(recorded, current)):
        raise ValueError('Exact immutable signed runtime required for existing-generation reconciliation.')
    return image


def stage_pending_material_handoff(connection: int, *, reconcile: bool = False) -> int:
    """Canonical private setup path; no repeat inventory approval or runtime rebuild."""
    from scripts.devcontainer.inventory_publisher_identity import ensure_publisher_identity

    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)) or not _stage_source_clean():
        raise ValueError('A clean exact checkout and private installer terminal are required.')
    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    context, _, identity, sha = host['preflight']()
    target = 'kaori-dev-fresh-vscode-' + identity[:16]
    volume = host['STATE_VOLUME']
    docker = ['docker', '--context', context]
    role = subprocess.check_output(
        [*docker, 'volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', volume],
        text=True, timeout=10,
    ).strip()
    if role != 'portable-operator-state-v1':
        raise ValueError('Exact existing installation required.')
    # This is a separate cached protected tooling image, never a workspace
    # replacement or a native migration for editor source changes.
    tool_image = host['prepare_publisher_tooling_image'](context, sha)
    binding = subprocess.check_output([
        *docker, 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
        '--user', '1000:1000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
        '--mount', f'type=volume,source={volume},target=/state,readonly,volume-nocopy,volume-subpath={target}',
        '--entrypoint', 'python', tool_image, '-B', '-c', _PENDING_METADATA,
    ], text=True, timeout=20)
    if not 0 < len(binding) <= 1024:
        raise ValueError('Protected pending installer binding unavailable.')
    installed, tooling, cluster, installed_image, version, signed = json.loads(binding)
    if signed is None and not _publisher_stage_source_compatible(installed, sha):
        raise ValueError('Exact reviewed publisher tooling transition required.')
    workspace = subprocess.check_output([
        *docker, 'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={target}',
        '--filter', 'label=com.docker.compose.service=workspace',
    ], text=True, timeout=10).strip()
    if re.fullmatch(r'[a-f0-9]{64}', workspace) is None:
        raise ValueError('Unique existing Development workspace required.')
    observed = subprocess.check_output([*docker, 'inspect', '--format', '{{.Image}}', workspace],
                                       text=True, timeout=10).strip()
    label = subprocess.check_output([
        *docker, 'image', 'inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.revision"}}',
        installed_image,
    ], text=True, timeout=10).strip()
    network = subprocess.check_output([
        *docker, 'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', target+'_default',
    ], text=True, timeout=10).strip()
    if label != installed or network != target:
        raise ValueError('Installed image or isolated target network differs.')
    if signed is None:
        if observed != installed_image:
            raise ValueError('Installed image differs.')
    else:
        readonly = subprocess.check_output(
            [*docker, 'inspect', '--format', '{{.HostConfig.ReadonlyRootfs}} {{.State.Running}}', workspace],
            text=True, timeout=10,
        ).strip() == 'true true'
        revision = subprocess.check_output(
            [*docker, 'image', 'inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.revision"}}', observed],
            text=True, timeout=10,
        ).strip()
        tool_image = _qualify_signed_pending_runtime(signed=signed, current=sha, observed=observed,
                                                    read_only=readonly, live_revision=revision, reconcile=reconcile)
    def confirm_no_pending_services():
        from scripts.devcontainer.portable_docker import PENDING_DEV_SERVICES

        for service in PENDING_DEV_SERVICES:
            if subprocess.check_output([
                *docker, 'ps', '-a', '-q', '--filter', f'label=com.docker.compose.project={target}',
                '--filter', f'label=com.docker.compose.service={service}',
            ], text=True, timeout=10).strip():
                raise ValueError('Preserve existing pending publisher/checker services.')

    if reconcile:
        confirm_no_pending_services()
    custody = Path.home() / '.kaori-publisher-identities' / identity / cluster / str(connection)
    if not (custody / 'publisher.pem').is_file() or not (custody / 'publisher.pub').is_file():
        raise ValueError('Original enrolled publisher identity required.')
    public = ensure_publisher_identity(custody)
    args = pending_material_command(target=target, volume=volume, tool_image=tool_image,
                                    installed_image=installed_image, installed=installed, tooling=tooling,
                                    cluster=cluster, db_version=version, connection=connection,
                                    key=custody / 'publisher.pem', reconcile=reconcile)
    phrase = f'{"RECONCILE" if reconcile else "STAGE"} {target} {connection}'
    if reconcile:
        print(f'Preserve expired request evidence, rebind only existing protected identities, and reconcile the exact canonical Authentication audit route for {target}, connection {connection}.')
        print('No new signer, roles, enrollment, provider grant, Publish, workspace switch, or Apply.')
    else:
        print(f'Prepare only isolated inventory publisher and pending checker material for {target}, connection {connection}.')
        print('Prepare separate scoped Redis and PostgreSQL identities only; no inventory decision, provider grant, Publish, workspace switch, or Apply.')
    if input(f'Type {phrase} to continue: ').strip() != phrase:
        raise ValueError('Installer confirmation did not match target.')
    if (subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip() != sha
            or not _stage_source_clean()):
        raise ValueError('Reviewed tooling changed during confirmation.')
    if reconcile:
        confirm_no_pending_services()
    if signed is not None:
        current_workspace = subprocess.check_output([
            *docker, 'ps', '--no-trunc', '-q', '--filter', f'label=com.docker.compose.project={target}',
            '--filter', 'label=com.docker.compose.service=workspace',
        ], text=True, timeout=10).strip()
        if current_workspace != workspace:
            raise ValueError('Signed workspace changed during confirmation.')
        current_identity = subprocess.check_output([
            *docker, 'inspect', '--format', '{{.Image}} {{.HostConfig.ReadonlyRootfs}} {{.State.Running}}', workspace,
        ], text=True, timeout=10).strip()
        if current_identity != f'{tool_image} true true':
            raise ValueError('Signed workspace changed during confirmation.')
    result = subprocess.run([*docker, *args], input=public, check=False)
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('workspace', 'check', 'review', 'stage-pending-material', 'review-initial-setup', 'reconcile-pending-material'))
    parser.add_argument('--connection', required=True, type=int)
    for field in ('target', 'source', 'image', 'cluster'):
        parser.add_argument('--' + field)
    args = parser.parse_args()
    try:
        if not 1 <= args.connection <= 2_147_483_647:
            raise ValueError()
        if args.action == 'workspace':
            return workspace_prepare(args)
        if args.action == 'review-initial-setup':
            return initial_setup_handoff(args.connection)
        if args.action == 'stage-pending-material':
            return stage_pending_material_handoff(args.connection)
        if args.action == 'reconcile-pending-material':
            return stage_pending_material_handoff(args.connection, reconcile=True)
        return local_handoff(args.connection, review=args.action == 'review')
    except (OSError, RuntimeError, AttributeError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Publisher handoff could not be prepared; existing installation unchanged.') from None


if __name__ == '__main__':
    raise SystemExit(main())
