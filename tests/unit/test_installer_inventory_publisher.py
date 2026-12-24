"""Installer inventory checks preserve the target and never grant authority."""

import subprocess
from pathlib import Path

import pytest

from scripts.setup import inventory_publisher_check as check

ROOT = Path(__file__).resolve().parents[2]
PROJECT = 'kaori-dev-fresh-vscode-899c53eeb1450103'
PIN = 'ghcr.io/oxy7o/kaori-automation-worker@sha256:' + 'a' * 64


IMAGE_ID = 'sha256:' + 'b' * 64


def service(name, *, running=True, image='ignored', mounts=()):
    return {
        'Config': {
            'Labels': {'com.docker.compose.project': PROJECT, 'com.docker.compose.service': name},
            'Image': image,
        },
        'ImageID': IMAGE_ID,
        'WriterSecurity': {
            'User': '1001:1002',
            'ReadOnlyRootfs': True,
            'Privileged': False,
            'CapAdd': None,
            'CapDrop': ['ALL'],
            'SecurityOpt': ['no-new-privileges:true'],
        },
        'State': {'Running': running},
        'Mounts': list(mounts),
    }


def test_existing_target_reports_unconfigured_and_preserves_installation():
    result = check.review_project(
        PROJECT,
        [
            service('workspace'),
            service('secret-store'),
            service('automation-worker', image=PIN),
        ],
    )
    assert result['status'] == 'publisher_not_configured'
    assert result['worker_pinned'] is True
    assert result['openbao_container_running'] is True
    assert result['target_changed'] is False
    assert result['publish_authorized'] is False
    assert result['reinstall_initiated'] is False


def test_web_mounts_alone_do_not_establish_a_running_writer():
    mounts = [{'Destination': target, 'Type': 'bind', 'RW': False} for target in check.WEB_MOUNTS]
    docs = [service('workspace', mounts=mounts), service('secret-store'), service('automation-worker', image=PIN)]
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_not_running'
    assert check.review_project(PROJECT, docs)['publish_authorized'] is False
    mounts[0]['RW'] = True
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_mount_unsafe'


def test_running_writer_must_have_exact_isolated_mounts_before_enrollment_readback():
    web = [{'Destination': target, 'Type': 'bind', 'RW': False} for target in check.WEB_MOUNTS]
    socket = '/run/kaori/inventory-publication'
    files = [
        '/run/kaori/inventory-publication-authority',
        '/run/kaori/inventory-publication-identity/publisher.pem',
        '/run/kaori/inventory-database/postgresql-runtime.json',
        '/run/kaori/inventory-provider-ca.crt',
        '/run/kaori/postgres-ca.crt',
    ]
    writer = [{'Destination': target, 'Type': 'bind', 'RW': False} for target in files]
    writer.append({'Destination': socket, 'Type': 'bind', 'RW': True})
    docs = [
        service('workspace', mounts=web),
        service('secret-store'),
        service('automation-worker', image=PIN),
        service('native-inventory-publisher', mounts=writer),
    ]
    result = check.review_project(PROJECT, docs)
    assert result['status'] == 'verify_native_enrollment'
    assert result['publish_authorized'] is False
    docs[0]['Mounts'].append(writer[1])
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_mount_unsafe'
    docs[0]['Mounts'].pop()
    docs[3]['Mounts'].pop()
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_mount_unsafe'


@pytest.mark.parametrize(
    ('field', 'bad'),
    [
        ('User', '0:1002'),
        ('User', '1000:1002'),
        ('User', '1001:0'),
        ('ReadOnlyRootfs', False),
        ('Privileged', True),
        ('CapAdd', ['NET_ADMIN']),
        ('CapDrop', []),
        ('SecurityOpt', []),
        ('SecurityOpt', ['no-new-privileges:true', 'seccomp:unconfined']),
    ],
)
def test_refuses_writer_with_an_unsafe_process_profile(field, bad):
    docs = configured_runtime()
    docs[-1]['WriterSecurity'][field] = bad
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_process_unsafe'


