from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from flask import Flask

from app.infrastructure_automation.source import (
    SOURCE_SHA,
    AutomationPilotDenied,
    normalize_facts,
    require_local_pilot_enabled,
    verify_localhost_source,
    verify_read_only_runner_stats,
)
from scripts.verify_celery_topology import (
    parse_celery_config,
    parse_worker_queues,
    validate,
    validate_automation_pilot,
    validate_development_activation,
)

ROOT = Path(__file__).resolve().parents[3]


def _app(environment: str) -> Flask:
    app = Flask(__name__)
    app.config['APP_ENV'] = environment
    return app


def test_disabled_without_explicit_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED', raising=False)
    with _app('development').app_context(), pytest.raises(AutomationPilotDenied, match='disabled'):
        require_local_pilot_enabled()


def test_production_rejected_even_if_flag_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED', 'true')
    with _app('production').app_context(), pytest.raises(AutomationPilotDenied, match='non-production'):
        require_local_pilot_enabled()


def test_unapproved_source_denied_before_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED', 'true')
    with _app('development').app_context(), pytest.raises(AutomationPilotDenied, match='approved pilot SHA'):
        verify_localhost_source('/does/not/exist', '0' * 40)


def test_result_redaction_drops_unapproved_sensitive_facts() -> None:
    result = normalize_facts(
        [
            {
                'event': 'runner_on_ok',
                'event_data': {
                    'task_action': 'ansible.builtin.setup',
                    'res': {
                        'ansible_facts': {
                            'ansible_distribution': 'OracleLinux',
                            'ansible_kernel': '5.15.0',
                            'ansible_env': {'PASSWORD': 'not-for-evidence'},
                            'ansible_password': 'secret',
                        }
                    },
                },
            }
        ]
    )
    assert result == {'ansible_distribution': 'OracleLinux', 'ansible_kernel': '5.15.0'}


def test_runner_ok_without_facts_is_not_verified() -> None:
    with pytest.raises(AutomationPilotDenied, match='Required source-backed'):
        normalize_facts([{'event': 'runner_on_ok', 'event_data': {'task_action': 'shell'}}])


def test_source_revision_is_immutable_sha() -> None:
    assert SOURCE_SHA == 'aa5ae076e0cd5e6a2cc4d236608cb470012a7ab2'
    workflow = (ROOT / '.github/workflows/ansible-worker-preflight.yml').read_text(encoding='utf-8')
    assert f'ref: {SOURCE_SHA}' in workflow
    assert f'--source-sha {SOURCE_SHA}' in workflow
    assert 'a182ddd04b353497021b3a089d3289128e999f78' not in workflow
    requirements = (ROOT / 'requirements/automation-worker.txt').read_text(encoding='utf-8')
    assert 'ansible-core==2.19.15' in requirements.splitlines()
    assert 'ansible-runner==2.4.3' in requirements.splitlines()


def test_previous_vulnerable_pilot_source_is_no_longer_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('KAORI_AUTOMATION_LOCALHOST_PILOT_ENABLED', 'true')
    with _app('development').app_context(), pytest.raises(AutomationPilotDenied, match='approved pilot SHA'):
        verify_localhost_source('/does/not/exist', 'a182ddd04b353497021b3a089d3289128e999f78')


@pytest.mark.parametrize(
    'stats',
    [
        None,
        {},
        {'ok': {'localhost': 1}},
        {'changed': {}, 'ok': {'worker-01': 1}},
        {'changed': {'localhost': 1}, 'ok': {'localhost': 1}},
        {'changed': {'localhost': 0}, 'ok': {'localhost': 1, 'other': 1}},
        {'changed': {}, 'ok': {'localhost': 1}, 'failures': {'localhost': 1}},
        {'changed': {}, 'ok': {'localhost': 1}, 'dark': {'localhost': 1}},
    ],
)
def test_runner_stats_reject_unsafe_or_unproven_execution(stats: object) -> None:
    with pytest.raises(AutomationPilotDenied):
        verify_read_only_runner_stats(stats)


@pytest.mark.parametrize('changed', ({}, {'localhost': 0}))
def test_runner_stats_accept_successful_unchanged_localhost(changed: dict[str, int]) -> None:
    verify_read_only_runner_stats({'changed': changed, 'ok': {'localhost': 1}, 'failures': {}, 'dark': {}})


