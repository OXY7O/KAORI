"""Cross-component native setup contracts, no live Docker or provider."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


def test_native_identity_and_drain_are_bound_to_actual_runtime():
    source = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'persistent mount identity mismatch' in source
    assert 'docker image inspect' in source
    drain = source.split('drain() {', 1)[1].split('assert_broker_empty() {', 1)[0]
    assert drain.count('assert_broker_empty') == 2
    assert 'unacked_index' in source and 'HLEN' in source


def test_operator_modules_are_packaged_without_default_mounts():
    dockerfile = (ROOT / 'Dockerfile').read_text().split('FROM base AS production', 1)[1]
    assert 'scripts/report_native_publication.py' in dockerfile
    assert 'scripts/report_publication_handoff_writer.py' in dockerfile
    native = (SERVER / 'compose.native-startup.yml').read_text()
    assert 'report-publication-authority' not in native


def test_native_optional_s3_remains_fenced():
    assert 'native optional S3 lifecycle not admitted' in (SERVER / 'native-preflight.sh').read_text()
    source = (SERVER / 'prepare-native-host.py').read_text()
    assert 'ARCHIVE_STORAGE_BACKEND=local' not in source
    assert 'REPORT_STORAGE_BACKEND=local' not in source
    assert 'persisted UI defaults' in source


def test_native_queue_and_lock_admission():
    verify = (SERVER / 'verify.sh').read_text()
    assert 'expected ten distinct queues' in verify
    assert 'queue differs from admitted configuration' in verify
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'exec 8<>"$lock"' in lifecycle
    assert lifecycle.index('flock -n 8') < lifecycle.index('locked target changed during preflight')


def test_runtime_verification_uses_module_execution():
    source = (SERVER / 'verify.sh').read_text()
    assert 'docker exec -w /app "$cid" python -m scripts.server_database_boundary runtime' in source
    assert 'python scripts/server_database_boundary.py runtime' not in source


def test_late_install_resume_requires_original_boundary_and_no_replay():
    source = (SERVER / 'native-resume-install.sh').read_text()
    assert 'original pending install identity differs' in source
    assert 'Beat already created' in source
    assert 'repair changes exceed late-install verifier scope' in source
    assert source.index('compare_startup_material') < source.index('record "$transition"') < source.index('  drain')
    assert source.index('verify_before_beat') < source.index('up -d --no-deps --pull never beat')
    assert source.index('verify_all') < source.index('record "$qualified"') < source.index('rm -- "$pending"')
    for forbidden in (
        'operator init',
        'native-storage prepare',
        'native-startup-provision',
        'db-bootstrap-admin',
        'pg_restore',
    ):
        assert forbidden not in source


def test_fresh_install_transports_root_without_operator_token_input():
    cli = (ROOT / 'kaori').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    server = (SERVER / 'native-lifecycle.sh').read_text()
    for source in (cli, server):
        assert 'operator init -key-shares=5 -key-threshold=3 -format=json' in source
        assert '> /dev/tty' in source
        assert 'write -format=json sys/unseal -' in source
        assert 'unset bootstrap_root' in source
    assert '7< <(printf' in cli
    assert 'IFS= read -r -u 7 bootstrap_root' in lifecycle
    assert 'bootstrap-secret-store --apply --cluster-id "$cluster_id" --installer-stdin' in lifecycle
    assert 'bootstrap-secret-store --apply --cluster-id "$cluster" --installer-stdin' in server
    command = (ROOT / 'app/commands/secret_store.py').read_text()
    assert 'apply_bootstrap(cluster_id, token, native_proxy=True)' in command
    assert command.index('apply_bootstrap(cluster_id, token, native_proxy=True)') < command.index(
        'retire_initial_root(cluster_id, token)'
    )
    assert 'retire_initial_root(cluster_id, token)' in command


def test_fresh_install_uses_native_proxy_without_optional_reader_enrollment():
    cli = (ROOT / 'kaori').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    server = (SERVER / 'native-lifecycle.sh').read_text()
    command = (ROOT / 'app/commands/secret_store.py').read_text()
    assert '--prepare-optional-readers' not in cli
    assert 'enroll_runtime_readers(cluster_id, token, readers)' not in command
    for source in (lifecycle, server):
        assert '--enroll-native-proxy' in source
        assert '--installer-stdin --native-proxy' in source
        assert 'REGISTRATION_AUTH_METHOD=native_proxy' in source


def test_fresh_native_checkpoint_does_not_fallback_to_legacy_authority():
    local = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    server = (SERVER / 'native-lifecycle.sh').read_text()
    local_compare = local.split('qualify_native_checkpoint_material() {', 1)[1]
    native_compare = local_compare.split('\n}', 1)[0]
    assert 'native Proxy registration required for checkpoint qualification' in native_compare
    server_compare = server.split('compare_startup_material() {', 1)[1].split('verify_container_identity() {', 1)[0]
    for source in (native_compare, server_compare):
        assert 'native-startup-proxy-compare' in source
        assert 'native checkpoint Proxy comparison failed' in source
        assert '--legacy-compare' not in source
        assert 'REGISTRATION_AUTH_METHOD=jwt' not in source
    assert 'compare_startup_material' in (SERVER / 'native-recovery.sh').read_text()


@pytest.mark.parametrize('method', ['', 'jwt', 'approle', 'native_proxy'])
def test_checkpoint_rejects_legacy_before_reading_material(method):
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = (
        'qualify_native_checkpoint_material() {'
        + source.split(
            'qualify_native_checkpoint_material() {',
            1,
        )[1].split('\n}', 1)[0]
        + '\n}'
    )
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -euo pipefail
abort() { printf '%s\\n' "$*" >&2; exit 19; }
root=/nonexistent-kaori-test-target
registration_result="REGISTRATION_AUTH_METHOD=$1"
"""
            + helper
            + """
qualify_native_checkpoint_material
""",
            'fixture',
            method,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 19
    expected = (
        'native application configuration unavailable'
        if method == 'native_proxy'
        else 'native Proxy registration required for checkpoint qualification'
    )
    assert result.stderr.strip() == expected


