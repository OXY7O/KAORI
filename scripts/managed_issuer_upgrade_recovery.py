"""Independent one-time managed issuer upgrade, not an operator renewal flow.

The signed plan is bound to the installed Development deployment, exact source,
existing issuer key and three distinct public leaves. Native recovery may create
only absent role/policy objects. It never signs a possession challenge or creates
a key, grant, token or execution authority.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import canonical_statement
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.secrets_pki.issuer_authority import (
    _read_authority_file,
    inspect_signed_authority,
    resolve_deployment_authority,
)
from scripts.devcontainer.managed_issuer_installation import (
    _authority,
    _pending,
    inspection_identity_plan,
    possession_identity_plan,
)

SCHEMA = 'kaori.secrets.managed_issuer_upgrade.v1'


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError('Managed issuer upgrade is not qualified; preserve target.')


@dataclass(slots=True)
class ManagedIssuerUpgradeRecovery:
    cluster: str
    project: str
    source: str
    bundle: dict
    installed_source: str
    mode: str = field(default='managed-install', init=False)
    completed: bool = field(default=False, init=False)

    def validate(self, *, now: datetime | None = None):
        now = now or datetime.now(UTC)
        _require(
            os.getenv('APP_ENV') == 'production'
            and os.getenv('KAORI_LOCAL_ISSUER_RECOVERY') == '1'
            and re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', self.project) is not None
            and re.fullmatch(r'[a-f0-9]{40}', self.source) is not None
            and re.fullmatch(r'[a-f0-9]{40}', self.installed_source) is not None
        )
        pin = _read_authority_file('root.pub')
        _require(pin is not None)
        assert pin is not None
        verified = inspect_signed_authority(canonical_statement(self.bundle), pin, schema=SCHEMA, now=now)
        _require(verified is not None)
        assert verified is not None
        value, issued, expires, _ = verified
        _require(
            set(value)
            == {
                'schema',
                'state',
                'project',
                'source_sha',
                'installed_source_sha',
                'cluster_id',
                'scope',
                'deployment_evidence_ref',
                'key_sha256',
                'certificates',
                'issued_at',
                'expires_at',
            }
            and (value['project'], value['source_sha'], value['installed_source_sha'], value['cluster_id'])
            == (self.project, self.source, self.installed_source, self.cluster)
            and expires - issued <= timedelta(minutes=15)
        )
        scope = CredentialIssuerScope(**value['scope'])
        authority = resolve_deployment_authority(scope, now=now)
        _require(authority is not None)
        assert authority is not None
        binding = authority.transit
        _require(
            scope.provider_key == 'openbao'
            and scope.provider_namespace == ''
            and scope.mount == 'kaori-automation'
            and binding.endpoint == 'https://secret-store:8200'
            and binding.namespace == ''
            and binding.transit_mount == 'kaori-x300-issuer'
            and binding.key_name == 'kubespray-issuer'
            and binding.key_version == 1
            and binding.cluster_id == self.cluster
            and value['key_sha256'] == binding.key_sha256
            and value['deployment_evidence_ref'] == authority.evidence_ref
            and expires <= authority.expires_at
        )
        certs = value['certificates']
        _require(isinstance(certs, dict) and set(certs) == {'owner', 'checker', 'possession'})
        readers = inspection_identity_plan(certs['owner'], certs['checker'])
        possession = possession_identity_plan(readers, certs['possession'])
        return authority, (*readers, possession)

    def plan_fingerprint(self) -> str:
        self.validate()
        return sha256(canonical_statement(self.bundle)).hexdigest()

    def enroll(self, transport, root: str) -> None:
        _require(not self.completed)
        authority, plans = self.validate()
        _require(transport.endpoint == authority.transit.endpoint and transport.namespace == '')
        # Qualify the full cohort before the first write, including a conflicting
        # possession role. Recheck signed plan, cluster and key on every step.
        _authority(transport, root, authority.transit)
        pending = _pending(transport, root, plans)
        for path, payload in pending:
            _require(self.validate() == (authority, plans))
            _authority(transport, root, authority.transit)
            _require((path, payload) in _pending(transport, root, plans))
            bootstrap._write(transport, root, path, payload)
        _require(self.validate() == (authority, plans))
        _authority(transport, root, authority.transit)
        _require(not _pending(transport, root, plans))
        self.completed = True

    def present(self, transport) -> None:
        # Called by the existing independent recovery runner only after root
        # and operator credential retirement. No token or signature output.
        _require(self.completed)
        self.validate()
        _require_current_cluster(transport, cluster_id=self.cluster)
        print(
            'NATIVE_MANAGED_ISSUER_IDENTITIES=PASS; temporary recovery authority retired; existing key preserved.',
            flush=True,
        )
