"""Disposable Docker execution of exact canonical rebind model, no real issuer authority."""

import json
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.devcontainer import managed_workspace_rebind as rebind  # noqa: E402
from scripts.devcontainer import managed_workspace_rebind_installer as installer  # noqa: E402


def docker(*args):
    return subprocess.check_output(['docker', *args], stderr=subprocess.DEVNULL, timeout=240)


def main():
    project = 'kaori-dev-fresh-vscode-' + uuid.uuid4().hex[:16]
    state = rebind.STATE
    authority = project + '-issuer-authority'
    network = project + '_default'
    image = (
        docker('image', 'inspect', '--format', '{{.Id}}', 'kaori-dev-fresh-vscode-647d23ca3d9118a3-workspace:latest')
        .decode()
        .strip()
    )
    provider = (
        docker(
            'image',
            'inspect',
            '--format',
            '{{.Id}}',
            'docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9',
        )
        .decode()
        .strip()
    )
    job = (
        docker(
            'image',
            'inspect',
            '--format',
            '{{.Id}}',
            'kaori-dev-portable-operator:60c771bdc47853ba1a0e950d8f4d1073908a7549',
        )
        .decode()
        .strip()
    )
    source = (
        docker('image', 'inspect', '--format', '{{index .Config.Labels "org.opencontainers.image.revision"}}', job)
        .decode()
        .strip()
    )
    assert len(source) == 40
    permit = SimpleNamespace(
        project=project,
        workspace_image=image,
        provider_image=provider,
        job_image=job,
        source_sha=source,
        authority_volume=authority,
    )
    assert (
        docker('volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}', state).decode().strip()
        == 'portable-operator-state-v1'
    )
    with tempfile.TemporaryDirectory(prefix='kaori-managed-rebind-fixture-') as td:
        host_root = Path(td)
        (host_root / '.env').write_text('', encoding='utf-8')
        cfg = host_root / 'compose.json'
        host = SimpleNamespace(context='default', permit=permit, directory=host_root)
        installer.ROOT = host_root

        def create_and_clean(action):
            script = """set -eu
p="$1"; action="$2"; d="/state/$p"
case "$p" in kaori-dev-fresh-vscode-????????????????) ;; *) exit 9;; esac
if [ "$action" = clean ]; then
  [ -f "$d/.disposable-rebind-fixture" ] || exit 9
  rm -rf -- "$d"
  exit 0
fi
[ ! -e "$d" ]; mkdir "$d"; touch "$d/.disposable-rebind-fixture"
mkdir -p "$d/combined-independent-witness/owner-review-public"
for r in owner checker possession; do
  dir="$d/proxy-identities/issuer-$r"; mkdir -p "$dir"
  case "$r" in owner) port=18201;; checker) port=18202;; possession) port=18203;; esac
  printf 'vault { address = "http://127.0.0.1:1" }\nlistener "tcp" { address = "127.0.0.1:%s" tls_disable = true }\n' "$port" > "$dir/proxy.hcl"
  chmod 755 "$dir"; chmod 444 "$dir/proxy.hcl"
done
"""
            docker(
                'run',
                '--rm',
                '--network',
                'none',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--user',
                '1000:1000',
                '--mount',
                f'type=volume,source={state},target=/state',
                '--entrypoint',
                'sh',
                image,
                '-ec',
                script,
                'fixture',
                project,
                action,
            )

        def compose(*args):
            return docker('compose', '-p', project, '-f', str(cfg), *args)

        def invoke(args):
            return docker(*args)

        docker('volume', 'create', '--label', 'org.kaori.issuer-authority.project=' + project, authority)
        docker('network', 'create', '--internal', '--label', 'com.docker.compose.project=' + project, network)
        created = False
        try:
            create_and_clean('create')
            created = True
            # Synthetic test workspace has no application, key or host access.
            ws = {
                'image': image,
                'pull_policy': 'never',
                'entrypoint': ['sleep', 'infinity'],
                'user': 'root',
                'networks': {'default': None},
                'env_file': [{'path': str(host_root / '.env'), 'required': True}],
                'volumes': [
                    {
                        'type': 'bind',
                        'source': str(host_root),
                        'target': '/workspace/kaori',
                        'bind': {'create_host_path': False},
                    },
                    {
                        'type': 'volume',
                        'source': 'authority',
                        'target': '/run/kaori/issuer-authority',
                        'read_only': True,
                        'volume': {'nocopy': True},
                    },
                    {
                        'type': 'volume',
                        'source': 'portable',
                        'target': rebind.MAILBOX,
                        'read_only': True,
                        'volume': {
                            'nocopy': True,
                            'subpath': project + '/combined-independent-witness/owner-review-public',
                        },
                    },
                ],
            }
            editor = {
                'name': project,
                'services': {'workspace': ws},
                'volumes': {
                    'authority': {'name': authority, 'external': True},
                    'portable': {'name': state, 'external': True},
                },
                'networks': {'default': {'name': network, 'external': True}},
            }
            mounts = [
                {'Type': 'bind', 'Source': str(host_root), 'Destination': '/workspace/kaori', 'RW': True},
                {'Type': 'volume', 'Name': authority, 'Destination': '/run/kaori/issuer-authority', 'RW': False},
            ]
            host_mounts = [
                {'Type': 'volume', 'Target': '/run/kaori/issuer-authority', 'VolumeOptions': {'NoCopy': True}}
            ]
            planned = rebind.rebind_model(
                editor, permit, mounts, host_mounts, host_root=str(host_root), existing_user='root'
            )
            old = json.loads(json.dumps(planned))
            old['services']['workspace']['volumes'].pop()
            possession = json.loads(json.dumps(old['services']['native-issuer-owner-proxy']))
            possession.pop('network_mode')
            possession['entrypoint'] = ['bao', 'proxy', '-config=/run/kaori/issuer-possession-proxy/proxy.hcl']
            possession['networks'] = {'default': None}
            possession['volumes'] = [
                {
                    'type': 'volume',
                    'source': 'portable',
                    'target': '/run/kaori/issuer-possession-proxy',
                    'read_only': True,
                    'volume': {'nocopy': True, 'subpath': project + '/proxy-identities/issuer-possession'},
                }
            ]
            old['services']['native-issuer-possession-proxy'] = possession
            old['services']['unrelated'] = {'image': image, 'pull_policy': 'never', 'entrypoint': ['sleep', 'infinity']}
            cfg.write_text(json.dumps(old), encoding='utf-8')
            compose('up', '-d', '--no-build', '--pull', 'never')
            before, row = rebind.runtime(invoke, permit)
            exact = rebind.rebind_model(
                editor,
                permit,
                row['Mounts'],
                row['HostConfig']['Mounts'],
                host_root=str(host_root),
                existing_user=row['Config']['User'],
            )
            assert exact == planned

            def commit():
                installer.compose_rebind(host, exact)
                return rebind.runtime(invoke, permit)[0]

            after = rebind.execute_cohort(
                before=before,
                read_runtime=lambda: rebind.runtime(invoke, permit)[0],
                read_inventory=lambda: rebind.inventory(invoke, project),
                read_volumes=lambda: docker('volume', 'ls', '--format', '{{.Name}}').decode().splitlines(),
                commit=commit,
            )
            assert rebind.runtime(invoke, permit)[0] == after
            rebind.require_mailbox(rebind.runtime(invoke, permit)[1], project)
            print(
                'MANAGED_WORKSPACE_REAL_DOCKER_REBIND=PASS; same provider/editor image, exact RO mounts, possession and unrelated unchanged',
                flush=True,
            )
        finally:
            if cfg.exists():
                compose('down', '--remove-orphans')
            if created:
                create_and_clean('clean')
            docker('network', 'rm', network)
            docker('volume', 'rm', authority)
            print('MANAGED_WORKSPACE_DISPOSABLE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
