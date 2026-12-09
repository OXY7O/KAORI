from __future__ import annotations

import json
from asyncio import CancelledError
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from flask import Flask

from app.commands.internal_pki import prepare_internal_pki
from app.extensions.db import db
from app.kubernetes.governance.internal_certificates.evidence_import import (
    PKIEvidenceValidationError,
    import_attested_pki_metadata,
    validate_metadata_manifest,
)
from app.kubernetes.governance.internal_certificates.kubeadm_adapter import (
    prepare_kubeadm_metadata_manifest,
)
from app.kubernetes.governance.internal_certificates.service import (
    enrich_internal_pki_source_states,
    get_internal_certificate_inventory_page,
    get_internal_certificates_source_page,
    get_internal_pki_operational_summary,
)
from app.models.audit import AuditEvent
from app.models.cluster import Cluster
from app.models.integration import IntegrationInstance
from app.models.internal_certificates import InternalPKICertificateInventory, InternalPKIEvidenceBatch
from app.models.kubernetes import KubernetesConnection


def _manifest(cluster_id: str, *, collected_at: datetime | None = None) -> dict:
    now = collected_at or datetime.now(UTC)
    return {
        'schema_version': 'kaori.internal-pki-evidence.v1',
        'cluster_id': cluster_id,
        'node_name': 'control-plane-01',
        'source_kind': 'kubeadm_check_expiration',
        'source_version': 'v1.31.0',
        'collected_at': now.isoformat(),
        'coverage_state': 'complete',
        'reference': 'CHG-20261112-001',
        'certificates': [
            {
                'component': 'apiserver',
                'kind': 'leaf',
                'issuer': 'ca',
                'not_before': (now - timedelta(days=30)).isoformat(),
                'not_after': (now + timedelta(days=40)).isoformat(),
                'externally_managed': False,
            },
            {
                'component': 'ca',
                'kind': 'ca',
                'issuer': None,
                'not_before': None,
                'not_after': (now + timedelta(days=365)).isoformat(),
                'externally_managed': False,
            },
        ],
    }


@pytest.fixture()
def pki_repository_app():
    app = Flask(__name__)
    app.config.update(
        TESTING=True,
        SQLALCHEMY_DATABASE_URI='sqlite+pysqlite:///:memory:',
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
    )
    db.init_app(app)
    with app.app_context():
        Cluster.__table__.create(db.engine)
        IntegrationInstance.__table__.create(db.engine)
        KubernetesConnection.__table__.create(db.engine)
        InternalPKIEvidenceBatch.__table__.create(db.engine)
        InternalPKICertificateInventory.__table__.create(db.engine)
        AuditEvent.__table__.create(db.engine)
        yield app
        db.session.remove()
        AuditEvent.__table__.drop(db.engine)
        InternalPKICertificateInventory.__table__.drop(db.engine)
        InternalPKIEvidenceBatch.__table__.drop(db.engine)
        KubernetesConnection.__table__.drop(db.engine)
        IntegrationInstance.__table__.drop(db.engine)
        Cluster.__table__.drop(db.engine)


def test_manifest_validates_metadata_without_accepting_pkcs_payload() -> None:
    payload = _manifest(str(uuid4()))
    normalized = validate_metadata_manifest(payload)
    assert len(normalized['certificates']) == 2
    assert [item['component'] for item in normalized['certificates']] == ['apiserver', 'ca']
    assert normalized['certificates'][0]['not_after'].tzinfo is not None