@pytest.mark.parametrize(
    ('path', 'external_postgres'),
    [
        ('scripts/devcontainer/lifecycle.sh', 'false'),
        ('deploy/server/native-lifecycle.sh', 'false'),
        ('deploy/server/native-lifecycle.sh', 'true'),
    ],
)
@pytest.mark.parametrize(
    ('scenario', 'status', 'stop_count'),
    [
        ('success', 0, 1),
        ('operation-failed', 17, 1),
        ('start-failed', 7, 1),
        ('cleanup-failed', 17, 1),
    ],
)
def test_operator_proxy_cleanup_preserves_failure_and_stops_only_owned_service(
    path,
    external_postgres,
    scenario,
    status,
    stop_count,
):
    source = (ROOT / path).read_text()

    if path == 'deploy/server/native-lifecycle.sh':
        preflight = (SERVER / 'native-preflight.sh').read_text()
        assert 'external_postgres=false' in preflight
        assert 'external_postgres=true' in preflight
        assert 'external_registration=(' in preflight
        assert source.index('source "$SCRIPT_DIR/native-preflight.sh"') < source.index("native_proxy_service=''")

    helper_start = source.index("native_proxy_service=''\n") + len("native_proxy_service=''\n")
    stop_start = source.index('stop_native_proxy() {', helper_start)
    helper_end = source.index('\n}\n', stop_start) + len('\n}\n')
    helpers = source[helper_start:helper_end]

    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -euo pipefail
scenario="$1"
external_postgres="$2"

fixture_compose() {
  local model="$1"
  shift
  local service="${@: -1}"
  printf '%s %s %s\\n' "$model" "$1" "$service"
  if [[ "$1" = up && "$scenario" = start-failed ]]; then return 7; fi
  if [[ "$1" = stop && "$scenario" = cleanup-failed ]]; then return 9; fi
}

compose=(fixture_compose bundled)
external_registration=(fixture_compose external)
native_proxy_service=''
"""
            + helpers
            + """
start_native_proxy native-checkpoint-proxy
if [[ "$scenario" = success ]]; then
  stop_native_proxy native-checkpoint-proxy
else
  exit 17
