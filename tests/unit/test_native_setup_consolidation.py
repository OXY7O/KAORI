"""Cross-component native setup contracts, no live Docker or provider."""
from pathlib import Path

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
    assert 'ARCHIVE_STORAGE_BACKEND=local' in source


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
    for forbidden in ('operator init', 'native-storage prepare', 'native-startup-provision', 'db-bootstrap-admin', 'pg_restore'):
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
    assert 'apply_bootstrap(cluster_id, token, native_workload=True)' in command
    assert 'retire_initial_root(cluster_id, token)' in command


def test_optional_reader_preparation_is_explicit_and_before_root_retirement():
    cli = (ROOT / 'kaori').read_text()
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    command = (ROOT / 'app/commands/secret_store.py').read_text()
    assert 'prepare_optional_readers=false' in cli
    assert 'optional reader preparation is initial-install only' in cli
    assert 'reader_dir="$state/runtime-readers"' in lifecycle
    assert 'chmod 0600 "$reader_dir/$reader.pem"' in lifecycle
    assert command.index('enroll_runtime_readers(cluster_id, token, readers)') < command.index('retire_initial_root(cluster_id, token)')


def test_native_checkpoint_does_not_use_legacy_authority_after_jwt_failure():
    local = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    server = (SERVER / 'native-lifecycle.sh').read_text()
    for source in (local, server):
        assert "REGISTRATION_AUTH_METHOD=jwt" in source
        assert "REGISTRATION_AUTH_METHOD=approle" in source
        assert '--legacy-compare' in local
        assert '--server-legacy-compare' in server
    assert 'native-startup-compare --server-compare' in server
    assert 'compare_startup_material' in (SERVER / 'native-recovery.sh').read_text()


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
    assert source.index('LDAP committed scope changed between reader probes') < source.index('mv -T -- "$refreshed" "$receipt"')