@pytest.mark.parametrize(
    ('change', 'expected'),
    (
        (lambda p: p.update({'private_key': '-----BEGIN PRIVATE KEY-----'}), 'missing or unexpected'),
        (lambda p: p['certificates'][0].update({'pem': '-----BEGIN CERTIFICATE-----'}), 'missing or unexpected'),
        (lambda p: p['certificates'][0].update({'kind': 'ca'}), 'kind'),
        (lambda p: p['certificates'][0].update({'component': 'kubelet-client'}), 'Unsupported'),
        (lambda p: p.update({'collected_at': '2026-11-12T15:00:00'}), 'UTC'),
        (lambda p: p['certificates'].append(dict(p['certificates'][0])), 'Duplicate'),
    ),
)
def test_manifest_fails_closed_for_untrusted_or_ambiguous_evidence(change, expected: str) -> None:
    payload = _manifest(str(uuid4()))
    change(payload)
    with pytest.raises(PKIEvidenceValidationError, match=expected):
        validate_metadata_manifest(payload)


def test_committed_pki_import_is_idempotent_and_supports_bounded_inventory(
    pki_repository_app,
) -> None:
    with pki_repository_app.app_context():
        cluster_id = str(uuid4())
        db.session.add(Cluster(id=cluster_id, name='PKI Pilot', environment='non-production'))
        db.session.commit()
        payload = _manifest(cluster_id)
        first, created = import_attested_pki_metadata(payload)
        assert created is True
        second, repeated = import_attested_pki_metadata(payload)
        assert repeated is False
        assert first.id == second.id
        assert InternalPKIEvidenceBatch.query.count() == 1
        assert InternalPKICertificateInventory.query.count() == 2
        assert AuditEvent.query.filter_by(action='internal_pki_operator_metadata_import').count() == 1

        page = get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_per_page': '5'})
        assert page['total'] == 2
        assert page['pagination']['per_page'] == 5
        assert {row['component'] for row in page['records']} == {'apiserver', 'ca'}
        assert all(row['source_kind'] == 'kubeadm_check_expiration' for row in page['records'])
        operational = page['operational']
        assert operational['total'] == 2
        assert operational['outside_window'] == 2
        assert operational['partial_evidence'] == 0
        assert operational['stale'] == 0
        assert operational['status'] == 'Operator Attested'
        assert operational['tone'] == 'info'
        ca = get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_kind': 'ca'})
        assert ca['total'] == 1
        assert ca['records'][0]['component'] == 'ca'
        leaf = get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_kind': 'leaf'})
        assert leaf['total'] == 1
        outside = get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_expiry': 'outside_window'})
        assert outside['total'] == 2
        assert (
            get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_expiry': 'expired'})['total'] == 0
        )
        assert (
            get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_coverage': 'complete'})['total']
            == 2
        )
        assert (
            get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_freshness': 'recent'})['total']
            == 2
        )
        assert get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_search': 'ca'})['total'] == 1
        assert get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_kind': 'invalid'})['total'] == 2

        source_payload = {
            'records': [
                {
                    'id': cluster_id,
                    'collection_status': 'Not Collected',
                    'authority_status': 'Not Verified',
                    'expiry_status': 'Unknown',
                }
            ]
        }
        enrich_internal_pki_source_states(source_payload)
        assert source_payload['records'][0]['collection_status'] == 'Operator Attested'
        assert source_payload['records'][0]['authority_status'] == 'Operator Supplied'


def test_view_evidence_cluster_scope_filters_committed_inventory_and_lists_all_registered_options(
    pki_repository_app,
) -> None:
    with pki_repository_app.app_context():
        first_id = str(uuid4())
        second_id = str(uuid4())
        db.session.add_all(
            [
                Cluster(id=first_id, name='Alpha PKI Cluster', environment='development'),
                Cluster(id=second_id, name='Beta PKI Cluster', environment='production'),
            ]
        )
        db.session.commit()
        import_attested_pki_metadata(_manifest(first_id))
        import_attested_pki_metadata(_manifest(second_id))

        # View Evidence scopes actual committed records, not just an interface badge.
        first = get_internal_certificate_inventory_page({'cluster_id': first_id})
        assert first['total'] == 2
        assert {row['cluster_name'] for row in first['records']} == {'Alpha PKI Cluster'}
        all_clusters = get_internal_certificate_inventory_page({})
        assert all_clusters['total'] == 4
        assert {row['cluster_name'] for row in all_clusters['records']} == {
            'Alpha PKI Cluster',
            'Beta PKI Cluster',
        }

        # The select options cannot be limited to the filtered source table.
        scoped_source = get_internal_certificates_source_page({'cluster_id': first_id, 'search': 'Alpha'})
        assert scoped_source['pagination']['total_items'] == 1
        assert {row['id'] for row in scoped_source['filter_options']['clusters']} == {
            first_id,
            second_id,
        }
        assert {row['name'] for row in scoped_source['filter_options']['clusters']} == {
            'Alpha PKI Cluster',
            'Beta PKI Cluster',
        }


