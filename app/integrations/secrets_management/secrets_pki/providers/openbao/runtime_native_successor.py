"""Native adapter for the independently admitted disposable successor boundary.

This module is not registered as a Flask command, runtime resolver or scheduler.
The trusted operator owns exact ACL comparison, identity admission, target
isolation and lifecycle exclusion before calling it. No cutover or retirement.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
    SecretProviderError,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.client import OpenBaoClient
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry import (
    _REF,
    _ROLE_PATHS,
    RuntimeExpiryObservation,
    _printable,
    observe_runtime_expiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_expiry_collector import (
    _DEVELOPMENT_SCOPES,
    ConsumerExpiry,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_issuer_admission import (
    _authority,
    inspect_issuer_candidate,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_successor_custody import (
    IssuedDelivery,
    StagedGeneration,
    SuccessorStagingEvidence,
    stage_file_successors,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_operator_token,
)


def _deny() -> SecretProviderError:
    return SecretProviderError('Native successor issuance or verification is unqualified; reconcile pending custody.')


def _metadata(consumer: str, ref: str) -> dict[str, str]:
    return {'kaori_consumer': consumer, 'kaori_delivery_ref': ref}


class NativeRuntimeIssuer:
    """Exact scoped native request adapter, with no implicit retries."""

    def __init__(self, *, scope: str, cluster_id: str, issuer_token: str, inspection_token: str) -> None:
        try:
            if (
                scope not in _DEVELOPMENT_SCOPES
                or not _printable(issuer_token)
                or not _printable(inspection_token)
                or hmac.compare_digest(issuer_token, inspection_token)
            ):
                raise _deny()
            inspect_issuer_candidate(scope=scope, cluster_id=cluster_id, token=issuer_token)
            self._scope = scope
            self._cluster_id = cluster_id
            self._issuer_token = issuer_token
            self._inspection_token = inspection_token
            self._transport = KV2HTTPTransport(
                endpoint='https://secret-store:8200',
                policy=KV2TransportPolicy(
                    provider_label=OpenBaoClient.provider_label,
                    allowed_origins_env=OpenBaoClient.allowed_origins_env,
                    ca_bundle_env=OpenBaoClient.ca_bundle_env,
                ),
            )
        except Exception:
            raise _deny() from None

    def _require(self, consumer: str, ref: str) -> str:
        if consumer not in _DEVELOPMENT_SCOPES[self._scope] or not _REF.fullmatch(ref):
            raise _deny()
        _require_current_cluster(self._transport, cluster_id=self._cluster_id)
        _authority(self._transport, self._scope, self._issuer_token)
        return '/v1/auth/' + _ROLE_PATHS[self._scope]

    def issue(self, consumer: str, ref: str) -> IssuedDelivery:
        """Exactly one native issuance request. Caller has already persisted intent."""
        try:
            role = self._require(consumer, ref)
            # Requalify role before issuing, not just once at batch startup.
            inspect_issuer_candidate(scope=self._scope, cluster_id=self._cluster_id, token=self._issuer_token)
            code, response = self._transport._request(
                role + '/secret-id',
                method='POST',
                token=self._issuer_token,
                payload={'metadata': json.dumps(_metadata(consumer, ref), sort_keys=True, separators=(',', ':'))},
            )
            data = response.get('data')
            if (
                code != 200
                or not isinstance(data, dict)
                or not _printable(data.get('secret_id'))
                or not _printable(data.get('secret_id_accessor'))
            ):
                raise _deny()
            # Return immediately for protected custody. Any ambiguous response
            # is reconciled via the durable request reference and native audit.
            return IssuedDelivery(data['secret_id'], data['secret_id_accessor'])
        except Exception:
            raise _deny() from None

    def verify(self, consumer: str, ref: str, delivery: IssuedDelivery) -> RuntimeExpiryObservation:
        """Compare exact native accessor metadata, then independently observe SecretID expiry."""
        try:
            role = self._require(consumer, ref)
            code, response = self._transport._request(
                role + '/secret-id-accessor/lookup',
                method='POST',
                token=self._issuer_token,
                payload={'secret_id_accessor': delivery.accessor},
            )
            data = response.get('data')
            if (
                code != 200
                or not isinstance(data, dict)
                or data.get('metadata') != _metadata(consumer, ref)
                or not isinstance(data.get('secret_id_accessor'), str)
                or not data['secret_id_accessor'].isascii()
                or not hmac.compare_digest(data['secret_id_accessor'], delivery.accessor)
            ):
                raise _deny()
            return observe_runtime_expiry(
                scope=self._scope,
                cluster_id=self._cluster_id,
                delivery_ref=ref,
                secret_id=delivery.secret_id,
                token=self._inspection_token,
                expected_accessor=delivery.accessor,
            )
        except Exception:
            raise _deny() from None


def stage_native_file_successors(
    *,
    root: Path,
    scope: str,
    cluster_id: str,
    evidence: SuccessorStagingEvidence,
    issuer_token: str,
    inspection_token: str,
) -> StagedGeneration:
    """Bind native adapters to the existing create-only pending custody helper.

    Only an independently approved disposable operator may call this entry
    point. Neither the identity/ACL approval nor actual delivery bindings
    can be established by a caller passing syntactically valid arguments.
    """
    if scope not in ('report', 'archive', 'ldap-1'):
        raise _deny()
    adapter = NativeRuntimeIssuer(
        scope=scope,
        cluster_id=cluster_id,
        issuer_token=issuer_token,
        inspection_token=inspection_token,
    )
    return stage_file_successors(
        root=root,
        scope=scope,
        cluster_id=cluster_id,
        evidence=evidence,
        issue=adapter.issue,
        verify=adapter.verify,
    )


def stage_workload_file_successors(
    *,
    root: Path,
    scope: str,
    cluster_id: str,
    expected: Mapping[str, str],
    prior: tuple[ConsumerExpiry, ...],
    prior_accessors: Mapping[str, str],
    execution_budget: timedelta,
) -> StagedGeneration:
    """Same durable staging boundary, no caller-supplied native bearer tokens.

    A separately admitted operator job mounts only the exact independent
    issuer and inspection keys. Acquire fresh tokens for the bounded batch;
    interruption preserves the existing pending intent for reconciliation.
    """
    if scope not in ('report', 'archive', 'ldap-1'):
        raise _deny()
    return stage_native_file_successors(
        root=root,
        scope=scope,
        cluster_id=cluster_id,
        evidence=SuccessorStagingEvidence(
            expected=expected,
            prior=prior,
            prior_accessors=prior_accessors,
            execution_budget=execution_budget,
        ),
        issuer_token=acquire_operator_token(authority=scope, cluster_id=cluster_id),
        inspection_token=acquire_operator_token(authority='inspection', cluster_id=cluster_id),
    )
