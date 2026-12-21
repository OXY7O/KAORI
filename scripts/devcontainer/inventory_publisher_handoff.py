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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('workspace', 'check', 'review'))
    parser.add_argument('--connection', required=True, type=int)
    for field in ('target', 'source', 'image', 'cluster'):
        parser.add_argument('--' + field)
    args = parser.parse_args()
    try:
        if not 1 <= args.connection <= 2_147_483_647:
            raise ValueError()
        if args.action == 'workspace':
            return workspace_prepare(args)
        return local_handoff(args.connection, review=args.action == 'review')
    except (OSError, RuntimeError, AttributeError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        raise SystemExit('Publisher handoff could not be prepared; existing installation unchanged.') from None


if __name__ == '__main__':
    raise SystemExit(main())