def test_internal_pki_operational_summary_does_not_claim_health_without_evidence(pki_repository_app) -> None:
    with pki_repository_app.app_context():
        cluster_id = str(uuid4())
        db.session.add(Cluster(id=cluster_id, name='Empty PKI', environment='non-production'))
        db.session.commit()
        summary = get_internal_pki_operational_summary(cluster_id)
        assert summary['total'] == 0
        assert summary['status'] == 'Not Collected'
        assert summary['tone'] == 'unknown'
        assert summary['coverage_label'] == 'Not Assessed'
        assert summary['exceptions_label'] == 'Not Assessed'
        assert summary['latest_collected'] == 'Not Collected'


def test_internal_pki_posture_is_scope_qualified_and_keeps_stale_partial_evidence(pki_repository_app) -> None:
    with pki_repository_app.app_context():
        old_cluster = str(uuid4())
        new_cluster = str(uuid4())
        db.session.add_all(
            [
                Cluster(id=old_cluster, name='Old PKI', environment='non-production'),
                Cluster(id=new_cluster, name='New PKI', environment='non-production'),
            ]
        )
        db.session.commit()
        stale_manifest = _manifest(old_cluster, collected_at=datetime.now(UTC) - timedelta(days=60))
        stale_manifest['coverage_state'] = 'partial'
        now = datetime.now(UTC)
        stale_manifest['certificates'][0]['not_after'] = (now - timedelta(days=1)).isoformat()
        stale_manifest['certificates'][1]['not_after'] = (now + timedelta(days=365)).isoformat()
        import_attested_pki_metadata(stale_manifest)
        import_attested_pki_metadata(_manifest(new_cluster))

        old_summary = get_internal_pki_operational_summary(old_cluster)
        assert old_summary['total'] == 2
        assert old_summary['expired'] == 1
        assert old_summary['stale'] == 2
        assert old_summary['partial_evidence'] == 2
        assert old_summary['status'] == 'Stale Evidence'
        assert old_summary['coverage_label'] == 'Partial Source Evidence'
        old_certificates = {'cluster_id': old_cluster}
        assert get_internal_certificate_inventory_page({**old_certificates, 'cert_kind': 'leaf'})['total'] == 1
        assert get_internal_certificate_inventory_page({**old_certificates, 'cert_expiry': 'expired'})['total'] == 1
        assert get_internal_certificate_inventory_page({**old_certificates, 'cert_coverage': 'partial'})['total'] == 2
        assert get_internal_certificate_inventory_page({**old_certificates, 'cert_freshness': 'stale'})['total'] == 2
        assert get_internal_certificate_inventory_page({**old_certificates, 'cert_freshness': 'recent'})['total'] == 0

        new_summary = get_internal_pki_operational_summary(new_cluster)
        assert new_summary['total'] == 2
        assert new_summary['expired'] == 0
        assert new_summary['stale'] == 0
        assert new_summary['partial_evidence'] == 0
        assert new_summary['status'] == 'Operator Attested'
        assert get_internal_pki_operational_summary('')['total'] == 4


