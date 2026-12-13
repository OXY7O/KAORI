"""Source contracts for bounded native server upgrade and independent rollback."""

import hashlib
import subprocess
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[2] / 'deploy/server'


def test_upgrade_checkpoints_before_schema_and_retains_prior_identity():
    source = (SERVER / 'native-upgrade.sh').read_text()
    assert source.index('NATIVE_SERVER_MIGRATION_GRAPH=PASS') < source.index('capture_native_checkpoint')
    upgrade = source.split('upgrade_native_candidate() {', 1)[1]
    assert upgrade.index('verify_native_upgrade_candidate') < upgrade.index('capture_native_checkpoint')
    assert source.index('capture_native_checkpoint') < source.index('record "$KAORI_STATE_DIR/native-upgrade-pending"')
    assert source.index('native-upgrade-pending') < source.index('run --rm --no-deps --pull never -T migrate')
    assert 'native-upgrade-previous' in source
    assert 'native-upgrade-checkpoint' in source
    assert 'infrastructure container identity changed' in source
    assert 'operator init' not in source


def test_rollback_is_independent_and_pending_fences_ordinary_actions():
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    recovery = (SERVER / 'native-recovery.sh').read_text()
    assert '--native-rollback) restore_native_checkpoint' in lifecycle
    assert 'pending upgrade; no ordinary lifecycle action' in lifecycle
    assert 'source_receipt="$source_state/native-upgrade-previous"' in recovery
    assert 'source_pointer="$source_state/native-upgrade-checkpoint"' in recovery
    assert 'check_virgin' in recovery
    start = lifecycle.split('  --native-start)', 1)[1].split('  --native-stop)', 1)[0]
    assert start.index('invalidate_latest_checkpoint') < start.index('start postgres redis')


def test_cloud_upgrade_preflight_reuses_guard_without_deployment_authority():
    source = (SERVER / 'native-upgrade.sh').read_text()
    preflight = source.split('preflight_native_cloud_upgrade() {', 1)[1].split('\n}\n', 1)[0]
    assert preflight.index('require_qualified') < preflight.index('verify_native_upgrade_candidate')
    assert preflight.index('verify_container_identity') < preflight.index('verify_native_upgrade_candidate')
    assert 'UPGRADE_ELIGIBILITY=NOT_ADMITTED' in preflight
    for forbidden in ('capture_native_checkpoint', 'record ', 'git -C "$ROOT_DIR" switch', ' migrate', ' unseal'):
        assert forbidden not in preflight
    guard = source.split('verify_native_upgrade_candidate() {', 1)[1].split('\n}\n', 1)[0]
    assert 'refs/tags/$next_version^{commit}' in guard
    assert 'org.opencontainers.image.version' in guard
    assert 'candidate changes startup or infrastructure authority' in guard
    assert 'existing migration history changed' in guard
    assert 'docker run --rm --pull never --network none' in guard
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert '--native-cloud-upgrade-preflight) preflight_native_cloud_upgrade' in lifecycle
    assert 'existing lifecycle lock required for Cloud upgrade preflight' in lifecycle
    cloud = lifecycle.split('# First-party Cloud is a permanent bundled target', 1)[1].split('# Finalization', 1)[0]
    assert '--native-cloud-upgrade-preflight' in cloud
    assert '--native-upgrade)' not in cloud


