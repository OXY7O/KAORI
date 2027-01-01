"""Installer-owned rebind of the existing editor and its two namespace proxies.

No native recovery, new role/key/grant, provider restart, data deletion,
source transition or Kubernetes execution. Canonical editor model is the
workspace authority; the existing qualified permit is the proxy authority.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

from scripts.devcontainer.managed_issuer_host_controller import RuntimeBinding

STATE = 'kaori-dev-native-portable-state-v1'
MAILBOX = '/run/kaori/combined-native-owner-review'
ROLES = ('native-issuer-owner-proxy', 'native-issuer-checker-proxy')
SERVICES = ('workspace', *ROLES)


def _deny():
    return ValueError('Existing managed workspace rebind refused; preserve target and custody')


def _need(value):
    if not value:
        raise _deny()


def _unique(rows, key):
    _need(type(rows) is list and all(type(r) is dict and type(r.get(key)) is str for r in rows))
    result = {r[key]: r for r in rows}
    _need(len(result) == len(rows))
    return result


def rebind_model(model, permit, mounts, host_mounts, *, host_root, existing_user):
    """Keep the exact existing workspace model plus its qualified RO mailbox.

    Only the two stock namespace-dependent role models are added.
    Actual old bind identity was qualified by the canonical editor projection,
    not by matching a stale Docker Desktop alias string.
    """
    try:
        project = permit.project
        _need(re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project))
        _need(re.fullmatch(r'sha256:[a-f0-9]{64}', permit.workspace_image))
        _need(re.fullmatch(r'sha256:[a-f0-9]{64}', permit.provider_image))
        _need(type(model) is dict and set(model) == {'name', 'services', 'volumes', 'networks'})
        _need(model['name'] == project and set(model['services']) == {'workspace'})
        _need(model['networks'] == {'default': {'name': project + '_default', 'external': True}})
        workspace = model['services']['workspace']
        _need(
            workspace.get('image') == permit.workspace_image
            and workspace.get('pull_policy') == 'never'
            and set(workspace)
            <= {
                'image',
                'pull_policy',
                'command',
                'entrypoint',
                'env_file',
                'environment',
                'init',
                'networks',
                'ports',
                'restart',
                'stop_grace_period',
                'user',
                'volumes',
            }
            and workspace.get('user') == existing_user
            and existing_user in ('root', 'vscode')
            and set(workspace.get('networks', {})) == {'default'}
            and workspace.get('env_file') == [{'path': host_root + '/.env', 'required': True}]
        )
        volumes = model['volumes']
        _need(
            type(volumes) is dict
            and all(
                type(value) is dict
                and set(value) == {'name', 'external'}
                and value['external'] is True
                and type(value['name']) is str
                for value in volumes.values()
            )
        )
        candidate = _unique(workspace['volumes'], 'target')
        old = _unique(mounts, 'Destination')
        options = _unique(host_mounts or [], 'Target')
        _need(MAILBOX not in old and set(candidate) == set(old) | {MAILBOX})
        mailbox = candidate[MAILBOX]
        _need(
            mailbox
            == {
                'type': 'volume',
                'source': mailbox.get('source'),
                'target': MAILBOX,
                'read_only': True,
                'volume': {'nocopy': True, 'subpath': project + '/combined-independent-witness/owner-review-public'},
            }
            and volumes[mailbox['source']]['name'] == STATE
        )
        for target, actual in old.items():
            chosen = candidate[target]
            _need(chosen['type'] == actual['Type'] and bool(chosen.get('read_only')) == (actual['RW'] is False))
            if chosen['type'] == 'bind':
                _need(target == '/workspace/kaori' and chosen['source'] == host_root and actual['RW'] is True)
            elif chosen['type'] == 'volume':
                _need(volumes[chosen['source']]['name'] == actual['Name'])
                observed = options.get(target, {}).get('VolumeOptions') or {}
                expected = chosen.get('volume') or {}
                _need(
                    set(expected) <= {'subpath', 'nocopy'}
                    and expected.get('subpath') == observed.get('Subpath')
                    and bool(expected.get('nocopy')) == bool(observed.get('NoCopy'))
                )
            else:
                raise _deny()
        _need({m['source'] for m in candidate.values() if m['type'] == 'volume'} == set(volumes))
        result = copy.deepcopy(model)
        for role, service in zip(('owner', 'checker'), ROLES, strict=True):
            target = '/run/kaori/issuer-' + role + '-proxy'
            result['services'][service] = {
                'image': permit.provider_image,
                'pull_policy': 'never',
                'user': 'openbao',
                'entrypoint': ['bao', 'proxy', '-config=' + target + '/proxy.hcl'],
                'network_mode': 'service:workspace',
                'volumes': [
                    {
                        'type': 'volume',
                        'source': mailbox['source'],
                        'target': target,
                        'read_only': True,
                        'volume': {'nocopy': True, 'subpath': project + '/proxy-identities/issuer-' + role},
                    }
                ],
                'read_only': True,
                'tmpfs': ['/tmp:rw,noexec,nosuid,size=32m'],
                'cap_drop': ['ALL'],
                'security_opt': ['no-new-privileges:true'],
                'restart': 'unless-stopped',
            }
        return result
    except (KeyError, TypeError, AttributeError, ValueError):
        raise _deny() from None


def qualified_editor_model(stored, independently_generated, permit, mounts, host_mounts, *, host_root, existing_user):
    """Never trust mutable generated configuration as the transformation authority."""
    _need(stored == independently_generated)
    return rebind_model(
        independently_generated, permit, mounts, host_mounts, host_root=host_root, existing_user=existing_user
    )


def rebind_compose_args(model_path, project):
    _need(re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project))
    _need(Path(model_path).is_absolute())
    return [
        'compose',
        '-p',
        project,
        '-f',
        str(model_path),
        'up',
        '-d',
        '--no-deps',
        '--no-build',
        '--pull',
        'never',
        '--force-recreate',
        *SERVICES,
    ]


def require_changed_cohort(before, after):
    """All three selected containers change, existing possession remains exact."""
    _need(type(before) is RuntimeBinding and type(after) is RuntimeBinding)
    _need(
        all(
            re.fullmatch(r'[a-f0-9]{64}', v)
            for v in (
                before.workspace,
                before.owner_proxy,
                before.checker_proxy,
                before.possession_proxy,
                after.workspace,
                after.owner_proxy,
                after.checker_proxy,
                after.possession_proxy,
            )
        )
    )
    _need(
        before.possession_proxy == after.possession_proxy
        and len(
            {
                before.workspace,
                before.owner_proxy,
                before.checker_proxy,
                after.workspace,
                after.owner_proxy,
                after.checker_proxy,
                before.possession_proxy,
            }
        )
        == 7
    )


def execute_cohort(*, before, read_runtime, read_inventory, read_volumes, commit):
    """One operation; externally re-read all container and volume identities."""

    def selected(inventory, binding):
        return all(
            inventory.get(service) == (identifier,)
            for service, identifier in zip(
                (*SERVICES, 'native-issuer-possession-proxy'),
                (binding.workspace, binding.owner_proxy, binding.checker_proxy, binding.possession_proxy),
                strict=True,
            )
        )

    _need(read_runtime() == before)
    inventory, volumes = copy.deepcopy(read_inventory()), set(read_volumes())
    _need(selected(inventory, before) and read_runtime() == before)
    reported = commit()
    after = read_runtime()
    require_changed_cohort(before, after)
    observed = read_inventory()
    _need(
        reported == after
        and selected(observed, after)
        and {k: v for k, v in observed.items() if k not in SERVICES}
        == {k: v for k, v in inventory.items() if k not in SERVICES}
        and set(read_volumes()) == volumes
        and read_runtime() == after
    )
    return after


def inventory(invoke, project):
    rows = (
        invoke(
            [
                'ps',
                '-a',
                '--no-trunc',
                '--filter',
                'label=com.docker.compose.project=' + project,
                '--format',
                '{{.Label "com.docker.compose.service"}}|{{.ID}}',
            ]
        )
        .decode('ascii')
        .splitlines()
    )
    result = {}
    for row in rows:
        service, identifier = row.split('|')
        _need(service and re.fullmatch(r'[a-f0-9]{64}', identifier))
        result.setdefault(service, []).append(identifier)
    return {k: tuple(sorted(v)) for k, v in result.items()}


def runtime(invoke, permit):
    """Independently inspect actual Docker identities using the existing permit verifier."""
    import json

    from scripts.devcontainer.managed_issuer_host_controller import verify_runtime_binding
    from scripts.devcontainer.managed_issuer_host_service import _CONTAINER_FORMAT, _IMAGE_FORMAT, _VOLUME_FORMAT

    ids = []
    for service in (*SERVICES, 'native-issuer-possession-proxy'):
        ident = (
            invoke(
                [
                    'ps',
                    '--no-trunc',
                    '-q',
                    '--filter',
                    'label=com.docker.compose.project=' + permit.project,
                    '--filter',
                    'label=com.docker.compose.service=' + service,
                ]
            )
            .decode('ascii')
            .strip()
        )
        _need(re.fullmatch(r'[a-f0-9]{64}', ident))
        ids.append(ident)
    rows = [
        json.loads(line)
        for line in invoke(['inspect', '--type', 'container', '--format', _CONTAINER_FORMAT, *ids]).splitlines()
    ]
    _need(len(rows) == 4)
    workspace, *proxies = rows
    binding = verify_runtime_binding(
        permit,
        workspace,
        dict(zip(('owner', 'checker', 'possession'), proxies, strict=True)),
        json.loads(invoke(['image', 'inspect', '--format', _IMAGE_FORMAT, permit.job_image])),
        json.loads(invoke(['volume', 'inspect', '--format', _VOLUME_FORMAT, permit.authority_volume])),
        json.loads(invoke(['volume', 'inspect', '--format', _VOLUME_FORMAT, STATE])),
    )
    return binding, workspace


def require_mailbox(row, project):
    actual = _unique(row['Mounts'], 'Destination')[MAILBOX]
    options = _unique(row['HostConfig']['Mounts'], 'Target')[MAILBOX]
    _need(
        actual['Type'] == 'volume'
        and actual['Name'] == STATE
        and actual['RW'] is False
        and options['Type'] == 'volume'
        and options['Source'] == STATE
        and options['ReadOnly'] is True
        and options['VolumeOptions']['Subpath'] == project + '/combined-independent-witness/owner-review-public'
        and options['VolumeOptions']['NoCopy'] is True
    )


def editor_config(path, project):
    """Read the canonical installer-generated file, not an App supplied model."""
    import hashlib
    import json
    import os
    import stat

    _need(path.resolve(strict=True) == path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        _need(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600
            and 0 < info.st_size <= 65536
        )
        with os.fdopen(os.dup(fd), 'rb') as stream:
            raw = stream.read(65537)
        end = path.lstat()
        _need(
            len(raw) == info.st_size
            and (end.st_dev, end.st_ino, end.st_mtime_ns, end.st_size)
            == (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)
        )
        model = json.loads(raw)
        _need(model.get('name') == project)
        return model, hashlib.sha256(raw).hexdigest()
    finally:
        os.close(fd)


def model_ref(model):
    from hashlib import sha256

    from scripts.devcontainer.managed_issuer_protocol import canonical_statement

    return sha256(canonical_statement(model)).hexdigest()


def public_pin(invoke, workspace):
    raw = invoke(['exec', '--user', '1000:1000', workspace, 'cat', '/run/kaori/issuer-authority/root.pub'])
    value = raw.decode('ascii').strip()
    _need(len(raw) <= 66 and re.fullmatch(r'[a-f0-9]{64}', value))
    return bytes.fromhex(value)


def qualify_packet(packet, *, now):
    from datetime import datetime, timedelta

    _need(
        type(packet) is dict
        and set(packet)
        == {
            'schema',
            'project',
            'permit',
            'before',
            'editor_sha256',
            'model_ref',
            'issued_at',
            'expires_at',
        }
    )
    _need(packet['schema'] == 'kaori.automation.managed_workspace_rebind.v1')
    _need(re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', packet['project']))
    _need(all(re.fullmatch(r'[a-f0-9]{64}', packet[k]) for k in ('editor_sha256', 'model_ref')))
    signed = bytes.fromhex(packet['permit'])
    _need(0 < len(signed) <= 16384 and signed.hex() == packet['permit'])
    issued, expires = (datetime.fromisoformat(packet[key]) for key in ('issued_at', 'expires_at'))
    _need(
        issued.utcoffset() == expires.utcoffset() == timedelta(0)
        and issued <= now < expires <= issued + timedelta(minutes=15)
    )
    before = RuntimeBinding(**packet['before'])
    values = (before.workspace, before.owner_proxy, before.checker_proxy, before.possession_proxy)
    _need(all(re.fullmatch(r'[a-f0-9]{64}', v) for v in values) and len(set(values)) == 4)
    return signed, before


def run_stock_rebind(packet, *, checkout, read_owner, clock):
    """Stock operator holds both native lifecycle locks for the whole rebind.

    Verify the live public pin and signed installed permit independently.
    The authenticated installer alone can commit the fixed three-service
    operation. The operator re-reads actual runtime and rejects uncertainty.
    """
    import os
    import subprocess
    from dataclasses import asdict

    from scripts.devcontainer import combined_native_setup_host_job as host_job
    from scripts.devcontainer.managed_issuer_host_controller import verify_install_permit
    from scripts.devcontainer.portable_docker import ROOT, qualified_native_owner_review_editor_projection

    def invoke(args):
        return subprocess.check_output(['docker', *args], timeout=30, stderr=subprocess.DEVNULL)

    signed, before = qualify_packet(packet, now=clock())
    project = packet['project']
    _need(project == os.environ.get('KAORI_PORTABLE_PROJECT'))
    old = (
        invoke(
            [
                'ps',
                '--no-trunc',
                '-q',
                '--filter',
                'label=com.docker.compose.project=' + project,
                '--filter',
                'label=com.docker.compose.service=workspace',
            ]
        )
        .decode('ascii')
        .strip()
    )
    _need(old == before.workspace)
    pin = public_pin(invoke, old)
    source = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True, timeout=10).strip()
    permit = verify_install_permit(signed, pin, project=project, source=source, now=clock())
    scope = dict(project=project, source=source, cluster=permit.cluster_id, image=permit.workspace_image)
    state = host_job._require_host_context(scope, checkout)
    config = ROOT / 'secrets/devcontainer/compose.vscode-workspace.json'

    def current_runtime():
        qualify_packet(packet, now=clock())
        _need(verify_install_permit(signed, pin, project=project, source=source, now=clock()) == permit)
        _need(host_job._require_host_context(scope, checkout) == state)
        binding, row = runtime(invoke, permit)
        _need(public_pin(invoke, binding.workspace) == pin)
        return binding, row

    binding, row = current_runtime()
    _need(binding == before)
    projection = qualified_native_owner_review_editor_projection(project, checkout)
    _need(projection is not None and projection['image'] == permit.workspace_image)
    model, digest = editor_config(config, project)
    _need(digest == packet['editor_sha256'])
    import json

    independently_generated = json.loads(
        subprocess.check_output(
            ['bash', str(ROOT / 'scripts/devcontainer/fresh-compose.sh'), project, 'editor-config-readback'],
            pass_fds=(8, 9),
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
    )
    _need(host_job._require_host_context(scope, checkout) == state)
    plan = qualified_editor_model(
        model,
        independently_generated,
        permit,
        row['Mounts'],
        row['HostConfig']['Mounts'],
        host_root=os.environ['KAORI_PORTABLE_HOST_ROOT'],
        existing_user=row['Config']['User'],
    )
    _need(model_ref(plan) == packet['model_ref'])

    def commit():
        _need(editor_config(config, project)[1] == digest and current_runtime()[0] == before)
        result = read_owner('workspace-rebind-commit', packet['model_ref'])
        _need(type(result) is dict and set(result) == {'binding'})
        return RuntimeBinding(**result['binding'])

    after = execute_cohort(
        before=before,
        read_runtime=lambda: current_runtime()[0],
        read_inventory=lambda: inventory(invoke, project),
        read_volumes=lambda: invoke(['volume', 'ls', '--format', '{{.Name}}']).decode('ascii').splitlines(),
        commit=commit,
    )
    actual, after_row = current_runtime()
    _need(actual == after)
    require_mailbox(after_row, project)
    return {
        'state': 'workspace_rebound',
        'binding': asdict(after),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
