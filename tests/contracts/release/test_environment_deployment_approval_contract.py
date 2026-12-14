"""Source contract for native deployment Environment approval wiring (#5081)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / '.github' / 'workflows'


def _job(workflow: str, name: str) -> str:
    lines = (WORKFLOWS / workflow).read_text(encoding='utf-8').splitlines()
    start = lines.index(f'  {name}:')
    following = next(
        (
            index
            for index in range(start + 1, len(lines))
            if lines[index].startswith('  ') and not lines[index].startswith('    ') and lines[index].endswith(':')
        ),
        len(lines),
    )
    return '\n'.join(lines[start:following])


def _assert_environment_before_mutation(workflow: str, job: str, env: str) -> None:
    block = _job(workflow, job)
    assert f'    environment:\n      name: {env}' in block
    assert block.index('    environment:') < block.index('    steps:')
    assert block.count('    environment:') == 1


def test_stable_publication_requires_native_production_environment() -> None:
    _assert_environment_before_mutation('release-image.yml', 'publish', 'production')
    stable = _job('release-image.yml', 'publish')
    assert 'name: Publish Stable' in stable
    assert 'needs: preflight' in stable
    assert 'contents: write' in stable


def test_rc_publication_and_uat_deploy_share_staging_environment() -> None:
    _assert_environment_before_mutation('publish-staging-image.yml', 'publish', 'staging')
    _assert_environment_before_mutation('deploy-staging-host.yml', 'deploy', 'staging')
    _assert_environment_before_mutation('reconcile-staging-publication.yml', 'reconcile', 'staging')
    assert 'environment: uat' not in (WORKFLOWS / 'deploy-staging-host.yml').read_text(encoding='utf-8')
    assert 'environment: uat' not in (WORKFLOWS / 'reconcile-staging-publication.yml').read_text(encoding='utf-8')


def test_unprivileged_admission_is_not_bound_to_production_environment() -> None:
    assert '    environment:' not in _job('release-image.yml', 'preflight')
    assert '    environment:' not in _job('publish-staging-image.yml', 'wait-for-quality')
    assert '    environment:' not in _job('deploy-staging-host.yml', 'admission')


def test_optional_runtime_inventory_is_manual_and_environment_scoped() -> None:
    workflow = (WORKFLOWS / 'environment-credential-preflight.yml').read_text(encoding='utf-8')
    script = (ROOT / 'scripts/environment-credential-preflight.sh').read_text(encoding='utf-8')

    assert 'inspect_runtime:' in workflow
    assert 'default: false' in workflow
    assert 'type: boolean' in workflow
    assert "github.event_name == 'workflow_dispatch' && inputs.inspect_runtime || false" in workflow
    assert 'environment:' in workflow
    assert 'runtime inventory requires explicit manual dispatch' in script
    assert '[[ "$GITHUB_EVENT_NAME" == workflow_dispatch ]]' in script
    assert '[[ "$GITHUB_REF" == refs/heads/main ]]' in script
    assert '[[ "$GITHUB_REF" == refs/heads/kaori/staging ]]' in script


def test_runtime_inventory_fails_closed_on_receipt_and_container_identity() -> None:
    script = (ROOT / 'scripts/environment-credential-preflight.sh').read_text(encoding='utf-8')
    inventory = script.split('if [[ "$inventory_requested" == true ]]; then', 1)[1]
    inventory = inventory.split('\nREMOTE_READ_ONLY', 1)[0]

    for key in ('KAORI_IMAGE', 'APP_VERSION', 'APP_BUILD_SHA', 'APP_BUILD_DATE'):
        assert key in inventory
    assert 'malformed or foreign immutable release receipt identity' in inventory
    assert 'receipt_image" == "$registry_image@sha256:"' in inventory
    assert 'org.opencontainers.image.revision' in inventory
    assert 'com.docker.compose.project=$project' in inventory
    assert 'com.docker.compose.service=$service' in inventory
    assert 'web instance volume differs from selected project' in inventory
    assert 'selected $service exposes a host port' in inventory
    assert 'LIMIT: observational snapshot only' in inventory


def test_runtime_inventory_is_host_read_only_without_secret_printing() -> None:
    script = (ROOT / 'scripts/environment-credential-preflight.sh').read_text(encoding='utf-8')
    remote = script.split("cat <<'REMOTE_READ_ONLY'", 1)[1].split('\nREMOTE_READ_ONLY', 1)[0]

    # Only informational Docker calls; no exec, pull, startup, migration or restore.
    for line in remote.splitlines():
        if line.lstrip().startswith('#'):
            continue
        if '$(docker ' in line or line.lstrip().startswith('docker '):
            assert any(f'docker {command}' in line for command in ('info', 'ps', 'inspect'))
    for prohibited in (
        'source "$deploy_env"',
        'cat "$deploy_env"',
        'docker exec',
        'docker pull',
        'docker restart',
        'docker compose up',
        'docker run',
        'pg_restore',
        'kubectl',
        'ssh-keyscan',
    ):
        assert prohibited not in remote


def test_runtime_inventory_remote_shell_and_negative_cases(tmp_path: Path) -> None:
    script = (ROOT / 'scripts/environment-credential-preflight.sh').read_text(encoding='utf-8')
    remote = script.split("cat <<'REMOTE_READ_ONLY'", 1)[1].split('\nREMOTE_READ_ONLY', 1)[0]
    syntax = subprocess.run(['bash', '-n'], input=remote, text=True, capture_output=True, check=False)
    assert syntax.returncode == 0, syntax.stderr

    source_sha = 'b' * 40
    root = tmp_path / 'kaori-app-audit'
    (root / 'releases' / source_sha).mkdir(parents=True)
    receipt = tmp_path / 'release.env'
    receipt.write_text(
        f'KAORI_IMAGE=docker.io/example/kaori@sha256:{"a" * 64}\n'
        'APP_VERSION=0.3.0-rc.2\n'
        f'APP_BUILD_SHA={source_sha}\n'
        'APP_BUILD_DATE=2026-11-22T00:00:00Z\n',
        encoding='utf-8',
    )
    deploy_env = tmp_path / 'deploy.env'
    deploy_env.write_text('', encoding='utf-8')
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    fake_docker = fake_bin / 'docker'
    fake_docker.write_text(
        '#!/usr/bin/env bash\ncase "$1" in\n  info|ps) exit 0 ;;\n  *) exit 87 ;;\nesac\n',
        encoding='utf-8',
    )
    fake_docker.chmod(0o700)

    env = dict(os.environ)
    env.update(
        {
            'PATH': f'{fake_bin}:{os.environ.get("PATH", "")}',
            'root': str(root),
            'receipt': str(receipt),
            'deploy_env': str(deploy_env),
            'inventory_requested': 'true',
            'release_gate_requested': 'false',
            'expected_rc_source_sha': '',
            'expected_rc_image_digest': '',
            'expected_release_version': '',
            'expected_rc_tag': '',
            'expected_runtime_version': '',
            'registry_image': 'docker.io/example/kaori',
        }
    )
    result = subprocess.run(
        ['bash', '-c', remote],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode != 0
    assert 'BLOCK: expected exactly one running web' in result.stderr
    assert 'PASS: configured runtime inventory' not in result.stdout

    # Duplicate identity is rejected before a Docker service is inspected.
    receipt.write_text(receipt.read_text(encoding='utf-8') + 'KAORI_IMAGE=duplicate\n', encoding='utf-8')
    duplicate = subprocess.run(
        ['bash', '-c', remote],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert duplicate.returncode != 0
    assert 'BLOCK: release receipt identity is missing or duplicated' in duplicate.stderr


def test_ghcr_preflight_uses_anonymous_manifest_and_preserves_publisher() -> None:
    script = (ROOT / 'scripts/environment-credential-preflight.sh').read_text(encoding='utf-8')
    workflow = (WORKFLOWS / 'environment-credential-preflight.yml').read_text(encoding='utf-8')
    stable = _job('release-image.yml', 'publish')
    for source in (workflow, stable):
        assert 'GHCR_READ_USER: ${{ secrets.KAORI_GHCR_READ_USERNAME }}' in source
        assert 'GHCR_READ_TOKEN: ${{ secrets.KAORI_GHCR_READ_TOKEN }}' in source
    assert 'REGISTRY_PROBE_DIGEST: ${{ vars.KAORI_GHCR_PROBE_DIGEST }}' in workflow
    assert 'partial GHCR consumer credential pair' in script
    assert 'public GHCR preflight requires an explicit immutable probe digest' in script
    assert 'manifest inspect "$REGISTRY_IMAGE@$probe_digest"' in script
    assert 'canonical public immutable manifest is not anonymously readable' in script
    assert 'probe_digest="$EXPECTED_RC_IMAGE_DIGEST"' in script
    assert 'unapproved Application GHCR package' in script
    assert 'missing scoped registry consumer credentials' in script
    assert 'manifest inspect "$REGISTRY_IMAGE@$EXPECTED_RC_IMAGE_DIGEST"' in script
    assert 'accepted immutable RC is not readable with configured consumer credentials' in script


def test_public_registry_probe_fails_closed_before_ssh(tmp_path: Path) -> None:
    script = (ROOT / 'scripts/environment-credential-preflight.sh').read_text(encoding='utf-8')
    # Exercise the actual pre-SSH stage; SSH and host execution are outside this fixture.
    prefix = script.split('\nset -Eeuo pipefail\numask 077\nfail()', 1)[0]
    binary = tmp_path / 'bin'
    binary.mkdir()
    trace = tmp_path / 'trace'
    docker = binary / 'docker'
    docker.write_text(
        '#!/usr/bin/env bash\nset -euo pipefail\n'
        '[[ "$1" == --config && -s "$2/config.json" ]]\n'
        'case "$3" in\n'
        'manifest) [[ "$4" == inspect && "$5" == "$EXPECTED_REF" ]]; echo manifest >> "$TRACE" ;;\n'
        'login) echo login >> "$TRACE"; cat >/dev/null ;;\n'
        '*) exit 87 ;;\nesac\n'
        '[[ "$FAIL_PROBE" != true ]]\n',
        encoding='utf-8',
    )
    docker.chmod(0o700)
    digest = 'sha256:' + 'a' * 64
    env = {
        **os.environ,
        'PATH': f'{binary}:{os.environ.get("PATH", "")}',
        'GITHUB_EVENT_NAME': 'push',
        'GITHUB_REF': 'refs/heads/kaori/staging',
        'TARGET_ENV': 'staging',
        'TARGET_INVENTORY': 'false',
        'RELEASE_GATE': 'false',
        'REGISTRY_HOST': 'ghcr.io',
        'REGISTRY_IMAGE': 'ghcr.io/oxy7o/kaori',
        'REGISTRY_PROBE_DIGEST': digest,
        'GHCR_READ_USER': '',
        'GHCR_READ_TOKEN': '',
        'REGISTRY_USER': '',
        'REGISTRY_PASSWORD': '',
        'DEPLOY_HOST': 'fixture',
        'DEPLOY_PORT': '22',
        'DEPLOY_USER': 'fixture',
        'DEPLOY_ROOT': '/opt/kaori',
        'DEPLOY_SSH_KEY': 'fixture',
        'DEPLOY_SSH_PASSPHRASE': 'fixture',
        'DEPLOY_KNOWN_HOSTS': 'fixture',
        'RECEIPT_PATH': '/var/lib/kaori/deploy-state/release.env',
        'HOST_ENV_PATH': '/etc/kaori/deploy.env',
        'GITHUB_ENV': str(tmp_path / 'github-env'),
        'EXPECTED_REF': f'ghcr.io/oxy7o/kaori@{digest}',
        'TRACE': str(trace),
        'FAIL_PROBE': 'false',
    }
    for overrides, expected, success in (
        ({}, ['manifest'], True),
        ({'GHCR_READ_USER': 'fixture', 'GHCR_READ_TOKEN': 'fixture'}, ['manifest'], True),
        ({'GHCR_READ_TOKEN': 'fixture'}, [], False),
        ({'REGISTRY_PROBE_DIGEST': ''}, [], False),
        ({'REGISTRY_IMAGE': 'ghcr.io/other/kaori'}, [], False),
        ({'FAIL_PROBE': 'true'}, ['manifest'], False),
        (
            {
                'GITHUB_EVENT_NAME': 'workflow_dispatch',
                'GITHUB_REF': 'refs/heads/main',
                'TARGET_ENV': 'production',
                'TARGET_INVENTORY': 'true',
                'RELEASE_GATE': 'true',
                'EXPECTED_RC_SOURCE_SHA': 'b' * 40,
                'EXPECTED_RC_IMAGE_DIGEST': digest,
                'EXPECTED_RELEASE_VERSION': '0.3.0',
                'EXPECTED_RC_TAG': 'v0.3.0-rc.17',
                'EXPECTED_RUNTIME_VERSION': '0.3.0',
                'REGISTRY_PROBE_DIGEST': 'sha256:' + 'c' * 64,
            },
            ['manifest'],
            True,
        ),
        ({'REGISTRY_HOST': 'docker.io', 'REGISTRY_IMAGE': 'docker.io/example/kaori'}, [], False),
        (
            {
                'REGISTRY_HOST': 'docker.io',
                'REGISTRY_IMAGE': 'docker.io/example/kaori',
                'REGISTRY_USER': 'fixture',
                'REGISTRY_PASSWORD': 'fixture',
            },
            ['login'],
            True,
        ),
    ):
        trace.write_text('', encoding='utf-8')
        result = subprocess.run(
            ['bash', '-c', prefix],
            env={**env, **overrides},
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert trace.read_text(encoding='utf-8').splitlines() == expected, result.stderr
        assert (result.returncode == 0) == success, result.stderr


def test_native_cloud_credential_preflight_never_falls_back_to_legacy(tmp_path: Path) -> None:
    script = ROOT / 'scripts/environment-credential-preflight.sh'
    binary = tmp_path / 'bin'
    binary.mkdir()
    trace = tmp_path / 'trace'
    fixtures = {
        'docker': 'echo manifest >> "$TRACE"; exit "$PROBE_STATUS"',
        'ssh-keygen': 'echo host-key >> "$TRACE"; exit "$HOST_KEY_STATUS"',
        'ssh-agent': 'exit 0',
        'setsid': 'echo key-load >> "$TRACE"; exit "$KEY_STATUS"',
        'ssh': (
            '[[ " $* " == *" -o StrictHostKeyChecking=yes "* ]] || exit 87\n'
            'echo "ssh:${!#}" >> "$TRACE"\n'
            'if [[ "${!#}" == "sudo -n -- /usr/local/sbin/kaori-cloud-delivery" ]]; then\n'
            '  cat >> "$TRACE"\n'
            'elif [[ "${!#}" == "bash -s" ]]; then\n'
            '  cat >/dev/null\n'
            'fi\n'
            'exit "$SSH_STATUS"'
        ),
    }
    for name, body in fixtures.items():
        path = binary / name
        path.write_text(f'#!/usr/bin/env bash\nset -euo pipefail\n{body}\n', encoding='utf-8')
        path.chmod(0o700)

    digest = 'sha256:' + 'a' * 64
    env = {
        **os.environ,
        'PATH': f'{binary}:{os.environ.get("PATH", "")}',
        'GITHUB_EVENT_NAME': 'push',
        'GITHUB_REF': 'refs/heads/kaori/staging',
        'GITHUB_REF_PROTECTED': 'true',
        'TARGET_ENV': 'staging',
        'TARGET_INVENTORY': 'false',
        'RELEASE_GATE': 'false',
        'REGISTRY_HOST': 'ghcr.io',
        'REGISTRY_IMAGE': 'ghcr.io/oxy7o/kaori',
        'REGISTRY_PROBE_DIGEST': digest,
        'GHCR_READ_USER': '',
        'GHCR_READ_TOKEN': '',
        'DEPLOY_HOST': 'fixture',
        'DEPLOY_PORT': '22',
        'DEPLOY_USER': 'fixture',
        'DEPLOY_ROOT': '/opt/kaori/targets/kaori-app-cloud',
        'DEPLOY_SSH_KEY': 'fixture',
        'DEPLOY_SSH_PASSPHRASE': 'fixture',
        'DEPLOY_KNOWN_HOSTS': 'fixture',
        'RECEIPT_PATH': '/var/lib/kaori/deploy-state/release.env',
        'HOST_ENV_PATH': '/etc/kaori/deploy.env',
        'GITHUB_ENV': str(tmp_path / 'github-env'),
        'GITHUB_STEP_SUMMARY': str(tmp_path / 'summary'),
        'TRACE': str(trace),
        'PROBE_STATUS': '0',
        'HOST_KEY_STATUS': '0',
        'KEY_STATUS': '0',
        'SSH_STATUS': '0',
    }
    release = {
        'GITHUB_EVENT_NAME': 'workflow_dispatch',
        'GITHUB_REF': 'refs/heads/main',
        'TARGET_ENV': 'production',
        'TARGET_INVENTORY': 'true',
        'RELEASE_GATE': 'true',
        'EXPECTED_RC_SOURCE_SHA': 'b' * 40,
        'EXPECTED_RC_IMAGE_DIGEST': digest,
        'EXPECTED_RELEASE_VERSION': '0.3.0',
        'EXPECTED_RC_TAG': 'v0.3.0-rc.29',
        'EXPECTED_RUNTIME_VERSION': '0.3.0',
    }
    transport = ['manifest', 'host-key', 'key-load', 'ssh:true']
    observe = [
        'manifest',
        'host-key',
        'key-load',
        'ssh:sudo -n -- /usr/local/sbin/kaori-cloud-delivery',
        'observe',
        'b' * 40,
        f'ghcr.io/oxy7o/kaori@{digest}',
        'v0.3.0-rc.29',
    ]
    for overrides, expected, status in (
        ({}, transport, 0),
        ({'SSH_STATUS': '255'}, transport, 1),
        ({'PROBE_STATUS': '1'}, ['manifest'], 1),
        ({'HOST_KEY_STATUS': '1'}, ['manifest', 'host-key'], 1),
        ({'KEY_STATUS': '1'}, ['manifest', 'host-key', 'key-load'], 1),
        ({'GITHUB_EVENT_NAME': 'workflow_dispatch', 'TARGET_INVENTORY': 'true'}, [], 1),
        ({'TARGET_INVENTORY': 'true'}, [], 1),
        ({**release, 'GITHUB_REF_PROTECTED': 'false'}, transport[:-1], 1),
        ({**release, 'SSH_STATUS': '3'}, observe, 3),
        (release, observe, 1),
        ({'DEPLOY_ROOT': '/opt/kaori'}, [*transport[:-1], 'ssh:bash -s'], 0),
    ):
        trace.write_text('', encoding='utf-8')
        summary = tmp_path / 'summary'
        summary.write_text('', encoding='utf-8')
        result = subprocess.run(
            ['bash', str(script)],
            env={**env, **overrides},
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert trace.read_text(encoding='utf-8').splitlines() == expected, result.stderr
        assert result.returncode == status, result.stderr
        if expected == transport and status == 0:
            assert 'PASS (transport only)' in summary.read_text(encoding='utf-8')
            assert 'qualification not inspected' in result.stdout
        elif status != 0:
            assert not summary.read_text(encoding='utf-8')
