"""Synthetic settings allowlist and source contracts."""

import hashlib
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    'report_candidate_settings', ROOT / 'deploy/server/report-candidate-settings.py'
)
assert spec and spec.loader
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)
VALID = (
    'REPORT_OPENBAO_PROVIDER_ID=1\nREPORT_OPENBAO_VERSION=1\nREPORT_OPENBAO_ROLE_ID=role-id\n'
    'REPORT_S3_BUCKET=test-reports\nREPORT_S3_REGION=us-east-1\nREPORT_S3_ENDPOINT_URL=https://s3.internal\n'
    'REPORT_S3_PREFIX=kaori/reports\nREPORT_S3_FORCE_PATH_STYLE=true\nARCHIVE_S3_BUCKET=\n'
)


def test_accepts_exact_nonsecret_profile():
    assert parser.parse_candidate(VALID)['REPORT_OPENBAO_VERSION'] == '1'


@pytest.mark.parametrize(
    'value',
    [
        VALID + 'SECRET_KEY=bad\n',
        VALID + 'REPORT_OPENBAO_VERSION=1\n',
        VALID.replace('https://', 'http://'),
        VALID.replace('kaori/reports', 'kaori/../reports'),
        VALID.replace('ARCHIVE_S3_BUCKET=', 'ARCHIVE_S3_BUCKET=archive'),
        VALID.replace('role-id', '${TOKEN}'),
        VALID.replace('VERSION=1', 'VERSION=2'),
        VALID + 'REPORT_S3_CA_MODE=insecure\n',
        VALID.replace('https://s3.internal', '') + 'REPORT_S3_CA_MODE=private-ca\n',
    ],
)
def test_rejects_unqualified_input(value):
    with pytest.raises(ValueError):
        parser.parse_candidate(value)


def test_receipt_after_actual_candidate_probe():
    source = (ROOT / 'deploy/server/native-report-candidate.sh').read_text()
    assert source.index('require_qualified') < source.index('run --rm')
    assert source.index('run --rm') < source.index('record "$KAORI_STATE_DIR/report-candidate-verified"')
    assert 'sha256sum "$reader"' not in source
    assert 'Local remains active' in source


def test_explicit_private_ca_is_required_and_system_rejects_stray_file(tmp_path):
    path = tmp_path / 's3-ca.crt'
    system = parser.parse_candidate(VALID)
    private = parser.parse_candidate(VALID + 'REPORT_S3_CA_MODE=private-ca\n')
    assert parser.trust_identity(system, path) == 'system'
    with pytest.raises(OSError):
        parser.trust_identity(private, path)
    path.write_text('not a certificate')
    path.chmod(0o644)
    with pytest.raises(ValueError):
        parser.trust_identity(system, path)
    with pytest.raises(ValueError):
        parser.trust_identity(private, path)


def test_trust_bound_to_both_candidate_receipts():
    source = (ROOT / 'deploy/server/native-report-candidate.sh').read_text()
    assert '"$settings" "$s3_ca"' in source
    assert 'before="$binding $cluster $selectors $candidate_hash $generation"' in source
    assert source.count('  report_candidate_compose_trust\n') == 2
    assert source.count('  report_candidate_context\n') == 7


def test_public_ca_bundle_identity_and_rejection():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Synthetic Report CA')])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    identity = parser.ca_bundle_identity(pem)
    assert identity == 'private-ca:' + hashlib.sha256(pem).hexdigest()
    assert parser.ca_bundle_identity(pem + b'\n') != identity
    with pytest.raises(ValueError):
        parser.ca_bundle_identity(pem + b'-----BEGIN PRIVATE KEY-----\ninvalid\n-----END PRIVATE KEY-----\n')


def test_active_profile_binds_independent_public_keys_and_exact_version(tmp_path):
    for name in parser.CONSUMERS:
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        path = tmp_path / (name + '.secret-id')
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        path.chmod(0o600)
    import os

    local = 'REPORT_STORAGE_BACKEND=local\nARCHIVE_STORAGE_BACKEND=local\nARCHIVE_S3_BUCKET=\n'
    candidate = parser.parse_candidate(VALID.replace('role-id', 'kaori-report-reader-jwt'))
    cluster = '12345678-1234-4234-9234-123456789abc'
    active = parser.build_active_profile(local, candidate, cluster, tmp_path, os.geteuid())
    authority = parser.active_authority(active, tmp_path, tmp_path / 's3-ca.crt', os.geteuid())
    assert authority['cluster_id'] == cluster
    assert len(set(authority['readers'].values())) == 3
    assert 'PRIVATE KEY' not in active
    with pytest.raises(ValueError):
        parser.active_authority(
            active.replace('VERSION=1', 'VERSION=2'), tmp_path, tmp_path / 's3-ca.crt', os.geteuid()
        )
    (tmp_path / 'reports-worker.secret-id').write_bytes((tmp_path / 'web.secret-id').read_bytes())
    with pytest.raises(ValueError):
        parser.active_authority(active, tmp_path, tmp_path / 's3-ca.crt', os.geteuid())