def _pilot_topology() -> dict[str, Any]:
    config_path = ROOT / 'app' / 'config' / 'default.py'
    production = ROOT / 'compose.production.yml'
    development = ROOT / '.devcontainer' / 'compose.devcontainer.yml'
    _, routes = parse_celery_config(config_path)
    return {
        'routes': routes,
        'dockerfile': (ROOT / 'Dockerfile').read_text(encoding='utf-8'),
        'config_source': config_path.read_text(encoding='utf-8'),
        'default_compose_source': production.read_text(encoding='utf-8')
        + '\n'
        + development.read_text(encoding='utf-8'),
        'default_worker_queues': parse_worker_queues(production) | parse_worker_queues(development),
    }


def test_automation_celery_topology_is_closed_without_default_worker_activation() -> None:
    assert validate(ROOT) == []
    assert validate_automation_pilot(**_pilot_topology()) == []


@pytest.mark.parametrize(
    ('old', 'new'),
    [
        ('FROM automation-worker-build AS automation-worker\n', 'FROM automation-worker-build AS missing-worker\n'),
        ('--queues=automation', '--queues=automation,inventory'),
        ('--concurrency=1', '--concurrency=2'),
        ('--prefetch-multiplier=1', '--prefetch-multiplier=2'),
        ('--hostname=automation@%h', '--hostname=inventory@%h'),
        ('USER kaori\nCMD ["celery"', 'USER root\nCMD ["celery"'),
        ('FROM base AS production', 'FROM automation-worker-build AS production'),
        ('FROM base AS production', 'FROM automation-worker AS production'),
        ('COPY requirements/automation-worker.txt /tmp/requirements/automation-worker.txt', '# missing manifest'),
    ],
)
def test_automation_topology_rejects_missing_or_drifted_isolated_worker(old: str, new: str) -> None:
    topology = _pilot_topology()
    assert old in topology['dockerfile']
    topology['dockerfile'] = topology['dockerfile'].replace(old, new, 1)
    assert validate_automation_pilot(**topology)


@pytest.mark.parametrize(
    'route_change',
    [
        {'app.infrastructure_automation.tasks.collect_localhost_facts': 'inventory'},
        {'app.infrastructure_automation.tasks.materialize_kubespray_plan_review': 'default'},
        {'app.kubernetes.cluster.tasks.sync_all_clusters': 'automation'},
    ],
)
def test_automation_topology_rejects_wrong_or_unrelated_task_routes(route_change: dict[str, str]) -> None:
    topology = _pilot_topology()
    topology['routes'].update(route_change)
    assert validate_automation_pilot(**topology)


def test_automation_topology_rejects_default_worker_and_beat_activation() -> None:
    topology = _pilot_topology()
    topology['default_worker_queues'].add('automation')
    assert validate_automation_pilot(**topology)

    topology = _pilot_topology()
    topology['default_compose_source'] += '\n  automation-worker:\n'
    assert validate_automation_pilot(**topology)

    topology = _pilot_topology()
    topology['config_source'] += (
        "\nunsafe_schedule = {'task': 'app.infrastructure_automation.tasks.collect_localhost_facts'}\n"
    )
    assert validate_automation_pilot(**topology)


def test_ordinary_celery_queues_still_require_both_default_consumers(monkeypatch: pytest.MonkeyPatch) -> None:
    def without_ordinary_worker(path: Path) -> set[str]:
        return parse_worker_queues(path) - {'reports'}

    monkeypatch.setattr('scripts.verify_celery_topology.parse_worker_queues', without_ordinary_worker)
    errors = validate(ROOT)
    assert 'Celery routed queue has no production worker: reports' in errors
    assert 'Celery routed queue has no Dev Container worker: reports' in errors


def test_archive_apply_route_matches_candidate_verification():
    _, routes = parse_celery_config(ROOT / 'app/config/default.py')
    prefix = 'app.platform_operations.data_lifecycle.retention.tasks.'
    assert routes[prefix + 'apply_archive_storage'] == routes[prefix + 'verify_archive_storage_candidate']


@pytest.mark.parametrize('drift', ['editor-workers', 'missing-worker', 'automation-worker', 'early-beat'])
def test_portable_development_activation_rejects_topology_drift(drift):
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text(encoding='utf-8')
    services = {
        'inventory-worker',
        'registry-security-worker',
        'maintenance-worker',
        'runtime-worker',
        'validation-worker',
        'analytics-worker',
        'reports-worker',
        'forecasting-worker',
        'resolver-execution-worker',
        'resolver-maintenance-worker',
        'beat',
    }
    run_services = ['workspace']
    assert validate_development_activation(run_services, lifecycle, services) == []
    if drift == 'editor-workers':
        run_services.append('reports-worker')
    elif drift == 'missing-worker':
        lifecycle = lifecycle.replace('workers=(inventory-worker ', 'workers=(', 1)
    elif drift == 'automation-worker':
        lifecycle = lifecycle.replace('workers=(inventory-worker ', 'workers=(automation-worker inventory-worker ', 1)
    else:
        lifecycle = lifecycle.replace(
            '      verify_worker_replies\n      "${compose[@]}" up -d --no-deps --no-recreate beat',
            '      "${compose[@]}" up -d --no-deps --no-recreate beat\n      verify_worker_replies',
            1,
        )
    assert validate_development_activation(run_services, lifecycle, services)


