"""Native paired checkpoint and retirement of pre-release ENV recovery."""

import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_native_checkpoint_reuses_quiesced_capture_and_checksums():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-checkpoint)\n', 1)[1].split('  upgrade)', 1)[0]
    assert 'verify_registration' in action
    assert 'verify_app' in action
    qualification = source.split('qualify_native_checkpoint_material() {', 1)[1].split('case "$action" in', 1)[0]
    assert 'retired application secret assignments' in qualification
    assert 'qualify_native_checkpoint_material' in action
    assert 'read_protected_material' in source
    assert 'native-startup-proxy-compare --proxy-compare' in qualification
    assert 'native Proxy registration required for checkpoint qualification' in qualification
    assert '--legacy-compare' not in qualification
    assert 'REGISTRATION_AUTH_METHOD=jwt' not in qualification
    assert action.index('stop_writers') < action.index('\n    checkpoint\n')
    assert 'manifest+=(checkpoint-format startup-versions web-port)' in source
    assert 'sha256sum "${manifest[@]}"' in source
    assert 'native checkpoint requires a native installation' in source


def test_legacy_env_lifecycle_retired_before_target_context():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    assert 'fresh|prepare-recovery|backup|restore) abort' in source
    assert source.index('legacy ENV lifecycle retired') < source.index('fresh_context "$2"')
    assert 'legacy ENV upgrade retired' in source


def test_lifecycle_shell_syntax():
    result = subprocess.run(
        ['bash', '-n', str(ROOT / 'scripts/devcontainer/lifecycle.sh')],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_native_manifest_excludes_raw_env_and_validates_before_receipt():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    checkpoint = source.split('checkpoint() {', 1)[1].split('restore_payloads() {', 1)[0]
    assert 'cp "$root/.env"' not in checkpoint
    assert 'application.env' not in checkpoint
    assert 'restore_keys()' not in source
    assert 'validate_backup()' not in source
    assert checkpoint.index('sha256sum -c --status SHA256SUMS') < checkpoint.index('mv -T -- "$pointer"')
    assert 'checkpoint file is incomplete or not private' in checkpoint
    assert source.count('\n  native-checkpoint)\n') == 1
    assert source.count('\n  backup)\n') == 0
    assert source.count('\n  upgrade)\n') == 1
    assert source.count('\n  restore)\n') == 0


def test_native_data_restore_reuses_existing_restore_without_startup():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-restore-data)\n', 1)[1].split('  *) abort', 1)[0]
    assert 'native-recovery' in action
    assert 'validate_native_backup' in action
    assert 'verify_peer_inactive' in action
    assert action.index('validate_native_backup') < action.index('restore_payloads')
    assert '! -e "$state/native-restore-pending"' in action
    assert 'native-restore-data-ready' in action
    assert 'up -d' not in action
    assert 'installed-source" >' not in action
    restore = source.split('restore_payloads() {', 1)[1].split('unseal_existing_native() {', 1)[0]
    assert restore.index(': > "$state/native-restore-pending"') < restore.index('pg_restore -U postgres')
    assert 'restore_keys' not in restore
    assert 'native data restore required' in restore


def test_native_checkpoint_validation_precedes_restore_and_rejects_legacy():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    validator = source.split('validate_native_backup() {', 1)[1].split('case "$action" in', 1)[0]
    assert 'sha256sum "${manifest[@]}" | cmp -s - SHA256SUMS' in validator
    assert 'native-v1' in validator
    assert 'source-sha' in validator
    assert 'separate loopback port' in validator
    assert 'stop all source target containers' in validator
    assert 'application.env' not in validator


