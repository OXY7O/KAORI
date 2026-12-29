"""Exact technical-purpose OpenBao Transit custody port.

The independent deployment installs the six named JWT/Transit purposes
through the existing approved provisioner. A protected current owner must
rederive the exact permitted statement from the qualified installation
and provider evidence. This candidate does not register a signer, create
keys, use an ambient token, export private material or enable execution.
"""

from __future__ import annotations

import base64
import json
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement, verify_statement
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.remote_technical_result_key import qualify_attempt_window
from app.infrastructure_automation.source import AutomationPilotDenied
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
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessInstallation, _pin_valid

_ROLE_PURPOSES = {
    'appointment': 'technical-appointment',
    'dns-policy': 'technical-dns-policy',
    'witness:dns_resolution': 'technical-dns',
    'witness:network_path_policy': 'technical-network',
    'witness:privileged_identity': 'technical-privilege',
    'witness:independent_clock_reference': 'technical-clock',
}
_ROLE_SCHEMAS = {
    'appointment': (
        'kaori.automation.combined_technical_observer_appointment.v1',
        'combined_technical_observer_appointment',
    ),
    'dns-policy': ('kaori.automation.combined_provider_dns_policy.v1', 'independently_reviewed_provider_dns_policy'),
    'witness:independent_clock_reference': (
        'kaori.automation.combined_technical_clock_reference.v1',
        'independent_clock_reference',
    ),
    **{
        f'witness:{p}': ('kaori.automation.combined_technical_independent_witness.v1', p)
        for p in ('dns_resolution', 'network_path_policy', 'privileged_identity')
    },
}


def _deny():
    return AutomationPilotDenied('Independent technical native custody refused')


class NativeTechnicalCustodyPort:
    """Narrow fixed role port, available only inside its protected operator.

    read_authorized_statement independently rederives current exact bytes
    (including provider observation or policy); it is not a free-form UI
    action. Recheck before and after Transit, never retry a lost result.
    """

    def __init__(
        self,
        *,
        installation,
        role,
        workload_public_sha256,
        binding,
        not_before,
        not_after,
        read_current,
        read_authorized_statement,
        clock,
        base_context_fingerprint=None,
    ):
        self.installation = installation
        self.role = role
        self.workload_public_sha256 = workload_public_sha256
        self.binding = binding
        self.not_before = not_before
        self.not_after = not_after
        self.read_current = read_current
        self.read_authorized_statement = read_authorized_statement
        self.clock = clock
        self.base_context_fingerprint = base_context_fingerprint

    def sign(self, statement: bytes) -> bytes:
        try:
            installed = self.installation
            role = self.role
            now = self.clock()
            if (
                type(installed) is not NativeWitnessInstallation
                or role not in _ROLE_PURPOSES
                or not _digest(self.workload_public_sha256)
                or type(statement) is not bytes
                or not 0 < len(statement) <= 32768
                or not self.not_before <= now < self.not_after <= installed.expires_at
            ):
                raise _deny()
            pin = dict(installed.pins).get(role)
            if not _pin_valid(pin):
                raise _deny()
            payload = json.loads(statement)
            schema, purpose = _ROLE_SCHEMAS[role]
            if (
                type(payload) is not dict
                or canonical_statement(payload) != statement
                or payload.get('schema') != schema
                or payload.get('purpose') != purpose
            ):
                raise _deny()
            issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
            if not self.not_before <= issued <= now < expires <= self.not_after:
                raise _deny()
            if role == 'dns-policy':
                if (
                    self.binding is not None
                    or not _digest(self.base_context_fingerprint)
                    or payload.get('base_context_fingerprint') != self.base_context_fingerprint
                    or payload.get('connection_id') != installed.scope.connection_id
                    or payload.get('execution_authorized') is not False
                    or payload.get('mutation_authorized') is not False
                ):
                    raise _deny()
            else:
                qualify_attempt_window(self.not_before, self.not_after, now)
                if (
                    type(self.binding) is not CombinedTechnicalResultBinding
                    or (self.binding.connection_id, self.binding.source_review_fingerprint, self.binding.ee_digest)
                    != (
                        installed.scope.connection_id,
                        installed.scope.source_review_fingerprint,
                        installed.scope.ee_digest,
                    )
                    or canonical_statement({'binding': payload.get('binding')})
                    != canonical_statement({'binding': self.binding.statement()})
                ):
                    raise _deny()
                if role == 'appointment':
                    expected = {
                        r.split(':', 1)[1]: {'public_key': p.public_key.hex(), 'authority_ref': p.authority_ref}
                        for r, p in installed.pins
                        if r.startswith('witness:')
                    }
                    if (
                        payload.get('pins') != expected
                        or payload.get('execution_authorized') is not False
                        or payload.get('mutation_authorized') is not False
                    ):
                        raise _deny()
                elif (
                    payload.get(
                        'authority_ref' if role != 'witness:independent_clock_reference' else 'reference_authority_ref'
                    )
                    != pin.authority_ref
                ):
                    raise _deny()

            def current():
                timestamp = self.clock()
                if (
                    not now <= timestamp < expires
                    or self.read_current() != installed
                    or self.read_authorized_statement() != statement
                    or not installed.issued_at <= timestamp < installed.expires_at
                ):
                    raise _deny()
                return timestamp

            current()
            native_purpose = _ROLE_PURPOSES[role]
            _, _, mount, key = worker_custody_contract(installed.scope.project, native_purpose)
            transport, token = acquire_worker_custody_token(
                project=installed.scope.project,
                purpose=native_purpose,
                cluster_id=installed.scope.cluster,
                expected_public_sha256=self.workload_public_sha256,
            )
            binding = TransitIssuerBinding(
                'openbao',
                'https://secret-store:8200',
                installed.scope.cluster,
                '',
                mount,
                key,
                1,
                sha256(pin.public_key).hexdigest(),
            )

            def verify_native():
                _require_current_cluster(transport, cluster_id=installed.scope.cluster)
                status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
                if status != 200 or qualify_transit_public_key(response.get('data'), binding) != pin.public_key:
                    raise _deny()

            verify_native()
            current()
            status, response = transport._request(
                f'/v1/{mount}/sign/{key}',
                method='POST',
                token=token,
                payload={'input': base64.b64encode(statement).decode('ascii'), 'key_version': 1},
            )
            data = response.get('data') if status == 200 else None
            signature = (
                decode_transit_signature(data.get('signature'), key_version=1) if isinstance(data, dict) else None
            )
            verify_native()
            final = current()
            if signature is None or not verify_statement(
                statement,
                issued_at=issued,
                expires_at=expires,
                signature=signature,
                verification_key=Ed25519PublicKey.from_public_bytes(pin.public_key),
                now=final,
            ):
                raise _deny()
            return signature
        except Exception:
            raise _deny() from None
