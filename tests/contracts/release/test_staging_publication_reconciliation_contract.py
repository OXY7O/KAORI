import hashlib
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / '.github' / 'workflows' / 'reconcile-staging-publication.yml'
SERVER_COMPOSE = ROOT / 'deploy' / 'server' / 'compose.server.yml'
UAT_WORKFLOW = ROOT / '.github' / 'workflows' / 'deploy-staging-host.yml'
EDGE_PUBLISH = ROOT / 'example' / 'shared-edge' / 'publish-container.sh'
EDGE_APPLY = ROOT / 'example' / 'shared-edge' / 'apply.sh'


def _read(path: Path) -> str:
    return path.read_text(encoding='utf-8')


def _publication_source() -> str:
    return _read(ROOT / 'deploy/server/native-cloud-delivery.sh').split('native_publish() {', 1)[1]


def test_staging_publication_is_a_separate_post_deploy_operation() -> None:
    assert WORKFLOW.is_file()
    source = _read(WORKFLOW)
    deployment = _read(UAT_WORKFLOW)

    assert 'workflow_call:' in source
    assert 'workflow_dispatch:' in source
    assert 'push:' not in source
    assert 'Wait for Exact Staging Deployment' not in source
    assert 'environment:\n      name: staging' in source
    assert 'workflow_run:' not in source

    assert 'publication-reconciliation:' in deployment
    assert 'needs: [admission, deploy]' in deployment
    assert 'uses: ./.github/workflows/reconcile-staging-publication.yml' in deployment
    assert 'secrets: inherit' not in deployment
    for secret_name in (
        'KAORI_HOST_SSH_PRIVATE_KEY',
        'KAORI_HOST_SSH_PASSPHRASE',
        'KAORI_HOST_KNOWN_HOSTS',
    ):
        assert f'{secret_name}: ${{{{ secrets.{secret_name} }}}}' in deployment
        assert f'{secret_name}:' in source

    # Publication remains a separate governed stage and shared-edge ownership
    # does not leak into the application deployment or Compose authority.
    assert 'example/shared-edge' not in deployment
    assert 'edge-public' not in _read(SERVER_COMPOSE)


def test_post_deploy_reconciliation_has_no_runner_polling_cycle() -> None:
    source = _read(WORKFLOW)
    deployment = _read(UAT_WORKFLOW)

    assert 'runs-on: [self-hosted, linux, x64, kaori-ci]' in source
    assert 'sleep 15' not in source
    assert 'actions/workflows/deploy-staging-host.yml/runs' not in source

    call_job = deployment.split('  publication-reconciliation:', 1)[1]
    assert 'needs: [admission, deploy]' in call_job
    assert 'uses: ./.github/workflows/reconcile-staging-publication.yml' in call_job


def test_reconciliation_reuses_existing_shared_edge_authorities() -> None:
    source = _publication_source()

    assert '/opt/shared-edge/runtime/publish-container.sh' in source
    assert '/opt/shared-edge/runtime/apply.sh' in source
    assert 'com.docker.compose.project=kaori-app-cloud' in source
    assert 'com.docker.compose.service=web' in source
    assert '--alias kaori-web' in source
    assert '--port 5000' in source
    assert '--health-path /health/ready' in source

    # The workflow must not introduce a second edge implementation.
    assert 'docker network create edge-public' not in source
    assert 'nginx' not in source.lower()
    assert 'certbot' not in source.lower()


def test_reconciliation_uses_portable_application_hostname_authority() -> None:
    source = _publication_source()

    assert '/etc/kaori/targets/kaori-app-cloud/app.env' in source
    assert 'KAORI_PUBLIC_BASE_URL' in source
    assert 'TRUSTED_HOSTS' in source
    assert "parsed.scheme != 'https'" in source
    assert "'localhost' not in trusted" in source
    assert '--domain "$app_hostname"' in source
    assert '--domain kaori.cloud' not in source

    # Neither application release state nor the standalone edge infrastructure
    # becomes owned by this publication-only stage.
    assert '/opt/shared-edge/runtime/publish-container.sh' in source
    assert '/opt/shared-edge/runtime/apply.sh' in source


def test_reconciliation_requires_current_healthy_frontend_only() -> None:
    source = _publication_source()

    assert '{{.State.Status}}' in source
    assert '{{if .State.Health}}{{.State.Health.Status}}{{end}}' in source
    assert '"$status" != \'running\'' in source
    assert '"$health" != \'healthy\'' in source
    assert 'worker' not in source
    assert 'beat' not in source.lower()
    assert 'postgres' not in source.lower()
    assert 'redis' not in source.lower()


def test_publication_failure_cannot_rewrite_application_release_state() -> None:
    source = _publication_source()

    for forbidden in (
        'release-state.sh',
        'rollback.sh',
        'deploy.sh',
        'docker compose up',
        'REQUESTED_IMAGE',
        'REQUESTED_VERSION',
    ):
        assert forbidden not in source