def test_native_recovery_preparation_never_starts_provider():
    source = (ROOT / 'scripts/devcontainer/fresh-install.sh').read_text()
    assert 'mode=native-recovery' in source
    recovery = source.split('if [[ "$mode" = native-recovery ]]; then', 1)[1].split('fi\n', 1)[0]
    assert 'recovery-prepared' in recovery
    assert 'exit 0' in recovery
    assert 'up -d' not in recovery
    compose = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text()
    common = (ROOT / 'scripts/devcontainer/fresh-common.sh').read_text()
    guard = common.split('require_native_target() {', 1)[1].split('\n}\n', 1)[0]

    assert 'source "$(dirname -- "${BASH_SOURCE[0]}")/fresh-common.sh"' in compose
    assert 'mode=$(cat "$state/install-mode")' in guard
    assert '[[ "$mode" = native || "$mode" = native-recovery ]]' in guard
    assert 'legacy ENV Compose target retired; native target required' in guard
    assert 'target belongs to another checkout' in guard
    assert 'invalid native target receipt' in guard

    assert compose.index('fresh_context "$1"') < compose.index('require_native_target')
    assert compose.index('require_native_target') < compose.index('require_native_db_credentials')
    assert compose.index('require_native_db_credentials') < compose.index('docker_local compose')

    assert source.index(': > "$state/recovery-prepared"') < source.index('stage provider-start')
    assert source.index('exit 0', source.index(': > "$state/recovery-prepared"')) < source.index('stage provider-start')


def test_native_material_recovery_preserves_original_identity():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-recover-material)\n', 1)[1].split('  native-restore-data)\n', 1)[0]
    assert 'native-restore-data-ready' in action
    assert 'original recovery source must remain stopped' in action
    assert 'unseal_existing_native' in action
    assert 'bao operator init' not in action
    unseal = source.split('unseal_existing_native() {', 1)[1].split('qualify_native_checkpoint_material() {', 1)[0]
    assert 'bao operator unseal' in unseal
    assert 'verify_native_ready' in unseal
    assert action.index('native-material-attempted"') < action.index('native-startup-recover --recover')
    assert 'up -d --no-deps --no-recreate secret-store' in action
    assert 'native-material-ready' in action
    assert 'role reconciliation and application admission still pending' in action


def test_native_recovery_admission_requires_role_and_registration_before_publication():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-admit-recovery)\n', 1)[1].split('  native-recover-material)\n', 1)[0]
    assert 'native-material-ready' in action
    assert action.index('native-admission-attempted"') < action.index('native-runtime-reconcile --reconcile-runtime')
    assert action.index('native-runtime-reconcile --reconcile-runtime') < action.index('up -d --no-deps workspace')
    assert action.index('verify_app') < action.index('native-recovery-admitted')
    assert action.index('verify_registration') < action.index('native-recovery-admitted')
    assert action.index('installed-source.tmp" "$state/installed-source"') < action.index(
        'rm -- "$state/native-restore-pending"'
    )
    assert 'life bootstrap' not in action
    assert 'db-first-run' not in action
    assert 'up -d --no-deps workspace' in action
    assert 'workers remain stopped' in action


def test_native_prepare_preflights_checkpoint_before_allocating_resources():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    prepare = source.split('  fresh-native|prepare-native-recovery)', 1)[1].split('[[ -d "$state"', 1)[0]
    assert 'validate_native_backup "$2" "$1"' in prepare
    assert prepare.index('validate_native_backup "$2" "$1"') < prepare.index('exec bash')
    validator = source.split('validate_native_backup() {', 1)[1].split('case "$action" in', 1)[0]
    assert 'check_port "$recovery_port"' in validator
    assert 'cat "$state/web-port"' not in validator