def test_writer_must_run_the_same_immutable_image_as_workspace():
    docs = configured_runtime()
    docs[-1]['ImageID'] = 'sha256:' + 'c' * 64
    assert check.review_project(PROJECT, docs)['status'] == 'publisher_image_mismatch'


def configured_runtime():
    web = [{'Destination': target, 'Type': 'bind', 'RW': False} for target in check.WEB_MOUNTS]
    writer = [
        {'Destination': target, 'Type': 'bind', 'RW': target == check.SOCKET}
        for target in check.WRITER_READ_ONLY | {check.SOCKET}
    ]
    return [
        service('workspace', mounts=web),
        service('secret-store'),
        service('automation-worker', image=PIN),
        service('native-inventory-publisher', mounts=writer),
    ]


def test_rejects_unrelated_or_ambiguous_targets():
    with pytest.raises(ValueError):
        check.review_project('kaori-app-cloud', [])
    doc = service('workspace')
    doc['Config']['Labels']['com.docker.compose.project'] = 'other'
    with pytest.raises(ValueError):
        check.review_project(PROJECT, [doc])
    with pytest.raises(ValueError):
        check.review_project(PROJECT, [service('workspace'), service('workspace')])


def test_installer_routes_enroll_to_the_existing_locked_action_only():
    cli = (ROOT / 'kaori').read_text()
    setup = (ROOT / 'scripts/setup/environment.sh').read_text()
    assert 'inventory-publisher-check)' in cli
    assert 'inventory-publisher-enroll|ssh-credential-enroll|ssh-credential-enroll-recovery)' in cli
    rejected = subprocess.run(
        ['bash', str(ROOT / 'kaori'), 'inventory-publisher-enroll', '--environment', 'development'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert rejected.returncode != 0
    assert 'unknown or not-yet-admitted command' in rejected.stderr
    assert '--native-inventory-publisher-enroll' in setup
    assert 'enrollment requires a pinned qualification bundle and exact existing UAT target' in setup
    assert 'inventory enrollment requires bundled PostgreSQL' in setup


def test_publisher_workspace_image_has_its_own_root_owned_source():
    """The isolated writer must not depend on the editor's writable checkout bind."""
    dockerfile = (ROOT / 'Dockerfile').read_text()
    stage_name = 'FROM development AS development-inventory-publisher'
    assert stage_name in dockerfile
    stage = dockerfile.split(stage_name, 1)[1].split('\nFROM ', 1)[0]
    assert 'COPY --chown=0:0 app/ /workspace/kaori/app/' in stage
    assert 'COPY --chown=0:0 scripts/ /workspace/kaori/scripts/' in stage
    assert 'USER vscode' in stage


@pytest.mark.parametrize('table', ['capsule_handoff_audit_batches', 'capsule_handoff_resource_consent_records'])
def test_local_grant_refresh_keeps_publisher_evidence_append_only(table):
    sql = (ROOT / 'scripts/devcontainer/grant_postgres_runtime.sql').read_text()
    assert f"to_regclass('public.{table}') IS NULL" in sql
    assert f'REVOKE ALL PRIVILEGES ON TABLE public.{table} FROM kaori_runtime;' in sql
    assert f'GRANT SELECT, INSERT ON TABLE public.{table} TO kaori_runtime;' in sql
    for forbidden in ('UPDATE', 'DELETE', 'TRUNCATE'):
        assert f"has_table_privilege('kaori_runtime', 'public.{table}', '{forbidden}')" in sql


def test_local_publisher_image_carries_the_release_schema_manifest():
    dockerfile = (ROOT / 'Dockerfile').read_text()
    stage = dockerfile.split('FROM development AS development-inventory-publisher', 1)[1].split('\nFROM ', 1)[0]
    assert 'COPY --chown=0:0 migrations/ /workspace/kaori/migrations/' in stage


def test_optional_publisher_overlay_pins_both_services_to_the_admitted_image():
    overlay = (ROOT / 'scripts/devcontainer/inventory-publisher.compose.yml').read_text()
    workspace, writer = overlay.split('  workspace:\n', 1)[1].split('  native-inventory-publisher:\n', 1)
    pinned = 'image: ${KAORI_LOCAL_INVENTORY_WRITER_IMAGE:?Required approved workspace image ID}'
    for service_config in (workspace, writer):
        assert pinned in service_config
        assert 'pull_policy: never' in service_config
    assert 'build: !reset null' in workspace


def test_publisher_image_includes_only_the_review_launcher_and_wsgi_entrypoint():
    dockerfile = (ROOT / 'Dockerfile').read_text()
    stage = dockerfile.split('FROM development AS development-inventory-publisher', 1)[1].split('\nFROM ', 1)[0]
    assert 'COPY --chown=0:0 run.py /workspace/kaori/run.py' in stage
    assert 'COPY --chown=0:0 .vscode/automation-review.py /workspace/kaori/.vscode/automation-review.py' in stage
    assert 'COPY --chown=0:0 .vscode/' not in stage.replace('.vscode/automation-review.py', '')
    ignore = (ROOT / '.dockerignore').read_text().splitlines()
    vscode_rules = [line for line in ignore if line.lstrip('!').startswith('.vscode')]
    assert vscode_rules == ['.vscode/*', '!.vscode/automation-review.py']


def test_immutable_publisher_workspace_carries_verified_login_stylesheet():
    dockerfile = (ROOT / 'Dockerfile').read_text()
    workspace = dockerfile.split('FROM development AS development-inventory-publisher', 1)[1].split('\nFROM ', 1)[0]
    assert 'COPY --from=frontend-build --chown=0:0 /build/app/static/css/output.css /workspace/kaori/app/static/css/output.css' in workspace
    assert '/app/static/css/output.css' in (ROOT / '.dockerignore').read_text().splitlines()


def test_publisher_runtime_transition_keeps_source_and_recovery_gates_before_workspace_mutation():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    transition = lifecycle.split('\n  inventory-publisher-workspace-switch)', 1)[1].split('\n  inventory-publisher-stage)', 1)[0]
    for precondition in (
        'require_publisher_stage_source',
        'publisher-workspace-image-check',
        'native-local-recovery-verified',
        'require_checkpoint_publisher_inactive',
        'verify_native_ready',
        'publisher_workspace_review_prerequisites',
        'confirm ',
        'publisher-web-switch.pending',
    ):
        assert transition.index(precondition) < transition.index('publisher-workspace-switch "$candidate"')
    assert 'verify_ready_publisher_workspace' in transition.split('publisher-workspace-switch "$candidate"', 1)[1]
    assert 'verified; no enrollment or publication' in transition
    assert 'native-inventory-publisher' not in transition
    helper = lifecycle.split('publisher_workspace_review_prerequisites() {', 1)[1].split(
        'get_pending_publisher_workspace()', 1)[0]
    assert 'publisher-web-review-material' in helper
    transport = (ROOT / 'scripts/devcontainer/portable_docker.py').read_text()
    verify = transport.split('def verify_protected_publisher_review_material(', 1)[1].split(
        'def prepare_publisher_review_material(', 1)[0]
    assert 'load_immutable_review_bundle' in verify
    assert 'volume-subpath=' in verify and 'readonly' in verify


def test_failed_cutover_only_clears_pending_when_original_workspace_is_still_healthy():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    switch = lifecycle.split('\n  inventory-publisher-workspace-switch)', 1)[1].split('\n  inventory-publisher-stage)', 1)[0]
    assert switch.index('publisher_workspace_identity') < switch.index('publisher-web-switch.pending')
    fail = switch.split('publisher-workspace-switch "$candidate" "$source_sha"', 1)[1].split(
        'verify_ready_publisher_workspace "$candidate"', 1
    )[0]
    assert 'publisher_original_workspace_intact "$before"' in fail
    assert fail.count('rm -- "$pending"') == 1
    assert 'workspace switch incomplete; retain pending receipt and inspect' in fail

    start = lifecycle.index('\npublisher_original_workspace_intact()')
    end = lifecycle.index('\nverify_ready_publisher_workspace()', start)
    checker = lifecycle[start:end]
    fixture = """
publisher_workspace_identity() { printf '%s\\n' "$fixture_identity"; }
compose=(fixture_tls)
fixture_tls() { if [[ "$healthy" = drifts ]]; then fixture_identity=replacement; return 0; fi; [[ "$healthy" = yes ]]; }
"""
    for observed, healthy, expected in (('original', 'yes', 0), ('replacement', 'yes', 1), ('original', 'no', 1), ('original', 'drifts', 1)):
        result = subprocess.run(
            ['bash', '-c', fixture + checker + '\nfixture_identity=$1; healthy=$2; publisher_original_workspace_intact original',
             'test', observed, healthy],
            check=False, capture_output=True, text=True,
        )
        assert result.returncode == expected, result.stderr


@pytest.mark.parametrize('observed,healthy,expected_start,success', [
    ('running', 'yes', False, True),
    ('exited', 'yes', True, True),
    ('exited', 'no', True, False),
    ('running', 'no', False, False),
    ('foreign', 'yes', False, False),
])
def test_reconcile_only_resumes_or_finalizes_the_recorded_workspace(
    tmp_path, observed, healthy, expected_start, success,
):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    start = lifecycle.index('\npublisher_resume_recorded_workspace()')
    end = lifecycle.index('\nverify_native_ready()', start)
    fixture = """
get_pending_publisher_workspace() {
  [[ "$fixture_status" != foreign ]] || return 1
  printf '%s %s\\n' "$fixture_id" "$fixture_status"
}
docker_local() {
  [[ "$#" = 2 && "$1" = start && "$2" = "$fixture_id" ]] || return 91
  printf 'start\\n' >> "$events"
}
verify_ready_publisher_workspace() { [[ "$healthy" = yes && "$1" = "$admitted_image" && "$2" = "$cert_sha" ]]; }
confirm() { printf 'confirm\\n' >> "$events"; }
finalize_publisher_workspace_receipt() { printf 'verified\\n' >> "$events"; }
"""
    events = tmp_path / 'events'
    candidate = 'sha256:' + '2' * 64
    cert = '3' * 64
    script = fixture + lifecycle[start:end] + """
fixture_status=$1; healthy=$2; events=$3; fixture_id=$4; admitted_image=$5; cert_sha=$6
publisher_reconcile_workspace "$admitted_image" "$cert_sha"
"""
    run = subprocess.run(
        ['bash', '-c', script, 'fixture', observed, healthy, str(events), 'a' * 64, candidate, cert],
        capture_output=True, text=True, check=False,
    )
    assert (run.returncode == 0) == success, run.stderr
    seen = events.read_text().splitlines() if events.exists() else []
    assert seen == (['confirm', 'start'] if expected_start else []) + (['verified'] if success else [])


def test_reconcile_operator_is_private_and_checks_existing_installation():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    case = lifecycle.split('\n  inventory-publisher-workspace-reconcile)', 1)[1].split('\n  inventory-publisher-stage)', 1)[0]
    assert 'require_publisher_stage_source' in case
    assert 'native-local-recovery-verified' in case
    assert 'require_checkpoint_publisher_inactive' in case
    assert 'verify_native_ready' in case
    assert 'publisher_reconcile_workspace "$candidate" "$fingerprint"' in case
    assert 'up -d' not in case


@pytest.mark.parametrize('outcome', ['first', 'interrupted_link', 'foreign', 'symlink'])
def test_reconciliation_does_not_rewrite_the_verified_switch_receipt(tmp_path, outcome):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    start = lifecycle.index('\nfinalize_publisher_workspace_receipt()')
    end = lifecycle.index('\npublisher_reconcile_workspace()', start)
    pending = tmp_path / 'publisher-web-switch.pending'
    verified = tmp_path / 'publisher-web-switch.verified'
    pending.write_text('fixture receipt\n')
    if outcome == 'interrupted_link':
        verified.hardlink_to(pending)
    elif outcome == 'foreign':
        verified.write_text('independent state\n')
    elif outcome == 'symlink':
        verified.symlink_to(pending)

    result = subprocess.run(
        ['bash', '-c', lifecycle[start:end] + '\nstate=$1; finalize_publisher_workspace_receipt', 'fixture', str(tmp_path)],
        capture_output=True, text=True, check=False,
    )
    if outcome in {'first', 'interrupted_link'}:
        assert result.returncode == 0, result.stderr
        assert not pending.exists() and verified.read_text() == 'fixture receipt\n'
    else:
        assert result.returncode != 0 and pending.exists()
        assert verified.read_text() == ('independent state\n' if outcome == 'foreign' else 'fixture receipt\n')


def test_host_reconcile_accepts_no_caller_supplied_image():
    import runpy

    args = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))['operator_args']
    options = args('/var/run/docker.sock', 'a' * 64, 'fixture-operator', 'publisher-web-reconcile')
    assert options[-1] == 'publisher-web-reconcile'
    assert '--interactive' in options and '--tty' in options
    with pytest.raises(RuntimeError):
        args('/var/run/docker.sock', 'a' * 64, 'fixture-operator', 'publisher-web-reconcile',
             workspace_image='sha256:' + 'b' * 64)


