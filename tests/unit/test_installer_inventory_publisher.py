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
        'native-local-recovery-verified',
        'require_checkpoint_publisher_inactive',
        'verify_native_ready',
        'load_immutable_review_bundle',
        'confirm ',
        'publisher-web-switch.pending',
    ):
        assert transition.index(precondition) < transition.index('publisher-workspace-switch "$candidate"')
    assert 'verify_ready_publisher_workspace' in transition.split('publisher-workspace-switch "$candidate"', 1)[1]
    assert 'verified; no enrollment or publication' in transition
    assert 'native-inventory-publisher' not in transition