def test_native_upgrade_retains_paired_checkpoint_and_requires_compatibility():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  upgrade)\n', 1)[1].split('  native-stop-failed-upgrade)\n', 1)[0]
    assert 'merge-base --is-ancestor' in action
    assert 'native upgrade changes deployment or startup authority' in action
    assert 'existing migration history changed' in action
    assert action.index('qualify_native_checkpoint_material') < action.index('stop_writers')
    assert action.index('\n    checkpoint\n') < action.index('git -C "$root" switch --detach')
    assert 'db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only' in action
    assert action.index('NATIVE_MIGRATION_GRAPH=PASS') < action.index(
        'db-bootstrap sh scripts/devcontainer/bootstrap-db.sh --upgrade-only'
    )
    assert 'current <= ancestry' in action
    assert action.index('verify_registration', action.index('unseal_existing_native')) < action.index(
        'installed-source.tmp'
    )
    assert 'worker-recreate-pending' in action


def test_failed_upgrade_shutdown_retains_checkpoint_without_downgrade():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-stop-failed-upgrade)\n', 1)[1].split('  native-admit-recovery)\n', 1)[0]
    assert 'upgrade-checkpoint' in action
    assert 'label=com.docker.compose.project=$project' in action
    assert 'docker_local stop "${ids[@]}"' in action
    assert 'git switch' not in action
    assert 'restore into a new target' in action


def test_partial_recovery_shutdown_preserves_receipts_and_data():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-stop-failed-recovery)\n', 1)[1].split('  native-stop-failed-upgrade)\n', 1)[0]
    assert 'recovery-prepared' in action
    assert 'prepared-source' in action
    assert 'native-restore-pending' in action
    assert 'docker_local stop "${ids[@]}"' in action
    assert 'docker_local rm' not in action
    assert 'rm --' not in action
    assert 'no retry or deletion authorized' in action


def test_native_registration_never_uses_legacy_direct_login():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    verify = source.split('verify_registration() {', 1)[1].split('require_native_registration_admission() {', 1)[0]
    assert 'native-recovery && "$action" = native-admit-recovery' in verify
    assert 'native-registration verify-internal-openbao-registration' in verify
    assert 'workspace flask' not in verify
    bootstrap = source.split('  bootstrap)\n', 1)[1].split('  stop)\n', 1)[0]
    assert 'completed native bootstrap requires an existing cluster receipt' in bootstrap
    assert 'workspace flask --app run:app \\\n        bootstrap-secret-store' not in bootstrap


def test_native_checkpoint_refuses_active_publisher_and_residual_db_sessions():
    """A real publisher label must not be treated as quiescent infrastructure."""
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    body = source.split('\nensure_quiescent() {\n', 1)[1].split('\n}\n', 1)[0]
    script = (
        'set -eu\nproject=kaori-dev-fresh-fixture\n'
        'abort() { printf "%s\\n" "$*" >&2; exit 1; }\n'
        'docker_local() { printf "%s\\n" "$1" >/dev/null; printf "%s\\n" "$services"; }\n'
        'query() { printf "%s\\n" "$sessions"; }\n'
        'services=$1\nsessions=$2\n'
        'ensure_quiescent() {\n' + body + '\n}\nensure_quiescent\n'
    )
    cases = (
        ('db\nredis', '0', 0, ''),
        ('db\nredis\nnative-inventory-publisher', '0', 1, 'unexpected running writer'),
        ('db\nredis', '1', 1, 'database sessions remain'),
    )
    for services, sessions, code, error in cases:
        result = subprocess.run(
            ['bash', '-c', script, 'checkpoint-fixture', services, sessions],
            check=False,
            capture_output=True,
            text=True,
        )
        assert result.returncode == code, result.stderr
        assert error in result.stderr


