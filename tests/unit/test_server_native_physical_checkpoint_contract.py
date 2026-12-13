"""Provider-preserving physical capture remains isolated and fenced."""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / 'deploy/server'


@pytest.mark.parametrize(
    ('project', 'external', 'report', 'archive', 'port', 'allowed'),
    [
        ('kaori-app-uat-recovery-source-a', 'false', 'false', 'false', '', True),
        ('kaori-app-cloud', 'false', 'false', 'false', '', False),
        ('kaori-app-uat-recovery-target-a', 'false', 'false', 'false', '', False),
        ('kaori-app-uat-recovery-source-a', 'true', 'false', 'false', '', False),
        ('kaori-app-uat-recovery-source-a', 'false', 'true', 'false', '', False),
        ('kaori-app-uat-recovery-source-a', 'false', 'false', 'true', '', False),
        ('kaori-app-uat-recovery-source-a', 'false', 'false', 'false', '5001', False),
    ],
)
@pytest.mark.parametrize('action', ['--native-physical-checkpoint-qualification', '--native-physical-restore-proof'])
def test_physical_checkpoint_source_scope(tmp_path, project, external, report, archive, port, allowed, action):
    app = tmp_path / 'app.env'
    app.write_text(f'KAORI_PUBLIC_BASE_URL=https://{project}.invalid\n')
    source = SERVER / 'native-physical-checkpoint.sh'
    command = r"""
set -Eeuo pipefail
source "$1"
project="$2"
external_postgres="$3"
report_active="$4"
archive_active="$5"
KAORI_LOCAL_WEB_PORT="$6"
KAORI_APP_ENV_FILE="$7"
report_database_profile=false
action="$8"
KAORI_NETWORK_NAME="$project"
KAORI_COMPOSE_PROJECT="$project"
fail() { echo "$*" >&2; exit 1; }
require_native_physical_source
"""
    result = subprocess.run(
        ['bash', '-c', command, 'physical', str(source), project, external, report, archive, port, str(app), action],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


def test_physical_capture_is_distinct_from_eligible_offline_checkpoint():
    source = (SERVER / 'native-physical-checkpoint.sh').read_text()
    capture = source.split('capture_native_physical_checkpoint_candidate() {', 1)[1]
    assert capture.index('require_native_physical_source') < capture.index('require_qualified')
    assert capture.index('assert_native_physical_cluster') < capture.index('confirm ')
    assert capture.index('IDENTIFY_SYSTEM') < capture.index('native-physical-checkpoint-pending')
    assert capture.index('replay_available >') < capture.index('native-physical-checkpoint-pending')
    assert capture.index('native-physical-checkpoint-pending') < capture.index('\n  drain\n')
    assert capture.index('\n  drain\n') < capture.index('timeout -k 10 300 pg_basebackup')
    assert capture.index('timeout -k 10 300 pg_basebackup') < capture.index('pg_verifybackup')
    assert capture.index('pg_verifybackup') < capture.index('postgres-cluster.tar')
    assert capture.index('sha256sum -c --status SHA256SUMS') < capture.index('native-physical-checkpoint-captured')
    assert 'RECOVERY_ELIGIBILITY=NOT_ADMITTED' in capture
    for forbidden in ('stop secret-store', 'stop postgres', ' unseal', ' migrate', 'latest-native-checkpoint', 'up -d'):
        assert forbidden not in capture
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert 'physical checkpoint attempt retained; independent disposition required' in lifecycle
    cloud = lifecycle.split('# First-party Cloud is a permanent bundled target', 1)[1].split('# Finalization', 1)[0]
    assert '--native-physical-checkpoint-qualification' not in cloud
    assert '--native-physical-checkpoint-qualification) capture_native_physical_checkpoint_candidate' in lifecycle


def test_physical_restore_proof_is_socket_only_and_retains_fence():
    source = (SERVER / 'native-physical-checkpoint.sh').read_text()
    proof = source.split('verify_native_physical_restore_candidate() {', 1)[1].split(
        'capture_native_physical_checkpoint_candidate() {', 1
    )[0]
    assert proof.index('private_checkpoint_file "$receipt"') < proof.index('docker run')
    assert proof.index('physical archive checksum mismatch') < proof.index('docker run')
    assert proof.index('native-physical-restore-proof-attempted') < proof.index('docker run')
    assert '--network none --read-only --cap-drop ALL' in proof
    assert '--mount type=volume,destination=/var/lib/postgresql/data' in proof
    assert 'source=' not in proof
    assert proof.index('pg_verifybackup') < proof.index('pg_ctl -D "$work/data" -l')
    assert 'SELECT pg_is_in_recovery()' in proof
    assert 'SELECT system_identifier FROM pg_control_system()' in proof
    assert 'public.openbao_kv_store' in proof
    assert proof.index('physical archive changed') < proof.index('native-physical-restore-proof-verified')
    assert 'PROVIDER_RECOVERY=NOT_ADMITTED' in proof
    assert 'RECOVERY_ELIGIBILITY=NOT_ADMITTED' in proof
    assert 'RUNTIME=FENCED' in proof
    lifecycle = (SERVER / 'native-lifecycle.sh').read_text()
    assert '--native-physical-restore-proof) verify_native_physical_restore_candidate' in lifecycle
    assert 'if [[ "$action" != --native-physical-restore-proof ]]; then' in lifecycle


def test_physical_replay_reuses_independent_recovery_without_legacy_pointer():
    source = (SERVER / 'native-physical-checkpoint.sh').read_text()
    proof = source.split('verify_native_physical_restore_candidate() {', 1)[1].split(
        'capture_native_physical_checkpoint_candidate() {', 1
    )[0]
    assert proof.index('pg_verifybackup') < proof.index('pg_dump')
    assert proof.index('pg_dump') < proof.index('native-server-physical-derived-v1')
    assert proof.index('native-physical-restore-proof-verified') < proof.index('stop secret-store postgres redis')
    assert proof.index('stop secret-store postgres redis') < proof.index('native-physical-recovery-pointer')
    assert (
        'if [[ "$action" != --native-cloud-upgrade && "$action" != --native-cloud-stable-capture-internal ]]; then\n'
        '    "${compose[@]}" stop secret-store postgres redis' in proof
    )
    assert 'disposable source not fully stopped' in proof
    assert proof.index('require_native_physical_source') < proof.index('stop secret-store postgres redis')
    assert 'latest-native-checkpoint' not in proof
    recovery = (SERVER / 'native-recovery.sh').read_text()
    assert 'physical-derived recovery limited to disposable qualification' in recovery
    assert 'physical replay proof/source binding differs' in recovery
    assert 'native-physical-recovery-lineage' in recovery
    assert 'source_pointer="$source_state/native-physical-recovery-pointer"' in recovery
    prepare = (SERVER / 'prepare-native-host.py').read_text()
    assert 'Physical-derived recovery requires exact disposable pair' in prepare


@pytest.mark.parametrize(
    ('major', 'foreign', 'allowed'),
    [('16', False, True), ('17', False, True), ('18', False, False), ('16', True, False)],
)
def test_physical_cluster_major_and_inventory(major, foreign, allowed):
    command = r"""
set -Eeuo pipefail
source "$1"
case_major="$2"
foreign="$3"
fail() { echo "$*" >&2; exit 1; }
query_db() {
  case "$2" in
    *server_version_num*) echo "$case_major" ;;
    *pg_is_in_recovery*) echo f ;;
    *pg_database*)
      printf '%s\n' kaori kaori_secret_store postgres template0 template1
      if [[ "$foreign" = true ]]; then echo unrelated; fi ;;
    *pg_tablespace*) printf '%s\n' pg_default pg_global ;;
    *pg_stat_progress_basebackup*|*pg_replication_slots*) echo 0 ;;
    *) return 99 ;;
  esac
}
assert_native_physical_cluster
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            command,
            'physical-cluster',
            str(SERVER / 'native-physical-checkpoint.sh'),
            major,
            str(foreign).lower(),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == (0 if allowed else 1), result.stderr


def test_physical_replay_matches_observed_source_major():
    source = (SERVER / 'native-physical-checkpoint.sh').read_text()
    assert 'test "$(cat "$work/data/PG_VERSION")" = "$4"' in source
    assert 'proof "$db_admin" "$original_system" "$cluster" "$pg_major"' in source
    assert 'SHOW server_version_num' in source


@pytest.mark.parametrize('case', ['exact', 'extra', 'missing'])
def test_physical_network_inventory_ignores_only_empty_records(case):
    command = r"""
set -Eeuo pipefail
source "$1"
case_name="$2"
project=kaori-app-cloud
KAORI_NETWORK_NAME="$project"
fail() { echo "$*" >&2; exit 1; }
docker() {
  case "$1 $2" in
    'ps --filter') printf '%s\n' postgres redis secret-store ;;
    'network inspect')
      # Docker adds a newline after the Go template's final println.
      printf '%s\n' postgres-id redis-id
      if [[ "$case_name" != missing ]]; then echo secret-store-id; fi
      if [[ "$case_name" = extra ]]; then echo foreign-id; fi
      printf '\n' ;;
    *) return 99 ;;
  esac
}
physical_infrastructure_identity() {
  printf '%s\n' 'postgres-id true started 0' 'redis-id true started 0' 'secret-store-id true started 0'
}
query_db() { echo 0; }
assert_native_physical_storage_only
"""
    result = subprocess.run(
        ['bash', '-c', command, 'physical-network', str(SERVER / 'native-physical-checkpoint.sh'), case],
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == (0 if case == 'exact' else 1), result.stderr