@pytest.mark.parametrize('subpath_matches', [True, False])
def test_reconcile_refuses_web_bundle_from_another_target(subpath_matches):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    start = lifecycle.index('\nget_pending_publisher_workspace()')
    end = lifecycle.index('\nverify_ready_publisher_workspace()', start)
    fixture = """
project=kaori-dev-fresh-vscode-aaaaaaaaaaaaaaaa
fixture_id=$(printf '%064d' 9)
digest=sha256:$(printf '%064d' 8)
docker_local() {
  case "$1" in
    ps) printf '%s\\n' "$fixture_id" ;;
    inspect)
      case "$3" in
        *State.Status*) printf '%s true 1000:1000 exited\\n' "$digest" ;;
        *HostConfig.Mounts*) printf '/run/kaori/local-review volume kaori-dev-native-portable-state-v1 true %s/publisher-web-review\\n' "$bundle_project" ;;
        *) printf '/run/kaori/local-review volume kaori-dev-native-portable-state-v1 false\\n' ;;
      esac ;;
    *) return 99 ;;
  esac
}
bundle_project=$project
[[ "$1" = yes ]] || bundle_project=kaori-dev-fresh-vscode-bbbbbbbbbbbbbbbb
"""
    result = subprocess.run(
        ['bash', '-c', fixture + lifecycle[start:end] + '\nget_pending_publisher_workspace "$digest"',
         'fixture', 'yes' if subpath_matches else 'no'],
        capture_output=True, text=True, check=False,
    )
    assert (result.returncode == 0) == subpath_matches, result.stderr