def test_site_registration_mode_is_readable_by_shared_edge_containers() -> None:
    publish = _read(EDGE_PUBLISH)

    assert 'chmod 0644 "$temporary"' in publish
    assert 'chmod 0640 "$temporary"' not in publish


def test_publish_authority_is_safe_to_repeat_for_current_binding() -> None:
    publish = _read(EDGE_PUBLISH)
    apply = _read(EDGE_APPLY)

    assert 'if [[ "$networks" == *\'"edge-public"\'* ]]' in publish
    assert 'required alias' in publish
    assert 'docker network connect --alias "$alias_name" edge-public "$container"' in publish
    assert 'bash "$SCRIPT_DIR/verify.sh" --wait-seconds 360 --renewal-dry-run' in apply


def test_reconciliation_runs_only_after_successful_deploy_job() -> None:
    deployment = _read(UAT_WORKFLOW)

    deploy_index = deployment.index('  deploy:')
    publication_index = deployment.index('  publication-reconciliation:')
    assert deploy_index < publication_index

    call_job = deployment[publication_index:]
    assert 'needs: [admission, deploy]' in call_job
    assert 'uses: ./.github/workflows/reconcile-staging-publication.yml' in call_job
    assert 'secrets: inherit' not in call_job
    for secret_name in (
        'KAORI_HOST_SSH_PRIVATE_KEY',
        'KAORI_HOST_SSH_PASSPHRASE',
        'KAORI_HOST_KNOWN_HOSTS',
    ):
        assert f'{secret_name}: ${{{{ secrets.{secret_name} }}}}' in call_job


def test_expanded_publication_step_reports_only_independently_executed_phases() -> None:
    workflow = _read(WORKFLOW) + _publication_source()
    for marker in (
        'Public-edge admission · validating SSH target and credential presence',
        'Public-edge · preparing ephemeral SSH identity',
        'Public-edge · checking external shared-edge authority',
        'Public-edge · checking deployed KAORI web container readiness',
        'Public-edge · requesting idempotent container publication',
        'Public-edge · applying shared-edge authority',
        'Public-edge · shared-edge apply PASS',
        'Public-edge publication PASS is not independent human UAT acceptance',
    ):
        assert marker in workflow
    assert workflow.index('Public-edge · checking deployed KAORI web container readiness') < workflow.index(
        'Public-edge · requesting idempotent container publication'
    )
    # A private key must be written into the restricted temporary file,
    # not emitted to Actions stdout or discarded by the deployment adapter.
    assert 'printf \'%s\\n\' "$KAORI_HOST_SSH_PRIVATE_KEY" > "$key_file"' in workflow
    assert 'umask 077' in workflow
    assert 'chmod 600 "$key_file" "$known_hosts_file"' in workflow
    assert 'cat "$key_file"' not in workflow
    assert 'bash "$edge_publish"' in workflow
    assert 'bash "$edge_apply"' in workflow
    assert 'sudo -n -- /usr/local/sbin/kaori-cloud-delivery' in _read(WORKFLOW)