fi
""",
            'fixture',
            scenario,
            external_postgres,
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == status, result.stderr
    model = 'external' if external_postgres == 'true' else 'bundled'

    assert result.stdout.splitlines() == [
        f'{model} up native-checkpoint-proxy',
        *[f'{model} stop native-checkpoint-proxy'] * stop_count,
    ]

    if scenario == 'cleanup-failed':
        assert 'Native Proxy cleanup failed' in result.stderr


def test_fresh_server_skips_static_credential_enrollment():
    server = (SERVER / 'native-lifecycle.sh').read_text()
    install = server.split('  --native-install)', 1)[1].split('  --native-start)', 1)[0]
    assert 'plan_native_ldap_identities' not in install
    assert 'prepare_native_ldap_identities' not in install
    assert 'prepare_native_storage_identities' not in install
    assert 'reader_manifest' not in install
    assert 'bootstrap-secret-store --apply --cluster-id "$cluster" --installer-stdin' in install
    assert 'unset bootstrap_root' in install
    assert 'compare_startup_material' in install
    assert 'verify_registration' in install


def test_legacy_ldap_candidate_uses_exact_planned_scopes_and_no_runtime_mounts():
    candidate = (SERVER / 'native-ldap-candidate.sh').read_text()
    assert 'prepare_native_storage_identities "ldap-$id"' in candidate
    assert 'ldap-1' not in (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'compose.ldap-candidate.yml' not in (SERVER / 'native-preflight.sh').read_text()


def test_ldap_candidate_receipt_requires_both_exact_reader_proofs():
    source = (SERVER / 'native-ldap-candidate.sh').read_text()
    assert 'distinct-jwt' in source
    assert 'for file in secret-id web.secret-id' in source
    assert source.index('LDAP committed scope changed between reader probes') < source.index(
        'mv -T -- "$refreshed" "$receipt"'
    )


def test_source_less_version_and_update_check_use_native_qualification_receipt():
    cli = (ROOT / 'kaori').read_text()
    adapter = (ROOT / 'scripts/setup/environment.sh').read_text()
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'upgrade --check --target NAME' in cli
    assert 'version --qualification --target' in cli
    assert '--native-external-version' in adapter
    assert adapter.index('bash "$root/deploy/server/deploy.sh" "$version_action"') < adapter.index(
        'discovery=(--check --installed-release'
    )
    version_case = lifecycle.split('  --native-version)\n', 1)[1].split('    ;;', 1)[0]
    assert 'require_qualified' in version_case
    assert 'INSTALLED_RELEASE=v%s' in version_case
    assert 'compose' not in version_case


def test_native_editor_handoff_reuses_admission_without_foreground_flask():
    cli = (ROOT / 'kaori').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'life editor' in cli
    assert 'complete recovery admission before editor handoff' in cli
    stage = lifecycle.split('  web|editor)\n', 1)[1].split('  config-apply|config-rollback)', 1)[0]
    editor = stage.split('if [[ "$action" = editor ]]; then', 1)[1].split('\n    fi\n    cli_evidence', 1)[0]
    assert stage.index('require_same_source') < stage.index('verify_workers') < stage.index('EDITOR_HANDOFF=PASS')
    assert 'listener.bind(("0.0.0.0", 5000))' in editor
    assert 'ps --status running -q workspace' in editor
    assert 'exit 0' in editor and 'flask --app' not in editor
    assert stage.index('EDITOR_HANDOFF=PASS') < stage.index('exec -u vscode workspace flask')


def test_local_native_proxy_material_uses_provider_owned_configuration():
    compose = (ROOT / '.devcontainer/compose.fresh-native.yml').read_text()
    install = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text()
    for scope in ('registration', 'checkpoint'):
        assert f'-config=/run/kaori/{scope}-proxy/proxy.hcl' in compose
        assert f'source: ./deploy/server/secret-store/{scope}-proxy.hcl' not in compose
    assert 'install -m 0600 "$root/deploy/server/secret-store/$scope-proxy.hcl"' in install
    assert 'for asset in proxy.hcl ca.crt client.crt client.key' in install
    assert '--network none --user openbao --entrypoint sh' in install
    assert install.index('native $scope Proxy material unreadable') < install.index('stage database-redis-start')


@pytest.mark.parametrize(
    ('state', 'expected'), [('running', 0), ('exited', 1), ('multiple', 1), ('inspection-failed', 1)]
)
def test_local_native_proxy_namespace_owner_must_be_running(state, expected):
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helper = (
        'require_running_native_proxy() {\n'
        + source.split('require_running_native_proxy() {\n', 1)[1].split('wait_registration_proxy() {', 1)[0]
    )
    result = subprocess.run(
        [
            'bash',
            '-c',
            """
