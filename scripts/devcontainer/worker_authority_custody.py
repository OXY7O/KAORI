"""Independent deployment-side OpenBao custody ports for the existing controller.

Only the separately administered custodian may mount the purpose workload
identity. The provider signs an exact independently authorized statement, using
the existing native JWT and Transit contracts. No key provisioning, export,
generic signing endpoint, application token or execution authority.
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.kubernetes.source_policy import (
    ANSIBLE_CORE_VERSION,
    ANSIBLE_RUNNER_VERSION,
    SOURCE_CANDIDATE_SHA,
)
from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, REMOTE_OPERATION
from app.infrastructure_automation.remote_runtime_measurement import _time
from app.infrastructure_automation.remote_worker_review import _WORKER
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer.worker_authority_controller import AuthorityPolicy, CustodianSignature, _policy_valid, _utc


def _selector_qualified(policy: AuthorityPolicy, purpose: str, selector: dict) -> bool:
    common = {
        'repository',
        'remote_candidate_sha',
        'execution_environment_digest',
        'ansible_core_version',
        'ansible_runner_version',
        'queue',
        'worker_identity',
        'connection_id',
        'inventory_fingerprint',
        'host_registry_fingerprint',
    }
    if (
        selector.get('repository') != 'OXY7O/kaori-operations'
        or selector.get('remote_candidate_sha') != REMOTE_CANDIDATE_SHA
        or selector.get('ansible_core_version') != ANSIBLE_CORE_VERSION
        or selector.get('ansible_runner_version') != ANSIBLE_RUNNER_VERSION
        or selector.get('queue') != 'automation'
        or type(selector.get('worker_identity')) is not str
        or _WORKER.fullmatch(selector['worker_identity']) is None
        or type(selector.get('connection_id')) is not int
        or selector['connection_id'] <= 0
        or type(selector.get('execution_environment_digest')) is not str
        or re.fullmatch(r'sha256:[a-f0-9]{64}', selector['execution_environment_digest']) is None
    ):
        return False
    if purpose == 'review':
        extra = {'source_review_fingerprint', 'committed_profile_sha', 'actor_id', 'target_review_fingerprint'}
        hashes = (
            'inventory_fingerprint',
            'host_registry_fingerprint',
            'source_review_fingerprint',
            'target_review_fingerprint',
        )
        actors = (selector.get('actor_id'),)
        if selector.get('committed_profile_sha') != SOURCE_CANDIDATE_SHA:
            return False
    else:
        extra = {
            'operation',
            'profile_sha',
            'runtime_identity',
            'maker_id',
            'checker_id',
            'request_fingerprint',
            'acknowledgement_fingerprint',
            'access_fingerprint',
        }
        hashes = (
            'inventory_fingerprint',
            'host_registry_fingerprint',
            'request_fingerprint',
            'acknowledgement_fingerprint',
            'access_fingerprint',
            'runtime_identity',
        )
        actors = (selector.get('maker_id'), selector.get('checker_id'))
        if selector.get('profile_sha') != SOURCE_CANDIDATE_SHA or selector.get('operation') != REMOTE_OPERATION:
            return False
    return (
        set(selector) == common | extra
        and all(type(selector.get(k)) is str and re.fullmatch(r'[a-f0-9]{64}', selector[k]) is not None for k in hashes)
        and all(
            type(a) is int
            and a > 0
            and a not in (policy.reviewer_id, policy.observer_id, policy.provenance_verifier_id, policy.custodian_id)
            for a in actors
        )
        and len(set(actors)) == len(actors)
    )


class OpenBaoWorkerCustody:
    """Purpose-specific authenticated port supplied by the independent custodian.

    The authorization callback must read the custodian's independent current
    deployment policy and exact approved statement, never maker/checker or
    application values alone. Only the existing controller consumes the result.
    """

    def __init__(
        self,
        *,
        policy: AuthorityPolicy,
        cluster_id: str,
        purpose: Literal['review', 'measurement'],
        key_version: int,
        workload_public_sha256: str,
        authorize_statement: Callable[[AuthorityPolicy, Literal['review', 'measurement'], bytes], bool],
        clock: Callable[[], datetime],
    ) -> None:
        self._policy = policy
        self._cluster_id = cluster_id
        self._purpose = purpose
        self._key_version = key_version
        self._workload_public_sha256 = workload_public_sha256
        self._authorize_statement = authorize_statement
        self._clock = clock

    def sign(self, statement: bytes) -> CustodianSignature:
        try:
            policy, purpose = self._policy, self._purpose
            now = self._clock()
            if (
                not _policy_valid(policy)
                or purpose not in ('review', 'measurement')
                or type(statement) is not bytes
                or not 0 < len(statement) <= 16384
                or not _utc(now)
                or type(self._key_version) is not int
                or self._key_version < 1
                or type(self._workload_public_sha256) is not str
                or re.fullmatch(r'[a-f0-9]{64}', self._workload_public_sha256) is None
            ):
                raise ValueError
            payload = json.loads(statement)
            if type(payload) is not dict or canonical_statement(payload) != statement:
                raise ValueError
            pin = policy.review_root if purpose == 'review' else policy.runtime_root
            common = {
                'schema',
                'state',
                'selector',
                'provenance_evidence_ref',
                'target_authority_ref',
                'issued_at',
                'expires_at',
            }
            if purpose == 'review':
                schema = 'kaori.automation.remote_worker_review.v1'
                extra = {'reviewer_id'}
                if type(payload.get('reviewer_id')) is not int or payload['reviewer_id'] != policy.reviewer_id:
                    raise ValueError
                maximum = timedelta(hours=1)
            else:
                schema = 'kaori.automation.remote_runtime_measurement.v1'
                extra = {'measurer_id', 'measured_at', 'measured_image_digest', 'measurement_evidence_ref'}
                if type(payload.get('measurer_id')) is not int or payload['measurer_id'] != policy.observer_id:
                    raise ValueError
                maximum = timedelta(minutes=5)
            if (
                set(payload) != common | extra
                or payload['schema'] != schema
                or payload['state'] != 'active'
                or type(payload['selector']) is not dict
                or not _selector_qualified(policy, purpose, payload['selector'])
                or any(
                    type(payload[k]) is not str or re.fullmatch(r'[a-f0-9]{64}', payload[k]) is None
                    for k in ('provenance_evidence_ref', 'target_authority_ref')
                )
            ):
                raise ValueError
            issued, expires = _time(payload['issued_at']), _time(payload['expires_at'])
            if issued is None or expires is None or not issued <= now < expires or expires - issued > maximum:
                raise ValueError
            if purpose == 'measurement':
                measured = _time(payload['measured_at'])
                if (
                    measured is None
                    or not measured <= issued <= now < expires <= measured + timedelta(seconds=60)
                    or payload['measured_image_digest'] != payload['selector'].get('execution_environment_digest')
                    or type(payload['measurement_evidence_ref']) is not str
                    or re.fullmatch(r'[a-f0-9]{64}', payload['measurement_evidence_ref']) is None
                ):
                    raise ValueError

            def current() -> datetime:
                timestamp = self._clock()
                if (
                    not _utc(timestamp)
                    or not now <= timestamp < expires
                    or self._authorize_statement(policy, purpose, statement) is not True
                ):
                    raise ValueError
                return timestamp

            current()
            _, _, mount, key = worker_custody_contract(policy.project, purpose)
            transport, token = acquire_worker_custody_token(
                project=policy.project,
                purpose=purpose,
                cluster_id=self._cluster_id,
                expected_public_sha256=self._workload_public_sha256,
            )
            binding = TransitIssuerBinding(
                'openbao',
                'https://secret-store:8200',
                self._cluster_id,
                '',
                mount,
                key,
                self._key_version,
                sha256(pin).hexdigest(),
            )

            def verify_native_pin() -> None:
                _require_current_cluster(transport, cluster_id=self._cluster_id)
                status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
                if status != 200 or qualify_transit_public_key(response.get('data'), binding) != pin:
                    raise ValueError

            verify_native_pin()
            current()
            status, response = transport._request(
                f'/v1/{mount}/sign/{key}',
                method='POST',
                token=token,
                payload={'input': base64.b64encode(statement).decode('ascii'), 'key_version': self._key_version},
            )
            data = response.get('data') if status == 200 else None
            signature = (
                decode_transit_signature(data.get('signature'), key_version=self._key_version)
                if isinstance(data, dict)
                else None
            )
            verify_native_pin()
            final = current()
            if signature is None or not verify_statement(
                statement,
                issued_at=issued,
                expires_at=expires,
                signature=signature,
                verification_key=Ed25519PublicKey.from_public_bytes(pin),
                now=final,
            ):
                raise ValueError
            return CustodianSignature(policy.custodian_id, signature)
        except Exception:
            raise ValueError('Independent native worker custody refused.') from None
