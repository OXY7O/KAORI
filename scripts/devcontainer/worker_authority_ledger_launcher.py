"""Private operator job construction for separated reviewer and database-only roles."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

from scripts.devcontainer.portable_worker_custody_setup import (
    RELATIVE,
    RUNTIME_RELATIVE,
    _binding,
    _job,
    _mount,
    require,
)

if TYPE_CHECKING:
    from scripts.devcontainer.combined_native_full_preparation import QualifiedFullNativePreparation
    from scripts.devcontainer.combined_native_policy_review_install import QualifiedNativePolicyReaderScope

_REGISTRATION = 'worker-deployment-principals'
_SCOPE_KEYS = {
    'KAORI_LOCAL_INVENTORY_PROVIDER_ID',
    'KAORI_LOCAL_INVENTORY_KV_MOUNT',
    'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID',
    'KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT',
    'KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT',
}


class LedgerJobScope(TypedDict):
    project: str
    cluster: str
    source: str
    native_source: str
    image: str
    checkout: str
    connection_id: int
    nonce: str


def ledger_job(
    *,
    project: str,
    cluster: str,
    source: str,
    native_source: str,
    image: str,
    checkout: str,
    connection_id: int,
    nonce: str,
    operation: str,
    db_version: int | None,
    review_scope: dict[str, str] | None,
    full_native_preparation: QualifiedFullNativePreparation | None = None,
    native_policy_reader_scope: QualifiedNativePolicyReaderScope | None = None,
) -> list[str]:
    _binding(project, cluster, source, image)
    _binding(project, cluster, native_source, image)
    require(
        operation
        in (
            'prove',
            'read',
            'decision-prove',
            'decision-read',
            'result-prove',
            'result-read',
            'owner-prove',
            'owner-run',
            'owner-failure-prove',
            'owner-failure-run',
            'combined-request-prove',
            'combined-request-read',
            'combined-owner-prove',
            'combined-owner-run',
            'combined-start-prove',
            'combined-start-run',
            'combined-post-prove',
            'combined-post-run',
            'combined-post-review',
        )
        and type(connection_id) is int
        and 0 < connection_id <= 999999999
        and re.fullmatch(r'[a-f0-9]{64}', nonce) is not None,
        'Exact proof/ledger scope required',
    )
    args = _job(
        project,
        checkout,
        network='none'
        if operation
        in (
            'prove',
            'decision-prove',
            'result-prove',
            'owner-prove',
            'owner-failure-prove',
            'combined-request-prove',
            'combined-owner-prove',
            'combined-start-prove',
            'combined-post-prove',
            'combined-post-review',
        )
        else project + '_default',
    )
    for name in ('intake.json', 'output/public-pins.json'):
        args += [
            '--mount',
            _mount(project, RELATIVE + '/' + name, '/run/kaori/worker-attachment-input/' + name.rsplit('/', 1)[-1]),
        ]
    args += ['--mount', _mount(project, _REGISTRATION + '/registration', '/run/kaori/worker-deployment-principals')]
    if operation in (
        'prove',
        'decision-prove',
        'result-prove',
        'owner-prove',
        'owner-failure-prove',
        'combined-request-prove',
        'combined-owner-prove',
        'combined-start-prove',
        'combined-post-prove',
        'combined-post-review',
    ):
        require(db_version is None and review_scope is None, 'Signer never receives database scope')
        if operation in (
            'decision-prove',
            'result-prove',
            'owner-prove',
            'owner-failure-prove',
            'combined-request-prove',
            'combined-owner-prove',
            'combined-start-prove',
            'combined-post-prove',
            'combined-post-review',
        ):
            args += ['--interactive']
        args += [
            '--mount',
            _mount(project, _REGISTRATION + '/reviewer/identity.pem', '/run/kaori/principal-role/identity.pem'),
        ]
    else:
        require(
            type(db_version) is int
            and 0 < db_version <= 999999999
            and type(review_scope) is dict
            and set(review_scope) == _SCOPE_KEYS,
            'Exact independent current local review configuration required',
        )
        assert review_scope is not None
        require(
            all(
                re.fullmatch(r'[1-9][0-9]{0,8}', review_scope[k]) is not None
                for k in ('KAORI_LOCAL_INVENTORY_PROVIDER_ID', 'KAORI_LOCAL_OPENBAO_INVENTORY_PROVIDER_ID')
            )
            and review_scope['KAORI_LOCAL_INVENTORY_KV_MOUNT']
            == review_scope['KAORI_LOCAL_OPENBAO_INVENTORY_MOUNT']
            == 'kaori-automation'
            and review_scope['KAORI_LOCAL_OPENBAO_AUTOMATION_ENVIRONMENT'] == 'development',
            'Exact Development inventory scope required',
        )
        args += [
            '--interactive',
            '--mount',
            _mount(project, 'startup/postgresql-runtime.json', '/run/kaori/setup-db/postgresql-runtime.json'),
            '--mount',
            _mount(project, 'ca/ca.crt', '/run/kaori/postgres-ca.crt'),
            '--mount',
            _mount(project, 'public-ca.crt', '/run/kaori/setup-provider-ca.crt'),
            '--mount',
            f'type=volume,source={project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            '--mount',
            f'type=volume,source={project}-ssh-trust-authority,target=/run/kaori/ssh-trust-authority,volume-nocopy,readonly',
        ]
        if operation in ('decision-read', 'result-read', 'owner-run', 'owner-failure-run', 'combined-request-read'):
            args += [
                '--mount',
                f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
            ]
        if operation in ('result-read', 'owner-run', 'owner-failure-run'):
            args += [
                '--mount',
                f'type=volume,source={project}-remote-review-source,target=/run/kaori/remote-preflight-source,volume-nocopy,readonly',
            ]
        if operation in ('combined-request-read', 'combined-owner-run', 'combined-start-run', 'combined-post-run'):
            args += [
                '--mount',
                f'type=volume,source={project}-remote-combined-technical-source,target=/run/kaori/remote-combined-technical-source,volume-nocopy,readonly',
            ]
        env = {
            'APP_ENV': 'development',
            'FLASK_SKIP_DOTENV': '1',
            'KAORI_DEV_VSCODE_NATIVE': '1',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW': '1',
            'KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW': '1',
            'KAORI_INTERNAL_SECRET_STORE_PROVIDER': 'openbao',
            'KAORI_INTERNAL_SECRET_STORE_ENDPOINT': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS': 'https://secret-store:8200',
            'INTEGRATION_OPENBAO_CA_BUNDLE': '/run/kaori/setup-provider-ca.crt',
            **review_scope,
        }
        for key, value in sorted(env.items()):
            args += ['-e', key + '=' + value]
    if operation in (
        'combined-owner-prove',
        'combined-owner-run',
        'combined-start-prove',
        'combined-start-run',
        'combined-post-prove',
        'combined-post-run',
        'combined-post-review',
    ):
        # Only installed public files; no custody or provider private identity.
        args += [
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
            '--mount',
            _mount(project, RUNTIME_RELATIVE + '/intake.json', '/run/kaori/runtime-authority-input/intake.json'),
            '--mount',
            _mount(
                project,
                RUNTIME_RELATIVE + '/output/public-pins.json',
                '/run/kaori/runtime-authority-input/public-pins.json',
            ),
        ]
    if native_policy_reader_scope is not None:
        from scripts.devcontainer.combined_native_policy_review_install import native_pre_request_reader_mounts

        require(full_native_preparation is None, 'Exact one native reader scope required')
        for mount in native_pre_request_reader_mounts(
            native_policy_reader_scope,
            project=project,
            cluster=cluster,
            source=source,
            image=image,
            connection_id=connection_id,
            operation=operation,
        ):
            args += ['--mount', mount]
    if full_native_preparation is not None:
        from scripts.devcontainer.combined_native_full_preparation import full_native_reader_mounts

        for mount in full_native_reader_mounts(
            full_native_preparation,
            project=project,
            cluster=cluster,
            source=source,
            image=image,
            connection_id=connection_id,
            operation=operation,
        ):
            args += ['--mount', mount]
    return [
        *args,
        image,
        '-B',
        '-m',
        'scripts.devcontainer.worker_ledger_transport',
        operation,
        project,
        cluster,
        native_source,
        image,
        str(connection_id),
        nonce,
        str(db_version) if db_version is not None else '-',
    ]


# The active official Debug process supplies only the exact nonsecret selectors.
# Its private environment and any other process values never leave the workspace.
_DEBUG_SCOPE = r"""
import json,runpy
from pathlib import Path
scope=runpy.run_path('/workspace/kaori/.vscode/automation-review.py')['publisher_review_scope']()
required={'APP_ENV':'development','KAORI_DEV_VSCODE_NATIVE':'1','KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW':'1','KAORI_LOCAL_REMOTE_PREFLIGHT_REVIEW':'1',**scope}
found=False
for pid in Path('/proc').iterdir():
 if not pid.name.isdigit(): continue
 try:
  args=(pid/'cmdline').read_bytes().split(b'\0')
  if b'/workspace/kaori/.vscode/automation-review.py' not in args or b'--port=5443' not in args: continue
  selected={}
  for item in (pid/'environ').read_bytes().split(b'\0'):
   key,_,value=item.partition(b'=')
   if key.decode('ascii',errors='ignore') in required: selected[key.decode('ascii')]=value.decode('ascii')
  if selected==required: found=True
 except (OSError,UnicodeError): continue