@pytest.mark.parametrize('current,expected_operations', [
    ('running', ['verify']),
    ('exited', ['confirm', 'start', 'verify']),
    ('foreign', []),
])
def test_verified_publisher_resume_never_recreates_or_updates_receipts(tmp_path, current, expected_operations):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    start = lifecycle.index('\npublisher_resume_recorded_workspace()')
    end = lifecycle.index('\npublisher_reconcile_workspace()', start)
    events = tmp_path / 'events'
    fixture = """
fixture_id=$(printf '%064d' 9)
get_pending_publisher_workspace() {
  [[ "$fixture_state" != foreign ]] || return 1
  printf '%s %s\\n' "$fixture_id" "$fixture_state"
}
docker_local() {
  [[ "$#" = 2 && "$1" = start && "$2" = "$fixture_id" ]] || return 92
  printf 'start\\n' >>"$events"
}
verify_ready_publisher_workspace() { printf 'verify\\n' >>"$events"; }
confirm() { printf 'confirm\\n' >>"$events"; }
finalize_publisher_workspace_receipt() { printf 'unexpected-write\\n' >>"$events"; }
"""
    run = subprocess.run(
        ['bash', '-c', fixture + lifecycle[start:end] +
         '\nfixture_state=$1; events=$2; publisher_resume_recorded_workspace image fingerprint',
         'fixture', current, str(events)],
        capture_output=True, text=True, check=False,
    )
    assert (run.returncode == 0) == (current != 'foreign'), run.stderr
    assert (events.read_text().splitlines() if events.exists() else []) == expected_operations