def test_archive_candidate_requires_independent_exact_jwt_settings():
    raw = (
        VALID.replace('ARCHIVE_S3_BUCKET=\n', '')
        .replace('REPORT_', 'ARCHIVE_')
        .replace('role-id', 'kaori-archive-reader-jwt')
    )
    assert parser.parse_archive_candidate(raw)['ARCHIVE_OPENBAO_VERSION'] == '1'
    with pytest.raises(ValueError):
        parser.parse_archive_candidate(raw.replace('kaori-archive-reader-jwt', 'kaori-report-reader-jwt'))
    with pytest.raises(ValueError):
        parser.parse_archive_candidate(raw.replace('https://s3.internal', ''))
    with pytest.raises(ValueError):
        parser.parse_archive_candidate(raw + 'REPORT_S3_BUCKET=other\n')


def test_archive_activation_keeps_existing_report_authority(tmp_path):
    import os

    report = tmp_path / 'report'
    archive = tmp_path / 'archive'
    for directory, consumers in ((report, parser.CONSUMERS), (archive, parser.ARCHIVE_CONSUMERS)):
        directory.mkdir()
        for name in consumers:
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            path = directory / (name + '.secret-id')
            path.write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
            )
            path.chmod(0o600)
    cluster = '12345678-1234-4234-9234-123456789abc'
    raw = 'REPORT_STORAGE_BACKEND=local\nARCHIVE_STORAGE_BACKEND=local\nARCHIVE_S3_BUCKET=\n'
    report_settings = parser.parse_candidate(VALID.replace('role-id', 'kaori-report-reader-jwt'))
    report_profile = parser.build_active_profile(raw, report_settings, cluster, report, os.geteuid())
    old = parser.active_authority(report_profile, report, report / 's3-ca.crt', os.geteuid())
    archive_settings = parser.parse_archive_candidate(
        VALID.replace('ARCHIVE_S3_BUCKET=\n', '')
        .replace('REPORT_', 'ARCHIVE_')
        .replace('role-id', 'kaori-archive-reader-jwt')
        .replace('test-reports', 'test-archives')
    )
    active = parser.build_archive_active_profile(report_profile, archive_settings, cluster, archive, os.geteuid())
    assert parser.active_authority(active, report, report / 's3-ca.crt', os.geteuid()) == old
    authority = parser.archive_active_authority(active, archive, archive / 's3-ca.crt', os.geteuid())
    assert authority['cluster_id'] == cluster
    assert len(authority['readers']) == 2
    with pytest.raises(ValueError):
        parser.archive_active_authority(
            active.replace('test-archives', 'test-reports'), archive, archive / 's3-ca.crt', os.geteuid()
        )
    (archive / 'web.secret-id').write_bytes((report / 'web.secret-id').read_bytes())
    with pytest.raises(ValueError):
        parser.archive_active_authority(active, archive, archive / 's3-ca.crt', os.geteuid())


DATABASE_LOCAL = (
    'REPORT_STORAGE_BACKEND=local\nARCHIVE_STORAGE_BACKEND=local\nARCHIVE_S3_BUCKET=\n'
    'REPORT_S3_BUCKET=test-reports\nREPORT_S3_REGION=us-east-1\n'
    'REPORT_S3_ENDPOINT_URL=https://s3.internal\nREPORT_S3_PREFIX=kaori/reports\n'
    'REPORT_S3_FORCE_PATH_STYLE=true\nREPORT_LOCAL_STORAGE_DIR=instance\n'
    'REPORT_RETENTION_DAYS=90\n'
)
DATABASE_REVISION = 'a' * 32


def test_database_stage_retains_exact_target_and_local_reader():
    forward, retained = parser.stage_database_profiles(DATABASE_LOCAL, DATABASE_REVISION)
    baseline = parser.app_assignments(DATABASE_LOCAL)
    for raw, backend in ((forward, 's3'), (retained, 'local')):
        assert parser.app_assignments(raw) == {
            **baseline,
            'REPORT_STORAGE_BACKEND': backend,
            'REPORT_S3_CREDENTIAL_SOURCE': 'database',
            'REPORT_S3_DATABASE_REVISION': DATABASE_REVISION,
        }