@pytest.mark.parametrize(
    'case',
    ['valid', 'wrong-tag', 'wrong-version', 'wrong-registry', 'wrong-user', 'not-descendant', 'authority', 'migration'],
)
def test_cloud_candidate_guard_refuses_unadmitted_identity(case):
    script = r"""
set -Eeuo pipefail
source "$1"
case_name="$2"
action=--native-cloud-upgrade-preflight
project=kaori-app-cloud
ROOT_DIR=/candidate
sha=$(printf 'a%.0s' {1..40})
next_sha=$(printf 'b%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'a%.0s' {1..64})
next_image=ghcr.io/oxy7o/kaori@sha256:$(printf 'b%.0s' {1..64})
next_version=v0.3.0-rc.24
if [[ "$case_name" = wrong-registry ]]; then
  next_image="ghcr.io/foreign/kaori@sha256:$(printf 'b%.0s' {1..64})"
fi
fail() { echo "$*" >&2; exit 1; }
git() {
  shift 2
  case "$1" in
    symbolic-ref) return 1 ;;
    cat-file) return 0 ;;
    merge-base) [[ "$case_name" != not-descendant ]] ;;
    rev-parse)
      if [[ "$case_name" = wrong-tag ]]; then printf '%s\n' "$sha"; else printf '%s\n' "$next_sha"; fi ;;
    diff)
      if [[ "$*" = *--diff-filter=* ]]; then
        [[ "$case_name" != migration ]]
      else
        [[ "$case_name" != authority ]]
      fi ;;
    *) return 99 ;;
  esac
}
docker() {
  case "$1 $2" in
    'image inspect')
      case "$4" in
        *image.revision*) printf '%s\n' "$next_sha" ;;
        *image.version*)
          if [[ "$case_name" = wrong-version ]]; then echo v0.3.0-rc.25; else echo "$next_version"; fi ;;
        *image.source*) echo https://github.com/OXY7O/KAORI ;;
        *Config.User*)
          if [[ "$case_name" = wrong-user && "$5" = "$next_image" ]]; then
            echo '0 linux amd64'
          else
            echo '1000 linux amd64'
          fi ;;
        *Created*) echo '2026-12-12T00:00:00Z' ;;
        *) return 99 ;;
      esac ;;
    'run --rm') echo NATIVE_SERVER_MIGRATION_GRAPH=PASS ;;
    *) return 99 ;;
  esac
}
query_db() { echo abc123; }
verify_native_upgrade_candidate
"""
    result = subprocess.run(
        ['bash', '-c', script, 'upgrade-guard', str(SERVER / 'native-upgrade.sh'), case],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == (0 if case == 'valid' else 1), result.stderr
    assert ('NATIVE_SERVER_MIGRATION_GRAPH=PASS' in result.stdout) == (case == 'valid')


def test_cloud_execution_preserves_infrastructure_and_recovery_history():
    source = (SERVER / 'native-upgrade.sh').read_text()
    upgrade = source.split('upgrade_native_cloud_candidate() {', 1)[1].split('\n}\n', 1)[0]
    assert upgrade.index('require_native_cloud_upgrade_admission') < upgrade.index(
        'capture_native_physical_checkpoint_candidate'
    )
    assert upgrade.index('capture_native_physical_checkpoint_candidate') < upgrade.index(
        'verify_native_physical_restore_candidate'
    )
    assert upgrade.index('verify_native_physical_restore_candidate') < upgrade.index('native-upgrade-pending')
    assert upgrade.index('native-upgrade-pending') < upgrade.index('run --rm --no-deps --pull never -T migrate')
    assert upgrade.index('recreate_native_cloud_application') < upgrade.index('new-qualification')
    recreation = source.split('recreate_native_cloud_application() {', 1)[1].split('\n}\n', 1)[0]
    assert recreation.index('verify_before_beat') < recreation.index('--force-recreate beat')
    assert recreation.index('verify_native_application_release_env') < recreation.index('--force-recreate beat')
    assert recreation.index('assert_native_physical_storage_only') < recreation.index('--force-recreate --wait')
    for forbidden in (' migrate', 'stop secret-store', 'start postgres', 'docker volume rm'):
        assert forbidden not in recreation
    assert upgrade.index('new-qualification') < upgrade.index('record "$history/completed"')
    assert upgrade.index('record "$history/completed"') < upgrade.index(
        'mv -T -- "$KAORI_STATE_DIR/native-upgrade-pending"'
    )
    assert 'physical_infrastructure_identity' in upgrade
    for forbidden in ('start secret-store', 'stop secret-store', ' unseal', 'down ', 'docker volume rm'):
        assert forbidden not in upgrade
    policy = source.split('require_native_cloud_upgrade_admission() {', 1)[1].split('\n}\n', 1)[0]
    assert 'private_checkpoint_file "$approval"' in policy
    assert 'native_cloud_upgrade_admission_identity' in policy
    assert 'issuecomment-' in policy


def test_cloud_admission_identity_executes_both_digest_pipelines(tmp_path):
    configs = [tmp_path / name for name in ('deploy.env', 'app.env', 'native-startup.env')]
    for path in configs:
        path.write_text(f'fixture={path.name}\n')
    configuration_input = ''.join(f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path}\n' for path in configs)
    implementation = hashlib.sha256(b'reviewed tree\n').hexdigest()
    expected = f'{implementation} {hashlib.sha256(configuration_input.encode()).hexdigest()} cluster-fixture'
    script = r"""
set -Eeuo pipefail
source "$1"
ROOT_DIR="$2"
next_sha=reviewed
cluster=cluster-fixture
KAORI_DEPLOY_ENV_FILE="$3"
KAORI_APP_ENV_FILE="$4"
KAORI_NATIVE_STARTUP_ENV_FILE="$5"
fail() { echo "$*" >&2; exit 1; }
git() {
  [[ "$1 $2 $3 $4 $5" = "-C $ROOT_DIR ls-tree -r $next_sha" ]] || return 99
  printf 'reviewed tree\n'
}
native_cloud_upgrade_admission_identity
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'admission-digest',
            str(SERVER / 'native-upgrade.sh'),
            str(tmp_path),
            *(str(path) for path in configs),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    ('case', 'expected_last'),
    [
        ('valid', 'verify-all'),
        ('rc', 'verify-all'),
        ('wrong-project', ''),
        ('infra-before', ''),
        ('storage', 'storage'),
        ('web-failure', 'web'),
        ('worker-failure', 'before-beat'),
        ('worker-version', 'before-beat'),
        ('duplicate-version', 'before-beat'),
        ('build-date', 'before-beat'),
        ('beat-failure', 'beat'),
        ('beat-version', 'container-identity'),
        ('provider', 'observe'),
        ('infra-after', 'observe'),
    ],
)
def test_cloud_application_recreation_fails_closed_before_qualification(case, expected_last, tmp_path):
    trace = tmp_path / 'trace'
    script = r"""
set -Eeuo pipefail
source "$1"
case_name="$2"
trace="$3"
project=kaori-app-cloud
version=v0.3.0
[[ "$case_name" != rc ]] || version=v0.3.0-rc.27
[[ "$case_name" != wrong-project ]] || project=kaori-app-uat-test
sha=$(printf 'a%.0s' {1..40})
APP_BUILD_DATE=2026-12-12T13:48:29Z
workers=(worker registry-security-worker maintenance-worker runtime-worker validation-worker analytics-worker
  reports-worker forecasting-worker resolver-execution-worker resolver-maintenance-worker)
compose=(fake_compose)
fail() { echo "$*" >&2; exit 1; }
step() { printf '%s\n' "$1" >> "$trace"; }
physical_infrastructure_identity() {
  if [[ "$case_name" = infra-before ]] ||
    { [[ "$case_name" = infra-after ]] && grep -qx observe "$trace"; }; then
    echo changed
  else
    echo unchanged
  fi
}
assert_native_physical_storage_only() { step storage; [[ "$case_name" != storage ]] || fail storage; }
fake_compose() {
  case "$1" in
    up)
      if [[ "${!#}" = beat ]]; then
        [[ "$*" = 'up -d --no-deps --pull never --force-recreate beat' ]] || exit 99
        step beat; [[ "$case_name" != beat-failure ]]
      else
        [[ "$*" = "up -d --no-deps --pull never --force-recreate --wait web ${workers[*]}" ]] || exit 99
        step web; [[ "$case_name" != web-failure ]]
      fi ;;
    ps)
      [[ "$2" = -q ]] || exit 99
      if [[ "$3" = beat ]]; then echo bbbbbbbbbbbb; else echo aaaaaaaaaaaa; fi ;;
    *) exit 99 ;;
  esac
}
docker() {
  [[ "$1" = inspect && "$2" = --format ]] || exit 99
  runtime_version="${version#v}"
  if [[ "$case_name" = worker-version && "$4" = aaaaaaaaaaaa ]] ||
     [[ "$case_name" = beat-version && "$4" = bbbbbbbbbbbb ]]; then runtime_version=0.2.9; fi
  printf 'APP_VERSION=%s\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\nUNRELATED=not-logged\n' \
    "$runtime_version" "$sha" "$([[ "$case_name" = build-date ]] && echo wrong || echo "$APP_BUILD_DATE")"
  if [[ "$case_name" = duplicate-version ]]; then printf 'APP_VERSION=%s\n' "$runtime_version"; fi
}
verify_before_beat() { step before-beat; [[ "$case_name" != worker-failure ]] || fail worker; }
verify_container_identity() { step container-identity; }
observe() { step observe; [[ "$case_name" != provider ]]; }
verify_all() { step verify-all; }
recreate_native_cloud_application unchanged
"""
    result = subprocess.run(
        ['bash', '-c', script, 'recreation', str(SERVER / 'native-upgrade.sh'), case, str(trace)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if case in ('valid', 'rc') else 1), result.stderr
    steps = trace.read_text(encoding='utf-8').splitlines() if trace.exists() else []
    assert (steps[-1] if steps else '') == expected_last
    if case in ('valid', 'rc'):
        assert steps == ['storage', 'web', 'before-beat', 'beat', 'container-identity', 'observe', 'verify-all']
    assert 'UNRELATED=' not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ('path', 'expected'),
    [
        ('scripts/environment-credential-preflight.sh', 0),
        ('scripts/server_database_boundary.py', 1),
        ('scripts/server_native_migrate.py', 1),
        ('scripts/setup/fixture.py', 1),
        ('compose.production.yml', 1),
        ('Dockerfile', 1),
        ('deploy/server/native-cloud-delivery.sh', 0),
    ],
)
def test_cloud_authority_pathspec_keeps_only_exact_ci_preflight_exception(tmp_path, path, expected):
    source = (SERVER / 'native-upgrade.sh').read_text()
    start = 'git -C "$ROOT_DIR" diff --quiet --no-renames "$sha" "$next_sha" -- '
    guard = start + source.split(start, 1)[1].split(' ||', 1)[0]
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(
        [
            'git',
            '-C',
            str(tmp_path),
            '-c',
            'user.name=Fixture',
            '-c',
            'user.email=fixture@example.invalid',
            'commit',
            '--allow-empty',
            '-qm',
            'baseline',
        ],
        check=True,
    )
    target = tmp_path / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('fixture\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(tmp_path), 'add', '--', path], check=True)
    subprocess.run(
        [
            'git',
            '-C',
            str(tmp_path),
            '-c',
            'user.name=Fixture',
            '-c',
            'user.email=fixture@example.invalid',
            'commit',
            '-qm',
            'candidate',
        ],
        check=True,
    )
    result = subprocess.run(
        [
            'bash',
            '-c',
            'set -Eeuo pipefail\nROOT_DIR="$1"\nsha=HEAD~1\nnext_sha=HEAD\n' + guard,
            'authority-pathspec',
            str(tmp_path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == expected, result.stderr