def test_rejected_older_import_preserves_latest_committed_evidence(pki_repository_app) -> None:
    with pki_repository_app.app_context():
        cluster_id = str(uuid4())
        db.session.add(Cluster(id=cluster_id, name='PKI Pilot', environment='non-production'))
        db.session.commit()
        newer = _manifest(cluster_id)
        import_attested_pki_metadata(newer)
        old = _manifest(cluster_id, collected_at=datetime.now(UTC) - timedelta(days=3))
        with pytest.raises(PKIEvidenceValidationError, match='older'):
            import_attested_pki_metadata(old)
        assert InternalPKIEvidenceBatch.query.count() == 1
        assert InternalPKICertificateInventory.query.count() == 2


@pytest.mark.parametrize('stage', ['first', 'complete-replacement', 'partial-refresh'])
def test_interrupted_pki_import_restores_committed_batch_inventory_and_audit(
    pki_repository_app, monkeypatch, stage
) -> None:
    with pki_repository_app.app_context():
        cluster_id = str(uuid4())
        db.session.add(Cluster(id=cluster_id, name='PKI Pilot', environment='non-production'))
        db.session.commit()
        now = datetime.now(UTC)
        baseline = None
        if stage != 'first':
            original, _ = import_attested_pki_metadata(_manifest(cluster_id, collected_at=now - timedelta(hours=1)))
            baseline = original.id

        candidate = _manifest(cluster_id, collected_at=now)
        candidate['certificates'] = candidate['certificates'][:1]
        candidate['coverage_state'] = 'partial' if stage == 'partial-refresh' else 'complete'
        audit = AuditEvent.query.filter_by(action='internal_pki_operator_metadata_import')
        interruption = CancelledError('synthetic interruption before evidence commit')
        old_count = int(baseline is not None)
        observed = []
        session = db.session()

        def flush_then_interrupt():
            session.flush()
            observed.append(
                (
                    InternalPKIEvidenceBatch.query.count(),
                    InternalPKICertificateInventory.query.count(),
                    audit.count(),
                )
            )
            row = InternalPKICertificateInventory.query.filter_by(component='apiserver').one()
            assert row.evidence_batch_id != baseline
            raise interruption

        monkeypatch.setattr(session, 'commit', flush_then_interrupt)
        with pytest.raises(CancelledError) as raised:
            import_attested_pki_metadata(candidate)

        assert raised.value is interruption
        assert observed == [(old_count + 1, 2 if stage == 'partial-refresh' else 1, old_count + 1)]
        assert not session.in_transaction()
        assert [batch.id for batch in InternalPKIEvidenceBatch.query.all()] == ([baseline] if baseline else [])
        inventory = {row.component: row.evidence_batch_id for row in InternalPKICertificateInventory.query.all()}
        assert inventory == ({'apiserver': baseline, 'ca': baseline} if baseline else {})
        assert [event.target_id for event in audit.all()] == ([baseline] if baseline else [])


def _kubeadm_1364_report() -> dict:
    """Metadata-only synthetic fixture matching the operator-reviewed v1alpha3 shape."""
    families = {
        'admin.conf': 'ca',
        'apiserver': 'ca',
        'apiserver-etcd-client': 'etcd-ca',
        'apiserver-kubelet-client': 'ca',
        'controller-manager.conf': 'ca',
        'etcd-healthcheck-client': 'etcd-ca',
        'etcd-peer': 'etcd-ca',
        'etcd-server': 'etcd-ca',
        'front-proxy-client': 'front-proxy-ca',
        'scheduler.conf': 'ca',
        'super-admin.conf': 'ca',
    }
    return {
        'kind': 'CertificateExpirationInfo',
        'apiVersion': 'output.kubeadm.k8s.io/v1alpha3',
        'certificates': [
            {
                'name': component,
                'expirationDate': '2030-01-01T00:00:00Z',
                'residualTime': 1000000,
                'externallyManaged': False,
                'caName': issuer,
                'missing': False,
            }
            for component, issuer in families.items()
        ],
        'certificateAuthorities': [
            {
                'name': name,
                'expirationDate': '2036-01-01T00:00:00Z',
                'residualTime': 10000000,
                'externallyManaged': False,
                'missing': False,
            }
            for name in ('ca', 'etcd-ca', 'front-proxy-ca')
        ],
    }