def test_verified_workspace_resume_requires_installer_admission_and_never_finalizes_pending():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    branch = lifecycle.split('\n  inventory-publisher-workspace-resume)', 1)[1].split(
        '\n  inventory-publisher-stage)', 1
    )[0]
    assert 'require_publisher_stage_source' in branch
    assert 'read_verified_publisher_workspace_receipt' in branch
    assert 'publisher-workspace-image-check' in branch
    assert 'verify_native_ready' in branch
    assert 'publisher_resume_recorded_workspace "$candidate" "$fingerprint"' in branch
    assert 'publisher_reconcile_workspace' not in branch
    assert 'up -d' not in branch


@pytest.mark.parametrize('defect', [
    None, 'pending', 'wrong_source', 'linked', 'extra_content',
    'signed', 'signed_missing', 'signed_changed',
])
def test_verified_resume_receipt_binds_source_and_refuses_pending_or_linked_state(tmp_path, defect):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    start = lifecycle.index('\nread_verified_publisher_workspace_receipt()')
    end = lifecycle.index('\nverify_native_ready()', start)
    receipt = tmp_path / 'publisher-web-switch.verified'
    installed, source = 'a' * 40, 'b' * 40
    cluster = 'a1aaae88-0a9c-49d8-95a3-a38b48f46762'
    image, fingerprint = 'sha256:' + 'c' * 64, 'd' * 64
    data = f"{installed} {'e' * 40 if defect == 'wrong_source' else source} {cluster} {image} {fingerprint}\n"
    if defect in {'signed', 'signed_missing', 'signed_changed'}:
        from hashlib import sha256

        decision = tmp_path / 'publisher-workspace-switch-decision.json'
        payload = b'previously verified decision'
        data = data.rstrip('\n') + ' signed-v1:' + sha256(payload).hexdigest() + '\n'
        if defect != 'signed_missing':
            decision.write_bytes(b'replacement bytes' if defect == 'signed_changed' else payload)
            decision.chmod(0o444)
    receipt.write_text(data + ('unexpected\n' if defect == 'extra_content' else ''))
    receipt.chmod(0o600)
    if defect == 'pending':
        (tmp_path / 'publisher-web-switch.pending').touch()
    elif defect == 'linked':
        (tmp_path / 'other-receipt').hardlink_to(receipt)
    fixture = """
stat() {
  if [[ "$2" = %u:%a:%h ]]; then
    printf '1000:%s\\n' "$(command stat -c %a:%h "$3")"
  else
    command stat "$@"
  fi
}
state=$1; installed_sha=$2; source_sha=$3; cluster_id=$4
read_verified_publisher_workspace_receipt || exit 1
printf '%s %s\\n' "$candidate" "$fingerprint"
"""
    observed = subprocess.run(
        ['bash', '-c', lifecycle[start:end] + fixture, 'fixture', str(tmp_path), installed, source, cluster],
        capture_output=True, text=True, check=False,
    )
    assert (observed.returncode == 0) == (defect in {None, 'signed'}), observed.stderr
    if defect in {None, 'signed'}:
        assert observed.stdout == f'{image} {fingerprint}\n'


