"""Candidate delivery boundary contracts; no real provider calls."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_candidate_is_operator_only_and_has_no_writer():
    path = ROOT / 'deploy/server/secret-store/compose.report-candidate.yml'
    service = yaml.safe_load(path.read_text())['services']['native-report-candidate']
    assert service['profiles'] == ['operator-bootstrap']
    assert service['environment']['REPORT_S3_CREDENTIAL_SOURCE'] == 'openbao'
    assert service['environment']['KAORI_REPORT_NATIVE_CANDIDATE'] == 'true'
    assert service['read_only'] is True
    assert all(m['read_only'] for m in service['volumes'])
    assert all(m['bind']['create_host_path'] is False for m in service['volumes'])
    assert len(service['volumes']) == 7
    assert 'verify-candidate' in service['command']
    assert 'compose.report-candidate.yml' not in (ROOT / 'deploy/server/native-preflight.sh').read_text()


def test_candidate_does_not_publish_active_readiness():
    command = (ROOT / 'app/commands/report_credentials.py').read_text()
    assert 'verify_active_report_storage(publish_readiness=False)' in command
    source = (ROOT / 'app/reports/storage/service.py').read_text()
    assert 'publish_readiness: bool = True' in source
    assert source.count('if publish_readiness:') >= 2


def test_private_ca_overlay_is_candidate_only():
    path = ROOT / 'deploy/server/secret-store/compose.report-candidate-ca.yml'
    services = yaml.safe_load(path.read_text())['services']
    assert set(services) == {'native-report-candidate'}
    service = services['native-report-candidate']
    assert service['environment'] == {'AWS_CA_BUNDLE': '/run/kaori/report-s3/ca.crt'}
    (mount,) = service['volumes']
    assert mount['target'] == '/run/kaori/report-s3/ca.crt'
    assert mount['read_only'] is True
    assert mount['bind']['create_host_path'] is False
    assert path.name not in (ROOT / 'deploy/server/native-preflight.sh').read_text()


def test_publisher_is_independent_and_not_part_of_normal_runtime():
    services = yaml.safe_load((ROOT / 'deploy/server/secret-store/compose.report-candidate.yml').read_text())[
        'services'
    ]
    publisher = services['native-report-publisher']
    assert publisher['profiles'] == ['report-publication']
    assert 'env_file' not in publisher
    assert publisher['entrypoint'][-1] == 'scripts.report_native_publication'
    assert len(publisher['volumes']) == 2
    assert all(m['read_only'] and not m['bind']['create_host_path'] for m in publisher['volumes'])
    assert 'report-publication-identity' not in (ROOT / 'deploy/server/compose.native-startup.yml').read_text()


def test_active_overlay_mounts_only_admitted_consumer_identities():
    services = yaml.safe_load((ROOT / 'deploy/server/secret-store/compose.report-active.yml').read_text())['services']
    assert set(services) == {'web', 'maintenance-worker', 'reports-worker'}
    for name, service in services.items():
        assert service['environment']['KAORI_REPORT_NATIVE_CONSUMER'] == name
        mounts = {mount['target']: mount for mount in service['volumes']}
        assert mounts['/run/kaori/report-openbao/secret-id']['source'].endswith('/' + name + '.secret-id')
        assert all(mount['read_only'] and not mount['bind']['create_host_path'] for mount in mounts.values())
        assert len(mounts) == 3


def test_archive_candidate_and_publisher_are_not_normal_runtime_services():
    services = yaml.safe_load((ROOT / 'deploy/server/secret-store/compose.archive-candidate.yml').read_text())[
        'services'
    ]
    assert set(services) == {'native-archive-candidate', 'native-archive-publisher'}
    candidate = services['native-archive-candidate']
    assert candidate['environment']['KAORI_ARCHIVE_NATIVE_CANDIDATE'] == 'true'
    assert candidate['environment']['ARCHIVE_STORAGE_BACKEND'] == 's3'
    assert candidate['environment']['ARCHIVE_OPENBAO_SECRET_ID_FILE'] == '/run/kaori/archive-openbao/secret-id'
    assert all(m['read_only'] for m in candidate['volumes'])
    assert 'env_file' not in services['native-archive-publisher']
    assert 'compose.archive-candidate.yml' not in (ROOT / 'deploy/server/native-preflight.sh').read_text()


def test_archive_active_overlay_mounts_only_archive_reader_consumers():
    services = yaml.safe_load((ROOT / 'deploy/server/secret-store/compose.archive-active.yml').read_text())['services']
    assert set(services) == {'web', 'maintenance-worker'}
    for name, service in services.items():
        assert service['environment']['KAORI_ARCHIVE_NATIVE_CONSUMER'] == name
        mounts = {mount['target']: mount for mount in service['volumes']}
        assert mounts['/run/kaori/archive-openbao/secret-id']['source'].endswith('/' + name + '.secret-id')
        assert all(mount['read_only'] and not mount['bind']['create_host_path'] for mount in mounts.values())
        assert len(mounts) == 3
