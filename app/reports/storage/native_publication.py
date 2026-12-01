"""Bounded first publication; not an application runtime or web credential writer.

Only an independently admitted one-shot caller may supply the short-lived
publish token and independently observed cluster identity. No route, task,
token issuer, settings mutation or delivery adapter is registered here.
"""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_credentials import (
    read_exact_material,
    runtime_token,
)
from app.integrations.secrets_management.secrets_pki.providers.report_s3_credential_material import (
    qualify_report_s3_credential_payload,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import REPORT_PUBLISHER_POLICY
from app.reports.storage.openbao_credentials import DATA_PATH, METADATA_PATH

PUBLISH_POLICY = 'kaori-report-storage-publish'


class ReportPublicationRejected(SecretProviderError):
    """No material write was attempted."""


class ReportPublicationUncertain(SecretProviderError):
    """A write was attempted; preserve native state and inspect independently."""


@dataclass(frozen=True, slots=True)
class ReportPublicationEvidence:
    cluster_id: str
    version: int


def publish_first_report_material(
    transport: KV2HTTPTransport,
    *,
    token: str,
    cluster_id: str,
    payload: object,
    policy: str = PUBLISH_POLICY,
) -> ReportPublicationEvidence:
    """CAS-zero create and exact readback; never overwrite an existing path.

    Policy contents and issuer custody must have been independently admitted
    before this call. Token policy-name checks alone are not ACL proof.
    Neither the input pair nor the token is returned, persisted or logged.
    Any exception after the write attempt is an uncertain outcome, never an
    invitation to retry, delete a native version, or activate S3.
    """
    try:
        if str(UUID(cluster_id)) != cluster_id or transport.namespace or not token or policy not in (PUBLISH_POLICY, REPORT_PUBLISHER_POLICY):
            raise ValueError('Invalid publication target')
        pair = qualify_report_s3_credential_payload(payload)
        _require_current_cluster(transport, cluster_id=cluster_id)
        runtime_token(transport, token, policy=policy)
        code, body = transport._request('/v1/' + METADATA_PATH, token=token)
        if code != 404 or body.get('data') is not None:
            raise ValueError('Report native path is not virgin')
        _require_current_cluster(transport, cluster_id=cluster_id)
        runtime_token(transport, token, policy=policy)
    except Exception:
        raise ReportPublicationRejected('Report publication preflight rejected; no material write attempted.') from None

    try:
        code, body = transport._request(
            '/v1/' + DATA_PATH,
            method='POST',
            token=token,
            payload={'options': {'cas': 0}, 'data': payload},
        )
        data = body.get('data')
        if code != 200 or not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
            raise ValueError('Unconfirmed native write')
        actual = read_exact_material(
            transport,
            token,
            1,
            cluster_id,
            data_path=DATA_PATH,
            metadata_path=METADATA_PATH,
            qualify=qualify_report_s3_credential_payload,
        )
        if actual != pair:
            raise ValueError('Exact readback differs')
        runtime_token(transport, token, policy=policy)
        _require_current_cluster(transport, cluster_id=cluster_id)
        return ReportPublicationEvidence(cluster_id=cluster_id, version=1)
    except Exception:
        raise ReportPublicationUncertain(
            'Report publication attempted; preserve native state, do not retry or activate.'
        ) from None