set -euo pipefail
state="$1"
abort() { printf '%s\\n' "$*" >&2; exit 1; }
fixture_compose() {
  [[ "$*" = 'ps --status running -q native-checkpoint-proxy' ]] || return 3
  case "$state" in
    running) printf '%064d\\n' 1 ;;
    exited) ;;
    multiple) printf '%064d\\n%064d\\n' 1 2 ;;
    inspection-failed) return 7 ;;
  esac
}
compose=(fixture_compose)
native_proxy_service=native-checkpoint-proxy
"""
            + helper
            + 'require_running_native_proxy\n',
            'fixture',
            state,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected
    assert result.stdout == ''
    if expected:
        assert 'Proxy' in result.stderr


def test_local_proxy_retry_checks_namespace_before_and_after_comparison():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    registration = source.split('wait_registration_proxy() {', 1)[1].split('verify_registration() {', 1)[0]
    checkpoint = source.split('start_native_proxy native-checkpoint-proxy', 1)[1].split(
        "abort 'native checkpoint Proxy comparison failed'", 1
    )[0]
    for body in (registration, checkpoint):
        assert body.index('require_running_native_proxy') < body.index('run --rm --no-deps -T')
        assert body.rindex('require_running_native_proxy') > body.index('run --rm --no-deps -T')
        assert body.rindex('require_running_native_proxy') < body.index('sleep 2')


def test_post_beat_cloud_finalize_preserves_original_identity():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    source = (SERVER / 'native-resume-install.sh').read_text().split('finalize_pending_cloud_install() {', 1)[1]
    assert '--native-finalize-install) finalize_pending_cloud_install' in lifecycle
    assert 'expected_checkout="$finalize_source"' in lifecycle
    assert 'continuation changes exceed host finalization scope' in source
    assert 'native-operator-post-retirement' in source
    assert 'independent_retirement_binding' in source
    assert 'expected complete running post-Beat topology' in source
    assert source.index('compare_startup_material') < source.index('verify_all')
    assert source.index('verify_all') < source.index('record "$finalization"')
    assert (
        source.index('record "$finalization"') < source.index('record "$qualified"') < source.index('rm -- "$pending"')
    )
    for forbidden in (
        'operator init',
        'native-storage prepare',
        'native-startup-provision',
        'db-bootstrap-admin',
        'up -d',
        'force-recreate',
        'drain',
    ):
        assert forbidden not in source


@pytest.mark.parametrize(
    ('project', 'service', 'action', 'networks', 'aliases', 'allowed'),
    [
        ('kaori-app-cloud', 'web', '--native-doctor', 'private', '', True),
        ('kaori-app-cloud', 'web', '--native-doctor', 'private\nedge-public', 'kaori-web', True),
        ('kaori-app-cloud', 'web', '--native-start', 'edge-public\nprivate', 'kaori-web\nweb', True),
        ('kaori-app-cloud', 'web', '--native-stop', 'private\nedge-public', 'kaori-web', True),
        ('kaori-app-cloud', 'web', '--native-doctor', 'private\nedge-public', 'other', False),
        ('kaori-app-cloud', 'web', '--native-doctor', 'edge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'web', '--native-doctor', 'private\nedge-public\nforeign', 'kaori-web', False),
        ('kaori-app-cloud', 'worker', '--native-doctor', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'postgres', '--native-doctor', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-uat-test', 'web', '--native-doctor', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'web', '--native-install', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'web', '--native-finalize-install', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'web', '--native-upgrade', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'web', '--native-cloud-upgrade-preflight', 'private\nedge-public', 'kaori-web', True),
        ('kaori-app-cloud', 'worker', '--native-cloud-upgrade-preflight', 'private\nedge-public', 'kaori-web', False),
        ('kaori-app-cloud', 'web', '--native-cloud-upgrade', 'private\nedge-public', 'kaori-web', True),
        ('kaori-app-cloud', 'worker', '--native-cloud-upgrade', 'private\nedge-public', 'kaori-web', False),
    ],
)
def test_native_service_network_identity(project, service, action, networks, aliases, allowed):
    source = (SERVER / 'native-lifecycle.sh').read_text()
    function = source.split('verify_service_network_identity() {', 1)[1].split('verify_container_identity() {', 1)[0]
    script = r"""