def _prepared_kubeadm_manifest(report: dict, *, cluster_id: str | None = None) -> dict:
    return prepare_kubeadm_metadata_manifest(
        report,
        cluster_id=cluster_id or str(uuid4()),
        node_name='desktop-control-plane',
        source_version='v1.36.4',
        collected_at=datetime.now(UTC).isoformat(),
        reference='UAT-PKI-REPORT-001',
    )


def test_kubeadm_1364_adapter_maps_11_leaf_and_3_ca_metadata_without_raw_fields() -> None:
    manifest = _prepared_kubeadm_manifest(_kubeadm_1364_report())
    assert manifest['schema_version'] == 'kaori.internal-pki-evidence.v1'
    assert manifest['coverage_state'] == 'partial'
    assert len(manifest['certificates']) == 14
    assert sum(item['kind'] == 'leaf' for item in manifest['certificates']) == 11
    assert sum(item['kind'] == 'ca' for item in manifest['certificates']) == 3
    assert all(item['not_before'] is None for item in manifest['certificates'])
    assert all(item['externally_managed'] is False for item in manifest['certificates'])
    assert not any('residualTime' in item or 'missing' in item for item in manifest['certificates'])
    components = {item['component']: item for item in manifest['certificates']}
    assert components['apiserver-etcd-client']['issuer'] == 'etcd-ca'
    assert components['front-proxy-client']['issuer'] == 'front-proxy-ca'
    assert components['apiserver']['not_after'] == '2030-01-01T00:00:00Z'
    assert components['ca']['not_after'] == '2036-01-01T00:00:00Z'


@pytest.mark.parametrize(
    ('change', 'reason'),
    (
        (lambda p: p.update({'privateKey': 'forbidden'}), 'source report fields'),
        (lambda p: p.update({'apiVersion': 'output.kubeadm.k8s.io/v1alpha2'}), 'report schema'),
        (lambda p: p['certificates'][0].update({'privateKey': 'forbidden'}), 'metadata fields'),
        (lambda p: p['certificates'][0].update({'missing': True}), 'Missing'),
        (lambda p: p['certificates'][0].update({'caName': 'unreported-ca'}), 'CA is missing'),
        (lambda p: p['certificates'][0].update({'expirationDate': '2030-01-01'}), 'UTC'),
        (lambda p: p['certificates'].append(dict(p['certificates'][0])), 'Duplicate'),
        (lambda p: p['certificateAuthorities'][0].update({'missing': True}), 'Missing'),
    ),
)
def test_kubeadm_1364_adapter_rejects_unsafe_or_ambiguous_source(change, reason: str) -> None:
    report = _kubeadm_1364_report()
    change(report)
    with pytest.raises(PKIEvidenceValidationError, match=reason):
        _prepared_kubeadm_manifest(report)


def test_kubeadm_1364_adapter_fails_closed_for_unverified_tool_version() -> None:
    with pytest.raises(PKIEvidenceValidationError, match='source version'):
        prepare_kubeadm_metadata_manifest(
            _kubeadm_1364_report(),
            cluster_id=str(uuid4()),
            node_name='desktop-control-plane',
            source_version='v1.35.2',
            collected_at=datetime.now(UTC).isoformat(),
            reference='UAT-PKI-REPORT-001',
        )