assert found,'Current canonical Debug review scope missing'
print(json.dumps(scope,sort_keys=True,separators=(',',':')))
"""


@dataclass(frozen=True, slots=True, repr=False)
class BoundLedger:
    project: str
    cluster: str
    source: str
    native_source: str
    image: str
    checkout: str
    connection_id: int
    db_version: int
    review_scope: dict[str, str]
    appointment: bytes
    intake: bytes
    handoff: bytes
    require_current: Callable[[], None]
    close: Callable[[], bool] = lambda: True
    full_native_preparation: QualifiedFullNativePreparation | None = None
    native_policy_reader_scope: QualifiedNativePolicyReaderScope | None = None


def _native_source_current(git, head):
    # Porcelain v2 emits the actual HEAD and complete worktree state in
    # one fresh Git read. Only known branch metadata and zero status rows
    # are accepted; a dirty, unborn, malformed or foreign HEAD is refused.
    if type(head) is not str or re.fullmatch(r'[a-f0-9]{40}', head) is None:
        return False
    try:
        rows = git('status', '--porcelain=v2', '--branch', '--untracked-files=all', '--no-ahead-behind').splitlines()
        if (
            not 2 <= len(rows) <= 4
            or rows[0] != '# branch.oid ' + head
            or re.fullmatch(r'# branch.head (?:\(detached\)|[^\s]+)', rows[1]) is None
        ):
            return False
        if len(rows) >= 3 and re.fullmatch(r'# branch.upstream [^\s]+', rows[2]) is None:
            return False
        if len(rows) == 4 and re.fullmatch(r'# branch.ab \+(?:[0-9]+|\?) -(?:[0-9]+|\?)', rows[3]) is None:
            return False
        return True
    except (TypeError, ValueError, AttributeError):
        return False


def prepare_ledger_binding(
    project: str,
    connection_id: int,
    *,
    interactive: bool = False,
    persistent_scope: bool = False,
    native_identity: bool = False,
) -> BoundLedger:
    """Read only the installed deployment binding under both existing lifecycle locks."""
    import hashlib
    import json
    import os
    import subprocess
    import sys

    from scripts.devcontainer.portable_docker import PARENT, PROJECT, ROOT
    from scripts.devcontainer.portable_worker_custody_setup import _docker, _git, _read_private

    require(
        PROJECT.fullmatch(project) is not None
        and os.environ.get('KAORI_PORTABLE_PROJECT') == project
        and os.geteuid() == 1000
        and (all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)) if interactive else not sys.stdin.isatty()),
        'Bound portable deployment reader required',
    )
    require(type(connection_id) is int and 0 < connection_id <= 999999999, 'Exact connection required')
    require(
        type(native_identity) is bool and (not native_identity or persistent_scope),
        'Exact native identity requires persistent Debug scope',
    )
    state = PARENT / project

    def locks_current() -> None:
        for fd, lock in ((8, PARENT / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
            require(os.readlink(f'/proc/self/fd/{fd}') == str(lock), 'Existing lifecycle locks required')

    locks_current()
    require(state.resolve(strict=True) == state, 'Canonical portable state required')
    head = _git('rev-parse', 'HEAD')
    require(not _git('status', '--porcelain', '--untracked-files=all'), 'Clean exact source required')
    installed = _read_private(state / 'installed-source', 128).decode('ascii').strip()
    cluster = _read_private(state / 'cluster-id', 128).decode('ascii').strip()
    receipt = f'{installed} {cluster}\n'.encode('ascii')
    require(
        _read_private(state / 'native-local-recovery-verified', 128) == receipt,
        'Existing verified installed native receipt required',
    )
    raw = _read_private(state / RELATIVE / 'intake.json', 16384)
    handoff = _read_private(state / RELATIVE / 'output/public-pins.json', 16384)
    registered = _read_private(state / _REGISTRATION / 'registration/appointment.json', 4096)
    i, h, p = json.loads(raw), json.loads(handoff), json.loads(registered)
    require(
        i['project'] == h['project'] == p['project'] == project
        and i['cluster'] == h['cluster'] == p['cluster'] == cluster
        and h['intake_sha256'] == hashlib.sha256(raw).hexdigest()
        and p['connection_id'] == connection_id,
        'Exact appointed project, custody and connection required',
    )
    native_source, image = i['source'], i['image']
    _binding(project, cluster, head, image)
    for previous in (installed, native_source, p['source_revision']):
        require(re.fullmatch(r'[a-f0-9]{40}', previous) is not None, 'Exact deployment source required')
        subprocess.run(['git', '-C', str(ROOT), 'merge-base', '--is-ancestor', previous, head], check=True, timeout=15)

    def workspace_id():
        return _docker(
            'ps',
            '--no-trunc',
            '-q',
            '--filter',
            'label=com.docker.compose.project=' + project,
            '--filter',
            'label=com.docker.compose.service=workspace',
        )

    workspace = workspace_id()
    require(
        re.fullmatch(r'[a-f0-9]{64}', workspace) is not None
        and _docker('inspect', '--type', 'container', '--format', '{{.Image}}', workspace) == image,
        'Existing exact workspace required',
    )

    def network_current():
        return (
            _docker(
                'network', 'inspect', '--format', '{{index .Labels "com.docker.compose.project"}}', project + '_default'
            )
            == project
        )

    require(network_current(), 'Exact native network required')
    identity = None
    if native_identity:
        from scripts.devcontainer.worker_combined_technical_docker_readback import NativeWorkspaceReadback

        identity = NativeWorkspaceReadback(_docker, project, workspace, image)

    current_workspace_id = identity.workspace_id if identity is not None else workspace_id
    current_workspace_image = (
        identity.workspace_image
        if identity is not None
        else lambda: _docker('inspect', '--type', 'container', '--format', '{{.Image}}', workspace)
    )
    current_network = identity.network_current if identity is not None else network_current

    def version():
        return json.loads(_read_private(state / 'startup/postgresql-runtime.json', 32768))['version']

    db_version = version()
    require(type(db_version) is int and 0 < db_version <= 999999999, 'Protected native database version required')

    probe = None
    if persistent_scope:
        from scripts.devcontainer.debug_scope_probe import open_debug_scope_probe

        probe = open_debug_scope_probe(workspace, _DEBUG_SCOPE)

    def scope():
        if probe is not None:
            return probe.read()
        result = subprocess.run(
            ['docker', 'exec', '-u', 'vscode', workspace, 'python', '-B', '-c', _DEBUG_SCOPE],
            check=False,
            capture_output=True,
            timeout=12,
        )
        require(
            result.returncode == 0 and 0 < len(result.stdout) <= 1024,
            'Current official Debug review scope not qualified',
        )
        return json.loads(result.stdout)

    try:
        review_scope = scope()
        require(type(review_scope) is dict and set(review_scope) == _SCOPE_KEYS, 'Exact canonical Debug scope required')
        checkout = os.environ['KAORI_PORTABLE_SOURCE']
    except BaseException:
        if probe is not None:
            probe.close()
        raise

    def current():
        # These read ports have no dependency on each other's result. Every
        # call still reads the exact source, workspace, network, Debug process
        # and protected records anew; nothing is cached across a challenge.
        from concurrent.futures import ThreadPoolExecutor

        locks_current()

        def source_current():
            if native_identity:
                return _native_source_current(_git, head)
            return _git('rev-parse', 'HEAD') == head and not _git('status', '--porcelain', '--untracked-files=all')

        # The container ID was pinned at initial qualification. Read its
        # immutable image independently from the current label membership.
        # The final membership read below still detects a replacement that
        # occurs during the fresh Debug observation.
        with ThreadPoolExecutor(max_workers=5) as pool:
            source_check = pool.submit(source_current)
            workspace_check = pool.submit(current_workspace_id)
            image_check = pool.submit(current_workspace_image)
            network_check = pool.submit(current_network)
            scope_check = pool.submit(scope)
            records_current = (
                os.environ.get('KAORI_PORTABLE_SOURCE') == checkout
                and _read_private(state / 'native-local-recovery-verified', 128) == receipt
                and _read_private(state / 'installed-source', 128).decode('ascii').strip() == installed
                and _read_private(state / 'cluster-id', 128).decode('ascii').strip() == cluster
                and version() == db_version
                and _read_private(state / RELATIVE / 'intake.json', 16384) == raw
                and _read_private(state / RELATIVE / 'output/public-pins.json', 16384) == handoff
                and _read_private(state / _REGISTRATION / 'registration/appointment.json', 4096) == registered
            )
            checks = (
                source_check.result(),
                workspace_check.result() == workspace,
                image_check.result() == image,
                network_check.result(),
                scope_check.result() == review_scope,
            )
        # No result is returned until every port completes. Recheck the
        # canonical lifecycle locks and exact workspace identity after the
        # independent Debug verification, including a concurrent replacement.
        locks_current()
        require(
            records_current and all(checks) and current_workspace_id() == workspace,
            'Current source, workspace or appointment changed',
        )

    return BoundLedger(
        project,
        cluster,
        head,
        native_source,
        image,
        checkout,
        connection_id,
        db_version,
        review_scope,
        registered,
        raw,
        handoff,
        current,
        probe.close if probe is not None else lambda: True,
    )


def collect_current_ledger(
    project: str, connection_id: int, *, decision: dict | None = None, result_scope: dict | None = None
) -> dict:
    """Use the real appointed reviewer and exact private ledger process, no write."""
    import json
    import secrets
    import subprocess

    bound = prepare_ledger_binding(project, connection_id)
    current = bound.require_current
    db_version, review_scope = bound.db_version, bound.review_scope
    nonce = secrets.token_hex(32)
    common = LedgerJobScope(
        project=project,
        cluster=bound.cluster,
        source=bound.source,
        native_source=bound.native_source,
        image=bound.image,
        checkout=bound.checkout,
        connection_id=connection_id,
        nonce=nonce,
    )
    current()
    if decision is not None:
        require(
            type(decision) is dict
            and set(decision)
            == {'worker_identity', 'runtime_identity', 'request_fingerprint', 'measurement_fingerprint'}
            and isinstance(decision['worker_identity'], str)
            and re.fullmatch(r'automation@[A-Za-z0-9_.-]{1,64}', decision['worker_identity']) is not None
            and all(
                type(decision[k]) is str and re.fullmatch(r'[a-f0-9]{64}', decision[k]) is not None
                for k in ('runtime_identity', 'request_fingerprint', 'measurement_fingerprint')
            ),
            'Exact current measurement decision selector required',
        )
    require(not (decision is not None and result_scope is not None), 'One exact protected reader operation required')
    if result_scope is not None:
        from app.bootstrap.result_key_operator import valid_result_scope

        require(valid_result_scope(result_scope), 'Exact current paired result key scope required')
    selected = result_scope if result_scope is not None else decision
    prove_operation = (
        'result-prove' if result_scope is not None else 'decision-prove' if decision is not None else 'prove'
    )
    read_operation = 'result-read' if result_scope is not None else 'decision-read' if decision is not None else 'read'
    response_schema = (
        'kaori.automation.result_key_transport_result.v1'
        if result_scope is not None
        else 'kaori.automation.runtime_decision_transport_result.v1'
        if decision is not None
        else 'kaori.automation.ledger_transport_result.v1'
    )
    proof = subprocess.run(
        [
            'docker',
            *ledger_job(
                **common,
                operation=prove_operation,
                db_version=None,
                review_scope=None,
            ),
        ],
        input=json.dumps({'scope': selected}).encode('ascii') if selected is not None else None,
        capture_output=True,
        check=False,
        timeout=20,
    )
    require(proof.returncode == 0 and 0 < len(proof.stdout) <= 16384, 'Registered reviewer challenge refused')
    current()
    output = subprocess.run(
        [
            'docker',
            *ledger_job(
                **common,
                operation=read_operation,
                db_version=db_version,
                review_scope=review_scope,
            ),
        ],
        input=json.dumps({'scope': selected, 'proof': proof.stdout.hex()}).encode('ascii')
        if selected is not None
        else proof.stdout,
        capture_output=True,
        check=False,
        timeout=40,
    )
    require(output.returncode == 0 and 0 < len(output.stdout) <= 65536, 'Authenticated ledger job refused')
    result = json.loads(output.stdout)
    require(
        type(result) is dict
        and set(result) == {'schema', 'nonce', 'state', 'wire'}
        and result['schema'] == response_schema
        and result['nonce'] == nonce
        and (
            (result['state'] == 'not_qualified' and result['wire'] is None)
            or (
                result['state'] == 'current'
                and type(result['wire']) is str
                and 0 < len(result['wire']) <= 32768
                and len(result['wire']) % 2 == 0
                and re.fullmatch(r'[a-f0-9]+', result['wire']) is not None
            )
        ),
        'Challenge-correlated ledger result not qualified',
    )
    current()
    return result


def observe_current_ledger(project: str, connection_id: int) -> None:
    result = collect_current_ledger(project, connection_id)
    # No ledger payload, role proof, database material or actor IDs in logs.
    print(
        f'AUTHENTICATED_LEDGER_TRANSPORT=PASS; state={result["state"]}; no runtime or execution authority',
        flush=True,
    )


if __name__ == '__main__':
    import sys

    try:
        if len(sys.argv) != 3 or re.fullmatch(r'[1-9][0-9]{0,8}', sys.argv[2]) is None:
            raise ValueError()
        observe_current_ledger(sys.argv[1], int(sys.argv[2]))
    except Exception:
        raise SystemExit('Protected ledger observation refused; preserve target.') from None