set -Eeuo pipefail
project="$1"
action="$2"
KAORI_NETWORK_NAME=private
mock_networks="$4"
mock_aliases="$5"
fail() { echo "$*" >&2; exit 1; }
docker() {
  [[ "$1" = inspect && "$2" = --format && "$4" = test-container ]] || exit 99
  case "$3" in
    *Aliases*) printf '%s\n' "$mock_aliases" ;;
    *Networks*) printf '%s\n' "$mock_networks" ;;
    *) exit 99 ;;
  esac
}
"""
    script += (
        '\nverify_service_network_identity() {' + function + '\nverify_service_network_identity "$3" test-container'
    )
    result = subprocess.run(
        ['bash', '-c', script, 'network-contract', project, action, service, networks, aliases],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


@pytest.mark.parametrize(
    ('project', 'action', 'external', 'changed_path', 'reverse', 'allowed'),
    [
        ('kaori-app-cloud', '--native-doctor', 'false', 'deploy/server/native-lifecycle.sh', False, True),
        ('kaori-app-cloud', '--native-doctor', 'false', 'deploy/server/native-recovery.sh', False, True),
        ('kaori-app-cloud', '--native-doctor', 'false', 'compose.production.yml', False, False),
        ('kaori-app-cloud', '--native-doctor', 'false', 'app/models/example.py', False, False),
        ('kaori-app-cloud', '--native-doctor', 'false', 'migrations/versions/example.py', False, False),
        ('kaori-app-cloud', '--native-doctor', 'false', 'deploy/server/native-preflight.sh', False, False),
        ('kaori-app-cloud', '--native-doctor', 'false', 'deploy/server/native-lifecycle.sh', True, False),
        ('kaori-app-uat-test', '--native-doctor', 'false', 'deploy/server/native-lifecycle.sh', False, False),
        ('kaori-app-cloud', '--native-start', 'false', 'deploy/server/native-lifecycle.sh', False, False),
        ('kaori-app-cloud', '--native-doctor', 'true', 'deploy/server/native-lifecycle.sh', False, False),
    ],
)
def test_cloud_doctor_host_source_scope(tmp_path, project, action, external, changed_path, reverse, allowed):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(tmp_path), *args], text=True).strip()

    git('init', '-q')
    git('config', 'user.name', 'Test')
    git('config', 'user.email', 'test@example.invalid')
    (tmp_path / 'VERSION').write_text('0.3.0')
    git('add', '.')
    git('commit', '-qm', 'installed')
    installed = git('rev-parse', 'HEAD')
    changed = tmp_path / changed_path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text('reviewed delta')
    git('add', '.')
    git('commit', '-qm', 'host candidate')
    reviewed = git('rev-parse', 'HEAD')
    if reverse:
        installed, reviewed = reviewed, installed
    source = (SERVER / 'native-lifecycle.sh').read_text()
    function = source.split('verify_cloud_doctor_source() {', 1)[1].split('\n}\n', 1)[0]
    script = r"""
set -Eeuo pipefail
ROOT_DIR="$1"
project="$2"
action="$3"
external_postgres="$4"
fail() { echo "$*" >&2; exit 1; }
"""
    script += '\nverify_cloud_doctor_source() {' + function + '\n}\nverify_cloud_doctor_source "$5" "$6"'
    result = subprocess.run(
        ['bash', '-c', script, 'doctor-contract', str(tmp_path), project, action, external, installed, reviewed],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


def test_cloud_doctor_host_source_preserves_qualification_boundary():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    environment = (ROOT / 'scripts/setup/environment.sh').read_text()
    assert 'verify_cloud_doctor_source "$sha" "$doctor_source"' in lifecycle
    assert 'expected_checkout="$doctor_source"' in lifecycle
    assert 'git -C "$ROOT_DIR" diff --cached --quiet' in lifecycle
    doctor = lifecycle.rsplit('  --native-doctor)', 1)[1]
    assert doctor.index('require_qualified') < doctor.index('verify_container_identity') < doctor.index('verify_all')
    assert doctor.index('verify_all') < doctor.index('NATIVE_CLOUD_DOCTOR_HOST_SOURCE=PASS')
    assert 'force-recreate' not in doctor
    assert 'record "$qualified"' not in doctor
    assert 'Cloud doctor requires exact reviewed host source' in environment