@pytest.mark.parametrize(
    'raw',
    [
        DATABASE_LOCAL.replace('ARCHIVE_S3_BUCKET=\n', ''),
        DATABASE_LOCAL.replace('ARCHIVE_S3_BUCKET=', 'ARCHIVE_S3_BUCKET=archive'),
        DATABASE_LOCAL.replace('ARCHIVE_STORAGE_BACKEND=local', 'ARCHIVE_STORAGE_BACKEND=s3'),
        DATABASE_LOCAL.replace('REPORT_STORAGE_BACKEND=local', 'REPORT_STORAGE_BACKEND=s3'),
        DATABASE_LOCAL + 'REPORT_S3_ACCESS_KEY_ID=synthetic\n',
        DATABASE_LOCAL + 'ARCHIVE_S3_SECRET_ACCESS_KEY=synthetic\n',
        DATABASE_LOCAL + 'REPORT_S3_CA_BUNDLE=/private/ca.crt\n',
        DATABASE_LOCAL + 'AWS_CA_BUNDLE=/private/ca.crt\n',
        DATABASE_LOCAL + 'KAORI_REPORT_NATIVE_ACTIVE=false\n',
        DATABASE_LOCAL + 'ARCHIVE_OPENBAO_VERSION=1\n',
        DATABASE_LOCAL + 'REPORT_S3_CREDENTIAL_SOURCE=openbao\n',
        DATABASE_LOCAL + 'REPORT_S3_DATABASE_REVISION=' + DATABASE_REVISION + '\n',
        DATABASE_LOCAL + 'ARCHIVE_S3_CREDENTIAL_SOURCE=database\n',
        DATABASE_LOCAL.replace('https://', 'http://'),
        DATABASE_LOCAL.replace('s3.internal', 's3.internal:99999'),
        DATABASE_LOCAL.replace('kaori/reports', 'kaori/../reports'),
        DATABASE_LOCAL.replace('REPORT_S3_FORCE_PATH_STYLE=true', 'REPORT_S3_FORCE_PATH_STYLE=yes'),
        DATABASE_LOCAL.replace('test-reports', '${BUCKET}'),
        DATABASE_LOCAL + 'REPORT_STORAGE_BACKEND=local\n',
    ],
)
def test_database_stage_rejects_unqualified_source(raw):
    with pytest.raises(ValueError):
        parser.stage_database_profiles(raw, DATABASE_REVISION)


def test_database_stage_rejects_invalid_revision():
    with pytest.raises(ValueError):
        parser.stage_database_profiles(DATABASE_LOCAL, 'latest')


def test_database_stage_never_overwrites_existing_destination(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    source = tmp_path / 'source.env'
    source.write_text(DATABASE_LOCAL)
    stage = tmp_path / 'stage'
    stage.mkdir(mode=0o700)
    (stage / 's3-write.env').write_text('existing')
    monkeypatch.setattr(parser, '_private_profile', Mock(return_value=DATABASE_LOCAL))
    original_stat = Path.stat

    def stat_with_owner(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path == tmp_path:
            return SimpleNamespace(st_uid=0, st_mode=result.st_mode)
        return result

    tmp_path.chmod(0o700)
    monkeypatch.setattr(Path, 'stat', stat_with_owner)
    with pytest.raises(FileExistsError):
        parser.write_database_stage(source, DATABASE_REVISION, stage)
    assert (stage / 's3-write.env').read_text() == 'existing'
    assert source.read_text() == DATABASE_LOCAL


def test_database_stage_private_file_custody(tmp_path):
    import os
    import stat

    if os.geteuid() != 0:
        pytest.skip('Actual root-owned host profile custody requires root')
    tmp_path.chmod(0o700)
    source = tmp_path / 'source.env'
    source.write_text(DATABASE_LOCAL)
    source.chmod(0o600)
    stage = tmp_path / 'stage'
    parser.write_database_stage(source, DATABASE_REVISION, stage)
    assert stat.S_IMODE(stage.stat().st_mode) == 0o700
    assert {path.name for path in stage.iterdir()} == {'s3-write.env', 'local-write-retain-s3.env'}
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in stage.iterdir())
    assert source.read_text() == DATABASE_LOCAL
    with pytest.raises(FileExistsError):
        parser.write_database_stage(source, DATABASE_REVISION, stage)
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        parser.write_database_stage(source, DATABASE_REVISION, tmp_path / 'unsafe')
    assert not (tmp_path / 'unsafe').exists()


@pytest.mark.parametrize('change', ['none', 'revision', 'forward', 'retained', 'extra', 'mode', 'symlink', 'original'])
def test_database_stage_revalidation_requires_exact_private_pair(tmp_path, change):
    import os

    if os.geteuid() != 0:
        pytest.skip('Actual protected host file custody requires root')
    tmp_path.chmod(0o700)
    source = tmp_path / 'source.env'
    source.write_text(DATABASE_LOCAL)
    source.chmod(0o600)
    stage = tmp_path / 'stage'
    parser.write_database_stage(source, DATABASE_REVISION, stage)
    revision = DATABASE_REVISION
    if change == 'revision':
        revision = 'b' * 32
    elif change in {'forward', 'retained'}:
        target = stage / ('s3-write.env' if change == 'forward' else 'local-write-retain-s3.env')
        target.write_text(target.read_text().replace('test-reports', 'other-reports'))
    elif change == 'extra':
        (stage / 'extra.env').write_text('synthetic')
    elif change == 'mode':
        (stage / 's3-write.env').chmod(0o644)
    elif change == 'symlink':
        target = stage / 's3-write.env'
        target.unlink()
        target.symlink_to(source)
    elif change == 'original':
        source.write_text(DATABASE_LOCAL.replace('REPORT_RETENTION_DAYS=90', 'REPORT_RETENTION_DAYS=30'))
    if change == 'none':
        parser.verify_database_stage(source, revision, stage)
    else:
        with pytest.raises((ValueError, OSError)):
            parser.verify_database_stage(source, revision, stage)