def test_prepared_kubeadm_1364_manifest_commits_14_source_qualified_rows(
    pki_repository_app,
) -> None:
    with pki_repository_app.app_context():
        cluster_id = str(uuid4())
        db.session.add(Cluster(id=cluster_id, name='Docker Desktop pilot', environment='non-production'))
        db.session.commit()
        manifest = _prepared_kubeadm_manifest(_kubeadm_1364_report(), cluster_id=cluster_id)
        batch, created = import_attested_pki_metadata(manifest)
        assert created is True
        assert batch.record_count == 14
        assert InternalPKIEvidenceBatch.query.count() == 1
        assert InternalPKICertificateInventory.query.count() == 14
        assert AuditEvent.query.filter_by(action='internal_pki_operator_metadata_import').count() == 1
        inventory = get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_per_page': '5'})
        assert inventory['total'] == 14
        assert inventory['pagination']['per_page'] == 5
        assert inventory['pagination']['total_pages'] == 3
        assert all(row['source_kind'] == 'kubeadm_check_expiration' for row in inventory['records'])
        assert inventory['operational']['total'] == 14
        assert inventory['operational']['outside_window'] == 14
        assert inventory['operational']['partial_evidence'] == 14
        assert inventory['operational']['status'] == 'Operator Attested'
        assert inventory['operational']['coverage_label'] == 'Partial Source Evidence'
        # Source provenance and the user-selected filter are distinct: the import
        # reports partial coverage, but an unfiltered inventory must not preselect it.
        assert inventory['filters']['coverage'] == ''
        assert all(record['coverage'] == 'partial' for record in inventory['records'])

        explicitly_partial = get_internal_certificate_inventory_page(
            {'cluster_id': cluster_id, 'cert_coverage': 'partial', 'cert_per_page': '5'}
        )
        assert explicitly_partial['filters']['coverage'] == 'partial'
        assert explicitly_partial['total'] == 14

        cleared = get_internal_certificate_inventory_page(
            {'cluster_id': cluster_id, 'cert_coverage': '', 'cert_per_page': '5'}
        )
        assert cleared['filters']['coverage'] == ''
        assert cleared['total'] == 14
        assert cleared['pagination']['total_pages'] == 3
        assert all(record['coverage'] == 'partial' for record in cleared['records'])

        completed = get_internal_certificate_inventory_page({'cluster_id': cluster_id, 'cert_coverage': 'complete'})
        assert completed['filters']['coverage'] == 'complete'
        assert completed['total'] == 0


def test_prepare_cli_writes_private_metadata_without_committing_database(pki_repository_app, tmp_path) -> None:
    pki_repository_app.cli.add_command(prepare_internal_pki)
    source = tmp_path / 'kubeadm-source.json'
    output = tmp_path / 'manifest.json'
    source.write_text(json.dumps(_kubeadm_1364_report()), encoding='utf-8')
    cluster_id = str(uuid4())
    args = [
        'prepare-internal-pki',
        '--input-file',
        str(source),
        '--output-file',
        str(output),
        '--cluster-id',
        cluster_id,
        '--node-name',
        'desktop-control-plane',
        '--source-version',
        'v1.36.4',
        '--collected-at',
        datetime.now(UTC).isoformat(),
        '--reference',
        'UAT-PKI-REPORT-001',
    ]
    result = pki_repository_app.test_cli_runner().invoke(args=args)
    assert result.exit_code == 0, result.output
    assert output.exists()
    assert output.stat().st_mode & 0o777 == 0o600
    prepared = json.loads(output.read_text(encoding='utf-8'))
    assert prepared['cluster_id'] == cluster_id
    assert len(prepared['certificates']) == 14
    assert 'residualTime' not in output.read_text(encoding='utf-8')
    with pki_repository_app.app_context():
        assert InternalPKIEvidenceBatch.query.count() == 0
        assert InternalPKICertificateInventory.query.count() == 0
    repeated = pki_repository_app.test_cli_runner().invoke(args=args)
    assert repeated.exit_code != 0
    assert 'Cannot read the source or create the private metadata manifest.' in repeated.output
