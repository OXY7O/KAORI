"""Committed candidate authority remains separate from active runtime selection."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from flask import Flask
from sqlalchemy import create_engine, text

from app.artifact_storage import database_cutover as cutover


@pytest.fixture
def bound_candidate(monkeypatch):
    app = Flask(__name__)
    for domain in ('REPORT', 'ARCHIVE'):
        for suffix in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE', 'CA_BUNDLE'):
            monkeypatch.delenv(f'{domain}_S3_{suffix}', raising=False)
    monkeypatch.delenv('AWS_CA_BUNDLE', raising=False)
    row = SimpleNamespace(
        revision='a' * 32,
        endpoint_url='https://storage.example.invalid',
        bucket='report-bucket',
        region='us-east-1',
        prefix='reports',
        force_path_style=True,
        approved_target_digest=None,
        approved_ca_bundle=None,
        verified_target_digest=None,
    )
    session = Mock()
    session.execute.return_value.all.return_value = []
    monkeypatch.setattr(
        cutover,
        'db',
        SimpleNamespace(
            session=session,
            engine=SimpleNamespace(
                dialect=SimpleNamespace(name='postgresql'),
            ),
        ),
    )
    monkeypatch.setattr(cutover, 'latest_candidate', Mock(return_value=row))
    return app, row, session


def test_commit_exact_destination_then_verify_without_destination_env(bound_candidate):
    app, row, session = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET=row.bucket,
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX=row.prefix,
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    with app.app_context():
        assert cutover.stage_candidate_target('report', row.revision) is True
        assert row.approved_target_digest is not None
        assert row.verified_target_digest is None
        assert cutover.stage_candidate_target('report', row.revision) is False
        for key in ('ENDPOINT_URL', 'BUCKET', 'REGION', 'PREFIX', 'FORCE_PATH_STYLE'):
            app.config.pop(f'REPORT_S3_{key}')
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
        with pytest.raises(ValueError):
            cutover.qualification_digest('report', row)
    session.commit.assert_not_called()


@pytest.mark.parametrize('change', ['revision', 'endpoint_url', 'bucket', 'region', 'prefix', 'force_path_style'])
def test_bound_authority_rejects_changed_generation(bound_candidate, change):
    app, row, _ = bound_candidate
    with app.app_context():
        row.approved_target_digest = cutover._profile_digest('report', row, 'system')
        setattr(row, change, False if change == 'force_path_style' else 'changed')
        with pytest.raises(ValueError, match='differs'):
            cutover.candidate_qualification_digest('report', row)


def test_bound_authority_rejects_peer_and_legacy_conflicts(bound_candidate):
    app, row, session = bound_candidate
    with app.app_context():
        row.approved_target_digest = cutover._profile_digest('report', row, 'system')
        session.execute.return_value.all.return_value = [(row.endpoint_url, row.bucket)]
        with pytest.raises(ValueError, match='independent'):
            cutover.candidate_qualification_digest('report', row)
        session.execute.return_value.all.return_value = []
        app.config['REPORT_S3_ENDPOINT_URL'] = 'https://different.example.invalid'
        with pytest.raises(ValueError):
            cutover.candidate_qualification_digest('report', row)


def test_unbound_candidate_cannot_grant_new_destination(bound_candidate):
    app, row, session = bound_candidate
    row.id = 1
    session.scalars.return_value.first.return_value = None
    with app.app_context(), pytest.raises(ValueError):
        cutover.stage_candidate_target('report', row.revision)
    assert row.approved_target_digest is None


def test_bound_archive_survives_removal_of_independent_target_declarations(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    row.bucket = 'archive-bucket'
    row.prefix = 'archives'
    fields = {
        'ENDPOINT_URL': row.endpoint_url,
        'BUCKET': row.bucket,
        'REGION': row.region,
        'PREFIX': row.prefix,
        'FORCE_PATH_STYLE': True,
    }
    for key, value in fields.items():
        name = f'ARCHIVE_S3_{key}'
        app.config[name] = value
        monkeypatch.setenv(name, 'true' if value is True else value)
    with app.app_context():
        assert cutover.stage_candidate_target('archive', row.revision)
        for key in fields:
            name = f'ARCHIVE_S3_{key}'
            app.config.pop(name)
            monkeypatch.delenv(name)
        assert cutover.candidate_qualification_digest('archive', row) == row.approved_target_digest
        with pytest.raises(ValueError):
            cutover.qualification_digest('archive', row)
        monkeypatch.setenv('ARCHIVE_S3_PREFIX', row.prefix)
        with pytest.raises(ValueError):
            cutover.candidate_qualification_digest('archive', row)


def test_committed_target_does_not_fall_back_from_custom_ca(bound_candidate, tmp_path):
    app, row, _ = bound_candidate
    ca = tmp_path / 'test-ca.pem'
    ca.write_bytes(b'synthetic CA identity only')
    app.config['REPORT_S3_CA_BUNDLE'] = str(ca)
    with app.app_context():
        row.approved_target_digest = cutover._profile_digest('report', row, cutover.storage_trust_identity('report'))
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
        ca.write_bytes(b'changed CA identity')
        with pytest.raises(ValueError, match='differs'):
            cutover.candidate_qualification_digest('report', row)
        app.config.pop('REPORT_S3_CA_BUNDLE')
        with pytest.raises(ValueError, match='differs'):
            cutover.candidate_qualification_digest('report', row)


def test_unbound_legacy_cannot_reuse_peer_committed_destination(bound_candidate):
    app, row, session = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET=row.bucket,
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX=row.prefix,
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    session.execute.return_value.all.return_value = [(row.endpoint_url, row.bucket)]
    with app.app_context(), pytest.raises(ValueError, match='independent'):
        cutover.candidate_qualification_digest('report', row)


@pytest.fixture
def public_ca_pem():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'KAORI Synthetic Test CA')])
    now = datetime.now(UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )


def test_private_ca_custody_survives_legacy_file_removal(bound_candidate, tmp_path, public_ca_pem):
    app, row, _ = bound_candidate
    ca = tmp_path / 'legacy-ca.pem'
    ca.write_bytes(public_ca_pem)
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET=row.bucket,
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX=row.prefix,
        REPORT_S3_FORCE_PATH_STYLE=True,
        REPORT_S3_CA_BUNDLE=str(ca),
    )
    with app.app_context():
        assert cutover.stage_candidate_target('report', row.revision)
        assert row.approved_ca_bundle == public_ca_pem
        proof = row.approved_target_digest
        app.config.pop('REPORT_S3_CA_BUNDLE')
        ca.unlink()
        assert cutover.candidate_qualification_digest('report', row) == proof
        worker = tmp_path / 'worker'
        worker.mkdir()
        path = cutover.materialize_candidate_ca('report', row, worker)
        assert path == str(worker / 'storage-ca.pem')
        assert (worker / 'storage-ca.pem').read_bytes() == public_ca_pem
        assert (worker / 'storage-ca.pem').stat().st_mode & 0o777 == 0o600
        assert cutover.qualification_digest('report', row) != proof


def test_legacy_ca_backfill_denies_mixed_pem(bound_candidate, tmp_path, public_ca_pem):
    app, row, _ = bound_candidate
    ca = tmp_path / 'mixed.pem'
    ca.write_bytes(public_ca_pem + b'-----BEGIN PRIVATE KEY-----\nsynthetic\n-----END PRIVATE KEY-----\n')
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET=row.bucket,
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX=row.prefix,
        REPORT_S3_FORCE_PATH_STYLE=True,
        REPORT_S3_CA_BUNDLE=str(ca),
    )
    with app.app_context(), pytest.raises(ValueError, match='only PEM certificates'):
        cutover.stage_candidate_target('report', row.revision)
    assert row.approved_target_digest is None and row.approved_ca_bundle is None


def test_committed_ca_does_not_accept_conflicting_legacy_material(bound_candidate, tmp_path, public_ca_pem):
    app, row, _ = bound_candidate
    ca = tmp_path / 'changed.pem'
    ca.write_bytes(b'other trust')
    row.approved_ca_bundle = public_ca_pem
    row.approved_target_digest = cutover._profile_digest('report', row, cutover._trust_digest(public_ca_pem))
    app.config['REPORT_S3_CA_BUNDLE'] = str(ca)
    with app.app_context(), pytest.raises(ValueError, match='differs'):
        cutover.candidate_qualification_digest('report', row)


def test_committed_runtime_uses_admitted_destination_not_stale_env(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL='https://obsolete.example.invalid',
        REPORT_S3_BUCKET='obsolete-bucket',
        REPORT_S3_CA_BUNDLE='/unavailable/legacy-ca.pem',
    )
    monkeypatch.setattr(cutover, '_has_committed_runtime_authority', lambda domain: domain == 'report')
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(side_effect=cutover.NoPriorStorageTarget))
    admission = Mock(return_value=None)
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context():
        assert cutover.stage_candidate_target('report', row.revision)
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
    admission.assert_called_once_with(row.endpoint_url)


def test_committed_runtime_rejects_unapproved_candidate(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    monkeypatch.setattr(cutover, '_has_committed_runtime_authority', lambda domain: domain == 'report')
    with app.app_context(), pytest.raises(ValueError, match='independently admitted'):
        cutover.candidate_qualification_digest('report', row)


def test_stale_peer_env_does_not_override_committed_peer_custody(bound_candidate, monkeypatch):
    app, row, session = bound_candidate
    app.config.update(ARCHIVE_S3_ENDPOINT_URL=row.endpoint_url, ARCHIVE_S3_BUCKET=row.bucket)
    monkeypatch.setattr(cutover, '_has_committed_runtime_authority', lambda domain: True)
    row.approved_target_digest = cutover._profile_digest('report', row, 'system')
    with app.app_context():
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
        session.execute.return_value.all.return_value = [(row.endpoint_url, row.bucket)]
        with pytest.raises(ValueError, match='independent'):
            cutover.candidate_qualification_digest('report', row)


def test_dev_report_new_bucket_reuses_exact_deployment_origin_and_not_legacy_destination(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET='legacy',
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=True,
        ARCHIVE_S3_ENDPOINT_URL=row.endpoint_url,
        ARCHIVE_S3_BUCKET='legacy',
    )
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda domain: domain == 'report')
    admission = Mock(side_effect=AssertionError('unexpected new origin'))
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context():
        assert cutover.stage_candidate_target('report', row.revision)
        assert cutover.candidate_qualification_digest('report', row) == row.approved_target_digest
        assert not cutover.matches_legacy_report_destination(row)
        row.bucket = 'legacy'
        with pytest.raises(ValueError):
            cutover.candidate_qualification_digest('report', row)
    admission.assert_not_called()


@pytest.mark.parametrize('changed', ['endpoint_url', 'force_path_style'])
def test_dev_report_changed_origin_or_virtual_host_requires_independent_policy(bound_candidate, monkeypatch, changed):
    app, row, _ = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET='legacy',
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX=row.prefix,
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    setattr(row, changed, 'https://other.example.invalid' if changed == 'endpoint_url' else False)
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda domain: domain == 'report')
    admission = Mock(side_effect=ValueError('Independent storage outbound authority is unavailable.'))
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context(), pytest.raises(ValueError, match='outbound authority'):
        cutover.stage_candidate_target('report', row.revision)
    assert row.approved_target_digest is None
    admission.assert_called_once_with(row.endpoint_url)


def test_dev_report_new_candidate_cannot_use_peer_bucket(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET='legacy',
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX=row.prefix,
        REPORT_S3_FORCE_PATH_STYLE=True,
        ARCHIVE_S3_ENDPOINT_URL=row.endpoint_url,
        ARCHIVE_S3_BUCKET=row.bucket,
    )
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda domain: domain == 'report')
    with app.app_context(), pytest.raises(ValueError, match='independent'):
        cutover.stage_candidate_target('report', row.revision)
    assert row.approved_target_digest is None


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_staged_historical_reader_does_not_reserve_bucket_until_verified(bound_candidate, monkeypatch, domain):
    app, row, session = bound_candidate
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda value: value == 'report')
    monkeypatch.setattr(cutover, '_has_committed_runtime_authority', lambda _: True)
    engine = create_engine('sqlite://')
    try:
        with engine.begin() as connection, app.app_context():
            # Exercise the actual reservation predicates without loading any credential material.
            connection.execute(
                text(
                    'CREATE TABLE report_storage_candidates (endpoint_url TEXT, bucket TEXT, '
                    'retained_read_only BOOLEAN, approved_target_digest TEXT, verified_target_digest TEXT)'
                )
            )
            connection.execute(
                text(
                    'CREATE TABLE archive_storage_candidates (endpoint_url TEXT, bucket TEXT, approved_target_digest TEXT)'
                )
            )
            connection.execute(
                text('INSERT INTO report_storage_candidates VALUES (:endpoint, :bucket, true, :approved, NULL)'),
                {'endpoint': row.endpoint_url, 'bucket': row.bucket, 'approved': 'a' * 64},
            )
            session.execute.side_effect = connection.execute
            cutover._require_independent_committed_target(domain, row)

            connection.execute(
                text('UPDATE report_storage_candidates SET verified_target_digest = approved_target_digest')
            )
            with pytest.raises(ValueError, match='reserved|independent'):
                cutover._require_independent_committed_target(domain, row)

            # An admitted writer reserves its bucket before worker verification.
            connection.execute(
                text('UPDATE report_storage_candidates SET retained_read_only = false, verified_target_digest = NULL')
            )
            if domain == 'archive':
                with pytest.raises(ValueError, match='independent'):
                    cutover._require_independent_committed_target(domain, row)
    finally:
        engine.dispose()


@pytest.mark.parametrize('explicit', [False, True])
def test_dev_report_adopts_private_ca_on_legacy_origin(bound_candidate, monkeypatch, tmp_path, public_ca_pem, explicit):
    app, row, _ = bound_candidate
    ambient = tmp_path / 'legacy-ca.pem'
    ambient.write_bytes(public_ca_pem if not explicit else b'unrelated ambient trust')
    monkeypatch.setenv('AWS_CA_BUNDLE', str(ambient))
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda domain: domain == 'report')
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET='legacy',
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    if explicit:
        ca = tmp_path / 'report-ca.pem'
        ca.write_bytes(public_ca_pem)
        app.config['REPORT_S3_CA_BUNDLE'] = str(ca)
    with app.app_context():
        assert cutover.stage_candidate_target('report', row.revision)
        assert row.approved_ca_bundle == public_ca_pem
        proof = row.approved_target_digest
        row.verified_target_digest = proof
        # An unrelated ambient path cannot override or deny committed TLS.
        monkeypatch.setenv('AWS_CA_BUNDLE', str(tmp_path / 'absent.pem'))
        app.config.pop('REPORT_S3_CA_BUNDLE', None)
        ambient.unlink()
        assert cutover.candidate_qualification_digest('report', row) == proof
        # Ambient trust remains forbidden outside qualified runtime.
        monkeypatch.setattr(
            'app.artifact_storage.runtime_lock.storage_configuration_available',
            lambda: False,
        )
        with pytest.raises(ValueError, match='Unexpected ambient AWS trust'):
            cutover.custodied_generation_digest('report', row)

        # Model the admitted PostgreSQL committed storage runtime.
        monkeypatch.setattr(
            'app.artifact_storage.runtime_lock.storage_configuration_available',
            lambda: True,
        )
        assert cutover.custodied_generation_digest('report', row) == proof
        directory = tmp_path / 'worker'
        directory.mkdir()
        path = cutover.materialize_custodied_ca('report', row, directory)
        assert path is not None
        assert (directory / 'storage-ca.pem').read_bytes() == public_ca_pem


@pytest.mark.parametrize('invalid', ['missing', 'malformed', 'relative'])
def test_dev_report_rejects_invalid_legacy_ca(bound_candidate, monkeypatch, tmp_path, invalid):
    app, row, _ = bound_candidate
    ca = tmp_path / 'legacy-ca.pem'
    if invalid == 'malformed':
        ca.write_bytes(b'not a public CA')
    monkeypatch.setenv('AWS_CA_BUNDLE', 'relative.pem' if invalid == 'relative' else str(ca))
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda domain: domain == 'report')
    app.config.update(
        REPORT_S3_ENDPOINT_URL=row.endpoint_url,
        REPORT_S3_BUCKET='legacy',
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    with app.app_context(), pytest.raises((OSError, ValueError)):
        cutover.stage_candidate_target('report', row.revision)
    assert row.approved_target_digest is None
    assert row.approved_ca_bundle is None


def test_dev_report_ambient_ca_does_not_admit_new_origin(bound_candidate, monkeypatch, tmp_path, public_ca_pem):
    app, row, _ = bound_candidate
    ca = tmp_path / 'legacy-ca.pem'
    ca.write_bytes(public_ca_pem)
    monkeypatch.setenv('AWS_CA_BUNDLE', str(ca))
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda domain: domain == 'report')
    app.config.update(
        REPORT_S3_ENDPOINT_URL='https://legacy.example.invalid',
        REPORT_S3_BUCKET='legacy',
        REPORT_S3_REGION=row.region,
        REPORT_S3_PREFIX='reports',
        REPORT_S3_FORCE_PATH_STYLE=True,
    )
    admission = Mock(side_effect=ValueError('Independent storage outbound authority is unavailable.'))
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context(), pytest.raises(ValueError, match='outbound authority'):
        cutover.stage_candidate_target('report', row.revision)
    admission.assert_called_once_with(row.endpoint_url)
    assert row.approved_target_digest is None


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_non_dev_ambient_ca_fence_unchanged(bound_candidate, monkeypatch, domain):
    app, row, _ = bound_candidate
    monkeypatch.setenv('AWS_CA_BUNDLE', '/unrelated/ca.pem')
    monkeypatch.setattr(cutover, '_development_report_target_admission', lambda _: False)
    with app.app_context():
        with pytest.raises(ValueError, match='Unexpected ambient AWS trust'):
            cutover._read_legacy_ca(domain)
        with pytest.raises(ValueError, match='Unexpected ambient AWS trust'):
            cutover.custodied_generation_digest(domain, row)


@pytest.mark.parametrize(
    ('mode', 'private_ca', 'accepted'),
    [
        ('system', False, True),
        ('custom', True, True),
        ('system', True, False),
        ('custom', False, False),
        ('disabled', False, False),
    ],
)
def test_explicit_tls_mode_matches_only_admitted_trust(
    bound_candidate,
    monkeypatch,
    public_ca_pem,
    mode,
    private_ca,
    accepted,
):
    app, row, _ = bound_candidate
    material = public_ca_pem if private_ca else None
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(side_effect=cutover.NoPriorStorageTarget))
    admission = Mock(return_value=material)
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context():
        if accepted:
            assert cutover.stage_candidate_target('report', row.revision, trust_mode=mode)
            assert row.approved_ca_bundle == material
            assert row.approved_target_digest == cutover._profile_digest(
                'report',
                row,
                cutover._trust_digest(material),
            )
        else:
            with pytest.raises(ValueError, match='TLS trust mode'):
                cutover.stage_candidate_target('report', row.revision, trust_mode=mode)
            assert row.approved_target_digest is None
            assert row.approved_ca_bundle is None
    admission.assert_called_once_with(row.endpoint_url)


@pytest.mark.parametrize('mode', ['system', 'custom'])
def test_tls_mode_cannot_admit_unknown_origin(bound_candidate, monkeypatch, mode):
    app, row, _ = bound_candidate
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(side_effect=cutover.NoPriorStorageTarget))
    monkeypatch.setattr(
        cutover,
        'require_new_target_trust',
        Mock(
            side_effect=ValueError('Storage endpoint is outside approved outbound origins.'),
        ),
    )
    with app.app_context(), pytest.raises(ValueError, match='outside approved outbound origins'):
        cutover.stage_candidate_target('report', row.revision, trust_mode=mode)
    assert row.approved_target_digest is None


def test_tls_mode_cannot_override_prior_custodied_custom_ca(bound_candidate, monkeypatch, public_ca_pem):
    app, row, _ = bound_candidate
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(return_value=public_ca_pem))
    admission = Mock(side_effect=AssertionError('exact prior target should retain its approved trust'))
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context(), pytest.raises(ValueError, match='differs from approved endpoint trust'):
        cutover.stage_candidate_target('report', row.revision, trust_mode='system')
    assert row.approved_target_digest is None
    admission.assert_not_called()


@pytest.mark.parametrize('case', ['missing', 'matched', 'different', 'mixed', 'system_upload'])
def test_custom_ca_upload_is_evidence_not_authority(bound_candidate, monkeypatch, public_ca_pem, case):
    app, row, _ = bound_candidate
    material = None if case == 'system_upload' else public_ca_pem
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(side_effect=cutover.NoPriorStorageTarget))
    monkeypatch.setattr(cutover, 'require_new_target_trust', Mock(return_value=material))
    uploaded = {
        'missing': None,
        'matched': public_ca_pem,
        'different': public_ca_pem + b'\n',
        'mixed': public_ca_pem + b'-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n',
        'system_upload': public_ca_pem,
    }[case]
    with app.app_context():
        if case == 'matched':
            assert cutover.stage_candidate_target(
                'report',
                row.revision,
                trust_mode='custom',
                uploaded_ca=uploaded,
                require_custom_ca_file=True,
            )
            assert row.approved_ca_bundle == material
        else:
            with pytest.raises(ValueError):
                cutover.stage_candidate_target(
                    'report',
                    row.revision,
                    trust_mode='system' if case == 'system_upload' else 'custom',
                    uploaded_ca=uploaded,
                    require_custom_ca_file=True,
                )
            assert row.approved_target_digest is None
            assert row.approved_ca_bundle is None


def test_exact_prior_ca_can_be_reused_without_new_upload(bound_candidate, monkeypatch, public_ca_pem):
    app, row, _ = bound_candidate
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(return_value=public_ca_pem))
    with app.app_context():
        assert cutover.stage_candidate_target(
            'report',
            row.revision,
            trust_mode='custom',
            require_custom_ca_file=True,
        )
        assert row.approved_ca_bundle == public_ca_pem


def test_upload_cannot_admit_unknown_origin(bound_candidate, monkeypatch, public_ca_pem):
    app, row, _ = bound_candidate
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(side_effect=cutover.NoPriorStorageTarget))
    monkeypatch.setattr(cutover, 'require_new_target_trust', Mock(side_effect=ValueError('Unapproved origin.')))
    with app.app_context(), pytest.raises(ValueError, match='Unapproved origin'):
        cutover.stage_candidate_target(
            'report',
            row.revision,
            trust_mode='custom',
            uploaded_ca=public_ca_pem,
            require_custom_ca_file=True,
        )
    assert row.approved_target_digest is None


@pytest.mark.parametrize('approved', [True, False])
def test_dev_archive_requires_independent_ca_even_with_ambient_trust(
    bound_candidate,
    monkeypatch,
    public_ca_pem,
    approved,
):
    app, row, _ = bound_candidate
    row.bucket = 'archive-bucket'
    row.prefix = 'archives'
    fields = {
        'ENDPOINT_URL': row.endpoint_url,
        'BUCKET': row.bucket,
        'REGION': row.region,
        'PREFIX': row.prefix,
        'FORCE_PATH_STYLE': True,
    }
    for key, value in fields.items():
        name = f'ARCHIVE_S3_{key}'
        app.config[name] = value
        monkeypatch.setenv(name, 'true' if value is True else value)
    monkeypatch.setenv('AWS_CA_BUNDLE', '/unrelated/report-ca.pem')
    monkeypatch.setattr(cutover, '_development_archive_target_admission', lambda domain: domain == 'archive')
    admission = (
        Mock(return_value=public_ca_pem)
        if approved
        else Mock(
            side_effect=ValueError('Independent storage outbound authority is unavailable.'),
        )
    )
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context():
        if approved:
            assert cutover.stage_candidate_target(
                'archive',
                row.revision,
                trust_mode='custom',
                uploaded_ca=public_ca_pem,
                require_custom_ca_file=True,
            )
            assert row.approved_ca_bundle == public_ca_pem
            assert cutover.candidate_qualification_digest('archive', row) == row.approved_target_digest
            row.verified_target_digest = row.approved_target_digest
            # Ambient trust remains forbidden outside qualified runtime.
            monkeypatch.setattr(
                'app.artifact_storage.runtime_lock.storage_configuration_available',
                lambda: False,
            )
            with pytest.raises(ValueError, match='Unexpected ambient AWS trust'):
                cutover.custodied_generation_digest('archive', row)

            # Model the admitted PostgreSQL committed storage runtime.
            monkeypatch.setattr(
                'app.artifact_storage.runtime_lock.storage_configuration_available',
                lambda: True,
            )
            assert cutover.custodied_generation_digest('archive', row) == row.verified_target_digest
        else:
            with pytest.raises(ValueError, match='outbound authority'):
                cutover.stage_candidate_target(
                    'archive',
                    row.revision,
                    trust_mode='custom',
                    uploaded_ca=public_ca_pem,
                    require_custom_ca_file=True,
                )
            assert row.approved_target_digest is None
    admission.assert_called_once_with(row.endpoint_url)


def test_dev_archive_explicit_tls_preserves_exact_legacy_destination(bound_candidate, monkeypatch):
    app, row, _ = bound_candidate
    app.config['ARCHIVE_S3_BUCKET'] = 'different-archive-bucket'
    app.config['ARCHIVE_S3_ENDPOINT_URL'] = row.endpoint_url
    monkeypatch.setattr(cutover, '_development_archive_target_admission', lambda domain: domain == 'archive')
    admission = Mock()
    monkeypatch.setattr(cutover, 'require_new_target_trust', admission)
    with app.app_context(), pytest.raises(ValueError):
        cutover.stage_candidate_target('archive', row.revision, trust_mode='system')
    admission.assert_not_called()
    assert row.approved_target_digest is None


@pytest.mark.parametrize('domain', ['report', 'archive'])
def test_missing_policy_reuses_qualified_origin_for_new_bucket(bound_candidate, monkeypatch, public_ca_pem, domain):
    app, row, session = bound_candidate
    row.id = 10
    row.bucket = 'new-bucket'
    peer = 'archive' if domain == 'report' else 'report'
    previous = SimpleNamespace(
        id=2,
        revision='b' * 32,
        endpoint_url=row.endpoint_url,
        bucket='peer-bucket',
        region='us-east-1',
        prefix='peer',
        force_path_style=True,
        approved_ca_bundle=public_ca_pem,
        retained_read_only=False,
    )
    previous.approved_target_digest = cutover._profile_digest(
        peer,
        previous,
        cutover._trust_digest(public_ca_pem),
    )
    previous.verified_target_digest = previous.approved_target_digest
    # Query order is Report then Archive, with the new domain excluded by id.
    session.scalars.return_value.first.side_effect = [None, previous] if domain == 'report' else [previous, None]
    monkeypatch.setattr(cutover, '_prior_custodied_target', Mock(side_effect=cutover.NoPriorStorageTarget))
    monkeypatch.setattr(
        cutover,
        'require_new_target_trust',
        Mock(
            side_effect=cutover.StorageOutboundPolicyAbsent('Independent storage outbound authority is unavailable.'),
        ),
    )
    qualification = Mock(return_value=previous.verified_target_digest)
    monkeypatch.setattr(cutover, 'custodied_generation_digest', qualification)
    from app.artifact_storage import runtime_lock

    monkeypatch.setattr(runtime_lock, 'storage_configuration_available', lambda: True)
    with app.app_context():
        assert cutover.stage_candidate_target(
            domain,
            row.revision,
            trust_mode='custom',
            uploaded_ca=public_ca_pem,
            require_custom_ca_file=True,
        )
    qualification.assert_called_once_with(peer, previous)
    assert row.approved_ca_bundle == public_ca_pem
    assert row.verified_target_digest is None


@pytest.mark.parametrize(
    'message',
    [
        'Storage endpoint is outside approved outbound origins.',
        'Independent storage outbound authority is unavailable.',
        'Storage outbound trust material differs.',
    ],
)
def test_existing_policy_rejection_never_uses_origin_history(bound_candidate, monkeypatch, message):
    _, row, _ = bound_candidate
    monkeypatch.setattr(cutover, 'require_new_target_trust', Mock(side_effect=ValueError(message)))
    history = Mock()
    monkeypatch.setattr(cutover, '_prior_verified_origin_trust', history)
    with pytest.raises(ValueError, match=message):
        cutover._new_configuration_target_trust('archive', row)
    history.assert_not_called()


def test_origin_history_rejects_virtual_host_expansion(bound_candidate):
    _, row, session = bound_candidate
    row.force_path_style = False
    with pytest.raises(cutover.NoPriorStorageTarget):
        cutover._prior_verified_origin_trust('archive', row)
    session.scalars.assert_not_called()