def test_stop_writers_checks_separately_managed_publisher_before_stopping_services():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    publisher = source.partition('\nrequire_checkpoint_publisher_inactive() {\n')[2].split('\n}\n', 1)[0]
    stop = source.split('\nstop_writers() {\n', 1)[1].split('\n}\n', 1)[0]
    shell = (
        'set -eu\nproject=fixture\ncompose=(fixture_compose)\nwriters=(workspace secret-store)\n'
        'abort() { printf "%s\\n" "$*" >&2; exit 1; }\n'
        'docker_local() { '
        '[[ "$*" == "ps -q --filter label=com.docker.compose.project=fixture '
        '--filter label=com.docker.compose.service=native-inventory-publisher" ]] || exit 8; '
        'case "$mode" in active) echo abc ;; unavailable) return 4 ;; esac; }\n'
        'fixture_compose() { echo "$*"; }\n'
        'stop_optional_automation_worker() { echo stop-automation; }\n'
        'ensure_quiescent() { echo quiescent; }\n'
        'mode=$1\nrequire_checkpoint_publisher_inactive() {\n' + (publisher or ':') +
        '\n}\nstop_writers() {\n' + stop + '\n}\nstop_writers\n'
    )
    for mode in ('active', 'unavailable', 'inactive'):
        result = subprocess.run(
            ['bash', '-c', shell, 'stop-writers-fixture', mode],
            check=False,
            capture_output=True,
            text=True,
        )
        if mode == 'inactive':
            assert result.returncode == 0
            assert result.stdout.splitlines() == ['stop-automation', 'stop beat', 'stop workspace secret-store', 'quiescent']
        else:
            assert result.returncode == 1
            assert not result.stdout
            assert 'publisher' in result.stderr


def test_recovered_start_keeps_original_and_publisher_offline(tmp_path):
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    gate = source.partition('\nverify_recovered_publication_boundary() {\n')[2].split('\n}\n', 1)[0]
    shell = (
        'set -eu\nstate=$1\nproject=kaori-dev-fresh-fixture-dst\nmode=$2\n'
        'abort() { printf "%s\\n" "$*" >&2; exit 1; }\n'
        'docker_local() { '
        '[[ "$*" == "ps -q --filter label=com.docker.compose.project=kaori-dev-fresh-fixture-src" ]] || exit 9; '
        'case "$mode" in peer-running) echo aabb ;; inspect-failed) return 4 ;; esac; }\n'
        'require_checkpoint_publisher_inactive() { '
        'if [[ "$mode" == publisher-running ]]; then abort "publisher still active"; fi; }\n'
        'verify_recovered_publication_boundary() {\n' + (gate or ':') +
        '\n}\nverify_recovered_publication_boundary\necho core-may-proceed\n'
    )
    receipt = tmp_path / 'recovery-source-project'
    receipt.write_text('kaori-dev-fresh-fixture-src\n')
    for mode in ('peer-running', 'inspect-failed', 'publisher-running', 'inactive'):
        result = subprocess.run(
            ['bash', '-c', shell, 'recovery-fixture', str(tmp_path), mode],
            check=False,
            capture_output=True,
            text=True,
        )
        if mode == 'inactive':
            assert result.returncode == 0
            assert result.stdout == 'core-may-proceed\n'
        else:
            assert result.returncode == 1
            assert not result.stdout
    for name, next_name in (('start', 'resume'), ('resume', 'web|editor'), ('web|editor', 'editor-build')):
        action = source.split(f'\n  {name})\n', 1)[1].split(f'\n  {next_name})\n', 1)[0]
        assert action.index('verify_recovered_publication_boundary') < action.index('verify_registration' if name == 'web|editor' else 'verify_peer_inactive')
    compose = (ROOT / 'scripts/devcontainer/fresh-compose.sh').read_text()
    assert 'inventory-publisher.compose.yml' not in compose


def test_first_portable_checkpoint_captures_only_after_installed_boundary_and_confirmation():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-prepare-transition-checkpoint)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'require_installed' in action
    assert 'require_clean' in action
    assert '--source-contract' in action
    assert 'latest-checkpoint' in action
    assert 'require_checkpoint_publisher_inactive' in action
    assert 'verify_installed_transition_schema' in action
    assert action.index('verify_installed_transition_schema') < action.index('confirm ')
    assert action.index('confirm ') < action.index('stop_writers')
    assert action.index('qualify_native_checkpoint_material') < action.index('stop_writers')
    assert action.index('stop_writers') < action.index('\n    checkpoint\n')
    assert 'upgrade-pending' not in action
    assert 'init_db' not in action
    assert 'installed-source' not in action