def test_ordinary_devcontainer_reopen_stops_before_projecting_editor_runtime():
    native = (ROOT / '.devcontainer/initialize-native.sh').read_text()
    check = native.split('\ncheck_installed() {', 1)[1].split('\nif [[ ! -e "$state"', 1)[0]
    assert 'publisher-web-switch.pending' in check and '--reconcile-inventory-publisher-workspace' in check
    assert 'publisher-web-switch.verified' in check and '--resume-inventory-publisher-workspace' in check


@pytest.mark.parametrize('case', ['successor', 'missing-archive', 'archive-drift', 'archive-symlink', 'decision-drift'])
def test_signed_successor_preserves_predecessor_and_never_finalizes_conflicting_receipt(tmp_path, case):
    import hashlib
    import os

    if os.getuid() != 1000:
        pytest.skip('signed successor fixture requires actual installer UID')
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    helpers = lifecycle[lifecycle.index('\npublisher_successor_archive()'):lifecycle.index('\npublisher_original_workspace_intact()')]
    finalize = lifecycle[lifecycle.index('\nfinalize_publisher_workspace_receipt()'):lifecycle.index('\npublisher_resume_recorded_workspace()')]
    original = tmp_path / 'publisher-web-switch.verified'
    old_decision = tmp_path / 'publisher-workspace-switch-decision.json'
    old_decision.write_bytes(b'original signed packet')
    old_decision.chmod(0o444)
    old_digest = hashlib.sha256(old_decision.read_bytes()).hexdigest()
    old = f'{"a"*40} {"b"*40} 00000000-0000-0000-0000-000000000000 sha256:{"c"*64} {"d"*64} signed-v1:{old_digest}\n'
    original.write_text(old)
    original.chmod(0o600)
    next_decision = tmp_path / 'publisher-workspace-switch-next.json'
    next_decision.write_bytes(b'successor signed packet')
    next_decision.chmod(0o444)
    digest = hashlib.sha256(next_decision.read_bytes()).hexdigest()
    archive = tmp_path / f'publisher-web-switch.pre-{digest}.verified'
    new = f'{"a"*40} {"e"*40} 00000000-0000-0000-0000-000000000000 sha256:{"f"*64} {"d"*64} signed-v1:{digest}\n'
    pending = tmp_path / 'publisher-web-switch.pending'
    pinned = tmp_path / f'publisher-workspace-switch-decision.{digest}.json'
    script = r"""
set -eu -o pipefail
state=$1; digest=$2; case=$3
if [[ "$case" != missing-archive ]]; then
    publisher_successor_archive "$digest" "$state/publisher-workspace-switch-next.json"
fi
if [[ "$case" = archive-drift ]]; then
    printf 'changed\n' > "$state/publisher-web-switch.pre-$digest.verified"
elif [[ "$case" = archive-symlink ]]; then
    mv "$state/publisher-web-switch.pre-$digest.verified" "$state/elsewhere"
    ln -s "$state/elsewhere" "$state/publisher-web-switch.pre-$digest.verified"
fi
if [[ "$case" = decision-drift ]]; then
    chmod 600 "$state/publisher-workspace-switch-decision.$digest.json"
    printf 'changed\n' > "$state/publisher-workspace-switch-decision.$digest.json"
fi
finalize_publisher_workspace_receipt
"""
    pending.write_text(new)
    pending.chmod(0o600)
    result = subprocess.run(
        ['bash', '-c', helpers + finalize + script, 'fixture', str(tmp_path), digest, case],
        capture_output=True, text=True, check=False,
    )
    assert (result.returncode == 0) is (case == 'successor'), result.stderr
    assert old_decision.read_bytes() == b'original signed packet'
    if case == 'successor':
        assert archive.read_text() == old
        assert pinned.read_bytes() == next_decision.read_bytes()
        assert original.read_text() == new and not pending.exists()
    else:
        assert original.read_text() == old and pending.read_text() == new