def test_native_publication_requires_exact_protected_target_and_complete_identity() -> None:
    source = _read(WORKFLOW)
    guard = source.split('          # First-party publication target', 1)[1].split(
        "          printf '✅ Public-edge admission", 1
    )[0]
    guard = '\n'.join(guard.splitlines()[2:])
    for root, sha, image, expected in (
        ('/opt/kaori/targets/kaori-app-cloud', '', '', 0),
        ('/opt/kaori/targets/kaori-app-cloud', 'a' * 40, 'ghcr.io/oxy7o/kaori@sha256:' + 'b' * 64, 0),
        ('/opt/kaori/targets/kaori-app-cloud', 'a' * 40, '', 1),
        ('/opt/kaori/targets/kaori-app-cloud', 'a' * 40, 'ghcr.io/other/kaori@sha256:' + 'b' * 64, 1),
        ('/opt/kaori', '', '', 1),
        ('/opt/kaori/targets/kaori-app-cloud-test', '', '', 1),
        ('', '', '', 1),
    ):
        result = subprocess.run(
            ['bash', '-c', 'set -Eeuo pipefail\n' + guard],
            env={
                **os.environ,
                'KAORI_HOST_DEPLOY_ROOT': root,
                'EXPECTED_SOURCE': sha,
                'EXPECTED_IMAGE': image,
                'GITHUB_REF': 'refs/heads/kaori/staging',
                'GITHUB_REF_PROTECTED': 'true',
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        assert result.returncode == expected, (root, sha, image, result.stderr)


def test_native_publication_reuses_locked_qualified_identity_before_mutation() -> None:
    source = _publication_source()
    caller = _read(UAT_WORKFLOW)
    assert 'accepted_sha: ${{ needs.admission.outputs.accepted_sha }}' in caller
    assert 'image_ref: ${{ needs.admission.outputs.image_ref }}' in caller
    assert 'head -n1' not in source
    assert 'kaori-production' not in source
    assert 'source /etc/kaori/deploy.env' not in source
    assert 'docker network connect' not in source
    assert 'native-qualified' in source
    assert 'native-lifecycle.lock' in source
    assert 'native-upgrade-pending' in source
    assert 'native-recovery-fence' in source
    assert 'qualified_profile" = "$profile' in source
    assert 'qualified_sha" = "$expected_source' in source
    assert 'qualified_image" = "$expected_image' in source
    assert source.index('flock -n 8') < source.index('native qualified release identity verified')
    assert source.index('Native web image identity mismatch') < source.index('bash "$edge_publish"')
    assert source.index('Existing Cloud edge registration differs') < source.index('bash "$edge_publish"')


def test_native_publication_network_inventory_normalizes_only_empty_records() -> None:
    source = _publication_source()
    guard = source.split('networks="$(docker inspect', 1)[1].split('\nregistration=', 1)[0]
    guard = 'networks="$(docker inspect' + guard
    for output, expected in (
        ('kaori-app-cloud\n\n', 0),
        ('kaori-app-cloud\nedge-public\n\n', 0),
        ('kaori-app-cloud\nforeign\n\n', 1),
        ('edge-public\n\n', 1),
        ('\n', 1),
    ):
        result = subprocess.run(
            ['bash', '-c', 'set -Eeuo pipefail\nKAORI_WEB=test\ndocker() { printf "%s" "$NETWORK_OUTPUT"; }\n' + guard],
            env={**os.environ, 'NETWORK_OUTPUT': output},
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        assert result.returncode == expected, (output, result.stderr)


def test_native_stable_observation_is_fixed_read_only_and_never_publication_ready() -> None:
    dispatcher = _read(ROOT / 'deploy/server/native-cloud-delivery.sh')
    helper = dispatcher.split('native_observe_qualified() {', 1)[1].split('\nnative_deploy() {', 1)[0]
    publication = _publication_source()
    preflight = _read(ROOT / 'scripts/environment-credential-preflight.sh')

    assert 'deploy|observe)' in dispatcher
    assert 'publish|observe) native_publish ;;' in dispatcher
    assert 'native_observe_qualified' in publication
    assert publication.index('flock -n 8') < publication.index('native_observe_qualified')
    assert publication.index('native_observe_qualified') < publication.index('bash "$edge_publish"')
    assert 'APP_VERSION=' in helper
    assert 'APP_BUILD_SHA=' in helper
    assert 'native-cloud-upgrade-history-' in helper
    assert 'native-physical-restore-proof-verified' in helper
    assert 'return 3' in helper
    assert 'READY_NOOP' not in helper
    for forbidden in ('docker run ', 'docker exec ', 'docker compose ', 'docker pull ', 'mv ', 'rm ', 'record '):
        assert forbidden not in helper
    assert 'printf \'%s\\n\' observe "$EXPECTED_RC_SOURCE_SHA"' in preflight
    assert 'native stable convergence is not admitted' in preflight
    assert preflight.index('native stable convergence is not admitted') < preflight.index('REMOTE_READ_ONLY')


def test_native_stable_observation_rejects_wrong_runtime_version(tmp_path: Path) -> None:
    dispatcher = _read(ROOT / 'deploy/server/native-cloud-delivery.sh')
    helper = (
        'native_observe_qualified() {'
        + dispatcher.split('native_observe_qualified() {', 1)[1].split('\nnative_deploy() {', 1)[0]
    )
    (tmp_path / 'candidate-release.env').write_text('APP_VERSION=0.3.0-rc.26\n', encoding='utf-8')
    command = (
        'set -Eeuo pipefail\n' + helper + '\nstate_root="$1"\nrequest_version=v0.3.0-rc.27\nnative_observe_qualified'
    )
    result = subprocess.run(
        ['bash', '-c', command, 'observe', str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 1
    assert 'native RC runtime version differs' in result.stderr


def test_native_stable_observation_snapshot_pass_still_blocks_publication(tmp_path: Path) -> None:
    dispatcher = _read(ROOT / 'deploy/server/native-cloud-delivery.sh')
    helper = (
        'native_observe_qualified() {'
        + dispatcher.split('native_observe_qualified() {', 1)[1].split('\nnative_deploy() {', 1)[0]
    )
    # Exercise the exact helper against private disposable fixtures, not a live host.
    helper = helper.replace('/var/lib/kaori/targets/kaori-app-cloud/backups', str(tmp_path / 'backups'))
    helper = helper.replace('= 0:700', f'= {os.getuid()}:700')
    source = 'a' * 40
    digest = 'sha256:' + 'b' * 64
    image = 'ghcr.io/oxy7o/kaori@' + digest
    cluster = '00000000-0000-0000-0000-000000000001'
    qualification = f'kaori-app-cloud {source} {image} {"c" * 64} {cluster}'
    previous_source = 'd' * 40
    previous_image = 'ghcr.io/oxy7o/kaori@sha256:' + 'e' * 64
    previous_qualification = f'kaori-app-cloud {previous_source} {previous_image} {"f" * 64} {cluster}'

    def receipt(path: Path, value: str) -> None:
        path.write_text(value + '\n', encoding='utf-8')
        path.chmod(0o600)

    (tmp_path / 'backups').mkdir()
    manifests = []
    for name in ('physical-candidate.fixture', 'physical-recovery.fixture'):
        directory = tmp_path / 'backups' / name
        directory.mkdir(mode=0o700)
        payload = directory / 'fixture'
        receipt(payload, name)
        manifest = directory / 'SHA256SUMS'
        receipt(manifest, f'{hashlib.sha256(payload.read_bytes()).hexdigest()}  fixture')
        manifests.append((directory, hashlib.sha256(manifest.read_bytes()).hexdigest()))
    (physical, parent_hash), (derived, proof_hash) = manifests
    history = tmp_path / f'native-cloud-upgrade-history-{proof_hash}'
    history.mkdir(mode=0o700)
    receipt(tmp_path / 'candidate-release.env', 'APP_VERSION=0.3.0-rc.27')
    receipt(tmp_path / 'native-qualified', qualification)
    for name, value in {
        'completed': qualification,
        'new-qualification': qualification,
        'previous-qualification': previous_qualification,
        'previous-release.env': f'KAORI_IMAGE={previous_image}\nAPP_BUILD_SHA={previous_source}',
        'transition': f'{previous_source} {previous_image} {source} {image} {cluster}',
        'native-upgrade-pending': f'{source} {image} {cluster}',
        'native-physical-checkpoint-pending': f'{previous_qualification} 123',
        'native-physical-checkpoint-captured': f'{physical} {parent_hash}',
        'native-physical-restore-proof-attempted': f'{parent_hash} 123',
        'native-physical-restore-proof-verified': f'{parent_hash} 123',
        'native-physical-recovery-pointer': str(derived),
        'native-physical-recovery-lineage': f'{parent_hash} {proof_hash}',
    }.items():
        receipt(history / name, value)
    command = (
        helper
        + r"""
set -Eeuo pipefail
state_root="$1"
qualified_sha="$2"
qualified_image="$3"
qualified_cluster="$4"
request_version=v0.3.0-rc.27
private_file() { [[ -f "$1" && ! -L "$1" && -s "$1" ]]; }
docker() {
  case "$1 $2" in
    'image inspect')
      case "$4" in
        *image.revision*) echo "$qualified_sha" ;;
        *image.version*) echo "$request_version" ;;
        '{{.Id}}') echo "$FAKE_IMAGE_ID" ;;
        *) return 99 ;;
      esac ;;
    'ps -q') echo aaaaaaaaaaaa ;;
    'inspect --format')
      case "$3" in
        '{{.State.Status}}') echo running ;;
        '{{.Config.Image}}') echo "$qualified_image" ;;
        '{{.Image}}') echo "$FAKE_IMAGE_ID" ;;
        *Config.Env*) printf 'APP_VERSION=%s\nAPP_BUILD_SHA=%s\n' "$FAKE_RUNTIME_VERSION" "$qualified_sha" ;;
        *State.Health*) echo healthy ;;
        *NetworkSettings.Networks*) printf 'kaori-app-cloud\n\n' ;;
        *NetworkSettings.Ports*) echo '{}' ;;
        *) return 99 ;;
      esac ;;
    *) return 99 ;;
  esac
}
native_observe_qualified
"""
    )
    for fault, expected in (('none', 3), ('runtime', 1), ('archive', 1), ('pending', 1)):
        if fault == 'archive':
            receipt(physical / 'fixture', 'tampered')
        elif fault == 'pending':
            receipt(physical / 'fixture', physical.name)
            receipt(tmp_path / 'native-physical-recovery-pointer', 'pending')
        result = subprocess.run(
            ['bash', '-c', command, 'observe', str(tmp_path), source, image, cluster],
            env={
                **os.environ,
                'FAKE_IMAGE_ID': digest,
                'FAKE_RUNTIME_VERSION': '0.3.0-rc.26' if fault == 'runtime' else '0.3.0-rc.27',
            },
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == expected, (fault, result.stdout, result.stderr)
        assert ('NATIVE_RC_OBSERVATION=PASS' in result.stdout) == (fault == 'none')
        assert 'READY_NOOP' not in result.stdout