def test_worker_artifact_candidate_is_read_only_and_distinguishes_digest_authority() -> None:
    workflow = (ROOT / '.github/workflows/ansible-worker-preflight.yml').read_text(encoding='utf-8')
    artifact_job = workflow.split('  automation-worker-image:', 1)[1].split('  publish-worker-image:', 1)[0]
    read_only_workflow = workflow.split('  publish-worker-image:', 1)[0] + workflow.split('  native-linux-facts:', 1)[1]
    assert '      - kaori/issue-6394-worker-artifact-qualification' in workflow
    assert 'permissions:\n  contents: read' in workflow
    assert 'packages: write' not in read_only_workflow
    assert 'id-token: write' not in read_only_workflow
    assert 'docker push' not in read_only_workflow
    assert 'ref: 63db48309cbb6d261c27cf54f60bfe885a21f770' in artifact_job
    assert 'org.opencontainers.image.revision=$GITHUB_SHA' in artifact_job
    assert 'docker save "$image" | gzip -n > worker-image.tar.gz' in artifact_job
    assert 'sha256sum worker-image.tar.gz worker-sbom.spdx.json' in artifact_job
    assert '--severity HIGH,CRITICAL --scanners vuln' in artifact_job
    assert '--format spdx-json' in artifact_job
    assert 'registry_manifest_digest:null' in artifact_job
    assert '      - requirements/kubespray-apply-worker.txt' in workflow
    assert "assert version('ansible') == '12.3.0'" in artifact_job
    assert 'ansible_distribution:"12.3.0"' in artifact_job
    assert 'docker run --rm --network none --entrypoint python kaori-automation-worker:preflight' in artifact_job
    for flag in (
        'publication_authorized',
        'runtime_activation_authorized',
        'execution_authorized',
        'mutation_authorized',
    ):
        assert f'{flag}:false' in artifact_job
    assert 'retention-days: 3' in artifact_job
    assert artifact_job.index('Qualify actual missing-root denial') < artifact_job.index(
        'Upload bounded worker artifact'
    )


def test_bundled_worker_draft_scan_does_not_upload_or_publish() -> None:
    workflow = (ROOT / '.github/workflows/ansible-worker-preflight.yml').read_text(encoding='utf-8')
    ref = 'refs/heads/kaori/issue-6394-bundled-worker-review'
    assert '      - kaori/issue-6394-bundled-worker-review' in workflow
    scan = workflow.split('      - name: Scan qualified worker image and generate SPDX SBOM', 1)[1]
    scan, remaining = scan.split('      - name: Retain exact tested worker image', 1)
    assert ref in scan and '--format spdx-json' in scan and '--exit-code 10' in scan
    assert 'SPDX SBOM SHA-256:' in scan
    upload = remaining.split('  publish-worker-image:', 1)[0]
    assert ref not in upload
    assert upload.count("github.ref == 'refs/heads/kaori/issue-6394-worker-artifact-qualification'") == 2


def test_worker_publisher_is_separately_gated_on_the_official_build_branch() -> None:
    workflow = (ROOT / '.github/workflows/ansible-worker-preflight.yml').read_text(encoding='utf-8')
    job = workflow.split('  publish-worker-image:', 1)[1].split('  native-linux-facts:', 1)[0]
    assert "github.repository == 'OXY7O/KAORI'" in job
    assert "github.event_name == 'push'" in job
    assert "github.ref == 'refs/heads/kaori/worker-image-build'" in job
    assert "contains(github.event.head_commit.message, '[request-worker-publish]')" in job
    assert 'needs: automation-worker-image' in job
    assert 'environment: worker-public-publish' in job
    assert 'WORKER_PACKAGE: ghcr.io/oxy7o/kaori-automation-worker' in job
    assert job.index('Scan qualified worker image') < job.index('docker push')
    assert job.index('docker push') < job.index('Verify signature and both attestations')
    assert 'actions/upload-artifact' not in job