@pytest.mark.parametrize(
    ('prior', 'schema_failure', 'expected_status', 'expected_steps'),
    [
        (False, False, 0, ['source', 'publisher', 'schema', 'storage', 'registration',
                           'confirm', 'material', 'drain', 'checkpoint']),
        (True, False, 19, []),
        (False, True, 19, ['source', 'publisher', 'schema']),
    ],
)
def test_portable_first_checkpoint_runs_existing_order_and_refuses_drift(
    tmp_path, prior, schema_failure, expected_status, expected_steps,
):
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  native-prepare-transition-checkpoint)\n', 1)[1].split('\n    ;;', 1)[0]
    state = tmp_path / 'state'
    state.mkdir()
    (state / 'install-mode').write_text('native\n')
    if prior:
        (state / 'latest-checkpoint').write_text('existing\n')
    events = tmp_path / 'events'
    fixture = tmp_path / 'checkpoint.sh'
    fixture.write_text(
        'set -euo pipefail\n'
        f'state={shlex.quote(str(state))}\n'
        f'events={shlex.quote(str(events))}\n'
        f'schema_failure={int(schema_failure)}\n'
        'project=kaori-dev-fresh-vscode-aaaaaaaaaaaaaaaa\n'
        'KAORI_PORTABLE_PROJECT=$project\nroot=/source\n'
        'installed_sha=old\nsource_sha=new\n'
        'abort() { exit 19; }\n'
        'record() { printf "%s\\n" "$1" >> "$events"; }\n'
        'require_installed() { :; }\nrequire_clean() { :; }\n'
        'bash() { record source; }\n'
        'require_checkpoint_publisher_inactive() { record publisher; }\n'
        'verify_installed_transition_schema() { record schema; [[ "$schema_failure" = 0 ]] || abort; }\n'
        'verify_storage() { record storage; }\n'
        'verify_registration() { record registration; }\n'
        'confirm() { record confirm; }\n'
        'qualify_native_checkpoint_material() { record material; }\n'
        'stop_writers() { record drain; }\n'
        'checkpoint() { record checkpoint; }\n'
        + action + '\n',
    )
    result = subprocess.run(
        ['script', '-q', '-e', '-c', f'bash {shlex.quote(str(fixture))}', '/dev/null'],
        capture_output=True, text=True, timeout=10, check=False,
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    assert (events.read_text().splitlines() if events.exists() else []) == expected_steps


def test_native_transition_real_step_reuses_fence_scoped_migrator_and_recovery_receipts():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    step = source.split('  native-transition-step)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'checkpoint_and_fence_native_transition' in step
    assert 'native-transition-image migrate' in step
    assert 'native-transition-image workspace' in step
    assert step.index('verify_native_transition_current_fence') < step.index('native-transition-image migrate')
    assert step.index('native-transition-image migrate') < step.index('native-transition-image workspace')
    assert 'verify_native_transition_candidate' in step
    assert 'worker-recreate-pending' in step
    assert 'rm -- "$state/upgrade-pending"' in step
    assert 'init_db.sh' not in step
    assert 'restore_payloads' not in step


@pytest.mark.parametrize(
    ('running', 'provider_actual', 'expected'),
    [('db\nredis', 'provider', 0), ('db\nredis\nworkspace', 'provider', 19),
     ('db\nredis', 'changed', 19)],
)
def test_prepared_transition_requires_stopped_original_and_pinned_provider(running, provider_actual, expected):
    source = (ROOT / 'scripts/devcontainer/native-transition-check.sh').read_text()
    helper = 'verify_prepared_services() {' + source.split('verify_prepared_services() {', 1)[1].split('\n}', 1)[0] + '\n}'
    script = (
        'set -euo pipefail\n'
        f'fixture_rows={shlex.quote(running)}\nprovider_actual={shlex.quote(provider_actual)}\n'
        'project=target\nold_image=old\nworker_digest=worker\nprovider_id=provider\nimage=provider-ref\n'
        'abort() { echo "$*"; exit 19; }\n'
        'docker_local() {\n'
        '  case "$1:$2" in\n'
        '    ps:--format) printf "%s\\n" "$fixture_rows";;\n'
        '    inspect:--type)\n'
        '      if [[ "$5" = "{{.Config.Image}}" ]]; then echo provider-ref; return; fi\n'
        '      case "${*: -1}" in\n'
        '        target-workspace-1) echo "target workspace exited old";;\n'
        '        target-automation-worker-1) echo "target automation-worker exited worker";;\n'
        '        target-secret-store-1) echo "target secret-store exited $provider_actual";;\n'
        '        *) exit 99;;\n'
        '      esac;;\n'
        '    image:inspect) echo "$provider_actual";;\n'
        '    *) exit 99;;\n'
        '  esac\n'
        '}\n' + helper + '\nverify_prepared_services\n'
    )
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=10, check=False)
    assert result.returncode == expected, result.stdout + result.stderr


@pytest.mark.parametrize('old_receipt_valid', [True, False])
def test_native_transition_commit_rebinds_editor_receipt_before_releasing_fence(tmp_path, old_receipt_valid):
    """Exercise the actual commit phase against disposable local receipts."""
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    step = source.split('  native-transition-step)\n', 1)[1].split('\n    ;;', 1)[0]
    commit = step.split('      commit)\n', 1)[1].split('\n      stop-candidate)', 1)[0].rsplit(';;', 1)[0]
    old = '1' * 40
    new = '2' * 40
    cluster = '11111111-1111-4111-8111-111111111111'
    recorded = old if old_receipt_valid else '3' * 40
    project = 'kaori-dev-fresh-vscode-1111111111111111'
    state = tmp_path / project
    state.mkdir(mode=0o700)
    for name, value in {
        'installed-source': old + '\n',
        'portable-editor-source': f'{recorded} {recorded}\n',
        'upgrade-pending': 'fixture fence\n',
    }.items():
        path = state / name
        path.write_text(value)
        path.chmod(0o600)
    command = (
        'set -euo pipefail\numask 077\n'
        f'source {shlex.quote(str(ROOT / "scripts/devcontainer/fresh-common.sh"))}\n'
        f'state={shlex.quote(str(state))}\nproject={project}\n'
        f'export KAORI_PORTABLE_PROJECT={project}\ninstalled_sha={old}\ncandidate={new}\n'
        f'cluster_id={cluster}\n'
        'operation=fixture; approval_pin=fixture; authority_kind=local-dev; candidate_image=fixture\n'
        'verify_native_transition_current_fence() { test -f "$state/upgrade-pending"; }\n'
        'verify_native_transition_candidate() { test -f "$state/upgrade-pending"; }\n'
        + commit
    )
    result = subprocess.run(['bash', '-c', command], capture_output=True, text=True, check=False)
    if not old_receipt_valid:
        assert result.returncode != 0
        assert (state / 'installed-source').read_text() == old + '\n'
        assert (state / 'portable-editor-source').read_text() == f'{recorded} {recorded}\n'
        assert (state / 'upgrade-pending').is_file()
        assert not (state / 'worker-recreate-pending').exists()
        return
    assert result.returncode == 0, result.stderr
    assert (state / 'installed-source').read_text() == new + '\n'
    assert (state / 'portable-editor-source').read_text() == f'{new} {new}\n'
    assert (state / 'portable-editor-source').stat().st_mode & 0o777 == 0o600
    assert (state / 'native-upgrade-admitted').read_text() == f'{new} {cluster}\n'
    assert (state / 'worker-recreate-pending').is_file()
    assert not (state / 'upgrade-pending').exists()
