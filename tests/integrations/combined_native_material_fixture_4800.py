"""Disposable public issuer/credential-selection seed for closed material marker QA.

No real provider credential, host, signer or material. The synthetic root and
issuer key are discarded after deriving public signed deployment evidence.
The exact signed receipt must be read independently from the fixed readonly
issuer authority directory by parent, owner and reviewer.
"""

import base64
import json
import os
import re
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.access.scope_policy import CredentialIssuerScope
from app.common.credential_version_proof import (
    CredentialVersionSelector,
    ProviderCredentialVersionSelector,
    canonical_statement,
)
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
from app.secrets_pki.issuer_authority import deployment_identity_ref, inspect_signed_authority
from tests.integrations.combined_prepared_roles_native_4800 import require


def make_public_seed(cluster, now):
    """Pure synthetic fixture metadata; no provider operation."""
    require(re.fullmatch(r'[a-f0-9-]{36}', cluster) is not None and now.utcoffset() == timedelta(0))
    root = Ed25519PrivateKey.generate()
    issuer = Ed25519PrivateKey.generate()
    issuer_key_ref = sha256(issuer.public_key().public_bytes_raw()).hexdigest()
    transit = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', cluster, '', 'transit', 'fixture-issuer', 1, issuer_key_ref
    )
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', '0' * 64)
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    payload = {
        'schema': 'kaori.secrets.issuer_deployment.v1',
        'state': 'active',
        'scope': asdict(scope),
        'transit': asdict(transit),
        'key_sha256': issuer_key_ref,
        'source_owner_id': 1,
        'checker_id': 2,
        'issued_at': (now - timedelta(seconds=5)).isoformat(),
        'expires_at': (now + timedelta(minutes=15)).isoformat(),
    }
    pin = root.public_key().public_bytes_raw().hex().encode('ascii')
    receipt = canonical_statement({'payload': payload, 'signature': root.sign(canonical_statement(payload)).hex()})
    checked = inspect_signed_authority(receipt, pin, schema=payload['schema'], now=now)
    require(checked is not None)
    path = 'ssh-enrollment/' + str(uuid4())
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        1,
        str(uuid4()),
        1,
        CredentialVersionSelector(
            1, '', 'kaori-automation', sha256(path.encode()).hexdigest(), 1, (now - timedelta(days=1)).isoformat()
        ),
    )
    members = []
    for i in range(1, 4):
        public = (
            Ed25519PrivateKey.generate()
            .public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode('ascii')
        )
        members.append(
            {
                'assignment': i,
                'asset_id': f'00000000-0000-4000-8000-00000000000{i}',
                'local_id': str(uuid4()),
                'remote_id': str(uuid4()),
                'public_key': public,
                'host_key_digest': 'sha256:' + sha256(base64.b64decode(public.split()[1], validate=True)).hexdigest(),
            }
        )
    return (
        {'root.pub': pin, f'deployment-{scope.deployment_ref}.json': receipt},
        {
            'scope': asdict(scope),
            'selector': asdict(selector),
            'path': path,
            'issuer_evidence_ref': checked[3],
            'members': members,
        },
    )


def seed_public_issuer(cluster):
    """One generated empty fixture volume only, mounted to this fixed path."""
    folder = Path('/fixture-issuer')
    require(os.geteuid() == 0 and folder.is_dir() and not list(folder.iterdir()))
    files, witness = make_public_seed(cluster, datetime.now(UTC))
    for name, body in files.items():
        target = folder / name
        require(target.parent == folder and not target.exists())
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
    folder.chmod(0o755)
    return witness


def selfcheck():
    """Synthetic signed receipt and exact native selector only."""
    from app.secrets_pki.issuer_authority import DeploymentAuthority
    from app.secrets_pki.native_credential_reader import NativeCredentialSelection, _paths

    now = datetime.now(UTC)
    files, witness = make_public_seed(str(uuid4()), now)
    scope = CredentialIssuerScope(**witness['scope'])
    receipt = files['deployment-' + scope.deployment_ref + '.json']
    payload, issued, expires, ref = inspect_signed_authority(
        receipt, files['root.pub'], schema='kaori.secrets.issuer_deployment.v1', now=now
    )
    require(ref == witness['issuer_evidence_ref'])
    deployment = DeploymentAuthority(scope, TransitIssuerBinding(**payload['transit']), 1, 2, issued, expires, ref)
    wire = witness['selector']
    selector = ProviderCredentialVersionSelector(
        **{**wire, 'credential': CredentialVersionSelector(**wire['credential'])}
    )
    metadata, data, _policy = _paths(NativeCredentialSelection(selector, deployment, witness['path']))
    require(
        metadata.startswith('kaori-automation/metadata/ssh-enrollment/')
        and data.startswith('kaori-automation/data/ssh-enrollment/')
    )
    require(len({m['local_id'] for m in witness['members']} | {m['remote_id'] for m in witness['members']}) == 6)
    print('DISPOSABLE_SYNTHETIC_PUBLIC_ISSUER_SELECTOR=PASS')


def seed_six_policies(witness, *, actor, checker, connection, now, until):
    """Real disposable PostgreSQL seed only, not a grant to a real host."""
    from app.extensions.db import db
    from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision

    require((actor, checker, connection) == (1, 2, 2) and now < until)
    members = witness['members']
    require(len(members) == 3 and len({m['local_id'] for m in members} | {m['remote_id'] for m in members}) == 6)
    with db.session.begin():
        for member in members:
            for identity, active in ((member['local_id'], True), (member['remote_id'], False)):
                policy = ScopeAccessPolicy(
                    id=identity,
                    principal_user_id=actor,
                    permission_key='secrets_pki.use_automation_credential',
                    integration_instance_id=connection,
                    scope_level='automation_credential',
                    provider_namespace='',
                    mount='fixture',
                    current_revision=1,
                )
                revision = ScopeAccessPolicyRevision(
                    policy=policy,
                    revision_number=1,
                    lifecycle_status='active' if active else 'draft',
                    effective_from=now - timedelta(seconds=20),
                    effective_until=until,
                    requested_by_user_id=actor,
                    approved_by_user_id=checker if active else None,
                    approved_at=now - timedelta(seconds=10) if active else None,
                    change_reason='operational_access',
                    credential_evidence_ref='c' * 64 if active else None,
                )
                db.session.add_all((policy, revision))


def install_material_witness(raw, target):
    """Inline fixture-only upstream context/credential witness in the native owner role.

    Actual canonical owner/reviewer transport, transaction, six SQL revision
    writes, marker, proof verification and material public decoder remain
    unchanged. Remove before any production integration. No provider call.
    """
    import json
    from dataclasses import replace
    from datetime import datetime
    from hashlib import sha256

    from sqlalchemy import select

    from app.access.scope_policy import CredentialIssuerScope, lock_explicit_permissions
    from app.bootstrap.remote_ssh_material_operator import MaterialHost
    from app.common.credential_version_proof import (
        CredentialVersionSelector,
        ProviderCredentialVersionSelector,
        canonical_statement,
    )
    from app.extensions.db import db
    from app.infrastructure_automation import remote_combined_technical_material as material
    from app.infrastructure_automation import remote_combined_technical_replacement as replacement
    from app.infrastructure_automation.remote_combined_technical_controller import current_combined_worker
    from app.infrastructure_automation.remote_credential_readback import _ReplacementReadback
    from app.infrastructure_automation.remote_credential_transition import _ReplacementMember
    from app.models.scope_access import ScopeAccessPolicy, ScopeAccessPolicyRevision
    from app.secrets_pki.issuer_authority import resolve_deployment_authority
    from app.secrets_pki.native_credential_reader import NativeCredentialSelection

    data = json.loads(raw)
    witness = data['material']
    until = datetime.fromisoformat(data['expires_at'])
    assert (data['actor'], data['checker'], data['connection']) == (1, 2, 2)
    members = witness['members']
    assert len(members) == 3 and len({m['local_id'] for m in members} | {m['remote_id'] for m in members}) == 6

    def rows(identity, rev, status, now):
        policy = db.session.get(ScopeAccessPolicy, identity, with_for_update=True, populate_existing=True)
        assert policy is not None and policy.current_revision == rev and policy.principal_user_id == 1
        assert policy.permission_key == 'secrets_pki.use_automation_credential' and policy.integration_instance_id == 2
        revision = db.session.execute(
            select(ScopeAccessPolicyRevision)
            .where(ScopeAccessPolicyRevision.policy_id == identity, ScopeAccessPolicyRevision.revision_number == rev)
            .with_for_update(of=ScopeAccessPolicyRevision)
            .execution_options(populate_existing=True)
        ).scalar_one()
        assert revision.lifecycle_status == status and revision.effective_from <= now < revision.effective_until
        return policy, revision

    def permissions(binding, authority, now):
        assert replacement._transaction() and now < until
        assert (binding.actor_id, binding.connection_id, authority.evidence.checker_id) == (1, 2, 2)
        assert lock_explicit_permissions(
            1, {'secrets_pki.use_automation_credential', 'secrets_pki.view', 'inventory.view', 'jobs.execute'}
        )
        assert lock_explicit_permissions(2, {'roles.manage', 'users.manage'})

    def review(*, binding, targets, authority, started, now):
        permissions(binding, authority, now)
        prior = target(actor_id=1, connection_id=2, now=now, source=authority.source)
        assert (
            prior is not None
            and prior.targets == targets
            and prior.context_fingerprint == binding.target_review_fingerprint
        )
        expires = started.attempt.consumed.expires_at
        assert now < expires <= min(until, prior.expires_at, authority.evidence.authority_not_after)
        prior = replace(prior, expires_at=expires)
        values = []
        for m in members:
            _local, local = rows(m['local_id'], 1, 'active', now)
            _remote, remote = rows(m['remote_id'], 1, 'draft', now)
            assert local.credential_evidence_ref == 'c' * 64 and remote.credential_evidence_ref is None
            assert expires <= min(local.effective_until, remote.effective_until)
            fp = sha256(
                canonical_statement(
                    {'fixture_member': m['assignment'], 'local': m['local_id'], 'remote': m['remote_id']}
                )
            ).hexdigest()
            values.append(
                _ReplacementMember(m['asset_id'], m['assignment'], m['local_id'], 1, m['remote_id'], 1, fp, expires)
            )
        values = tuple(values)
        fingerprint = sha256(
            canonical_statement(replacement._review_material(binding, prior, values, expires))
        ).hexdigest()
        return replacement.CombinedCredentialReplacementReview(prior, values, fingerprint, expires)

    def readback(review, binding, authority, started, now):
        permissions(binding, authority, now)
        assert review.expires_at == started.attempt.consumed.expires_at and now < review.expires_at
        expected = {(m['asset_id'], m['assignment'], m['local_id'], m['remote_id']) for m in members}
        actual = {(m.asset_id, m.assignment_id, m.local_policy_id, m.remote_policy_id) for m in review.members}
        assert actual == expected
        values = []
        for m in review.members:
            _local, local = rows(m.local_policy_id, 2, 'revoked', now)
            _remote, remote = rows(m.remote_policy_id, 2, 'active', now)
            assert remote.approved_by_user_id == 2 and remote.credential_evidence_ref == 'c' * 64
            values.append(
                {
                    'member': m.assignment_id,
                    'local': local.revision_number,
                    'remote': remote.revision_number,
                    'status': remote.lifecycle_status,
                }
            )
        fp = sha256(canonical_statement({'fixture_replacement': review.fingerprint, 'rows': values})).hexdigest()
        return _ReplacementReadback(fp, review.expires_at)

    def replaced(*, prior, source, now, replacement_expires_at):
        assert now < replacement_expires_at == prior.expires_at and prior.source_revision == source.revision
        return prior

    def plan(*, binding, targets, read_current, start, now):
        authority = read_current()
        assert authority is not None and authority.replacement_evidence is not None
        permissions(binding, authority, now)
        proof = authority.replacement_evidence
        assert (
            current_combined_worker(binding=binding, targets=targets, read_current=read_current, start=start, now=now)
            == proof.started
        )
        assert (
            replacement.current_combined_replacement(
                binding=binding, targets=targets, authority=authority, proof=proof, now=now
            )
            is not None
        )
        scope = CredentialIssuerScope(**witness['scope'])
        deployment = resolve_deployment_authority(scope, now=now)
        assert deployment is not None and deployment.evidence_ref == witness['issuer_evidence_ref']
        row = witness['selector']
        selector = ProviderCredentialVersionSelector(
            **{**row, 'credential': CredentialVersionSelector(**row['credential'])}
        )
        native = NativeCredentialSelection(selector, deployment, witness['path'])
        context = proof.review.predecessor.context
        by_asset = {m['asset_id']: m for m in members}
        policies = {m.asset_id: m for m in proof.review.members}
        hosts = []
        for t in targets:
            member = by_asset[t.asset_id]
            policy = policies[t.asset_id]
            inventory = context.inventory()[t.asset_id]
            hosts.append(
                MaterialHost(
                    t.alias,
                    t.asset_id,
                    inventory['address'],
                    inventory['ssh_port'],
                    member['public_key'],
                    member['host_key_digest'],
                    policy.remote_policy_id,
                    policy.remote_revision + 1,
                    'c' * 64,
                    'sha256:' + 'd' * 64,
                    proof.started.attempt.consumed.expires_at,
                )
            )
        value = material.CombinedMaterialPlan(
            binding.statement()['parameter_fingerprint'],
            proof.started.start_fingerprint,
            proof.replacement_fingerprint,
            native,
            tuple(hosts),
            proof.started.attempt.consumed.expires_at,
        )
        assert material.qualify_combined_material_plan(value, binding=binding, targets=targets, proof=proof, now=now)
        return value

    replacement.review_combined_credential_replacement = review
    replacement._readback = readback
    replacement._read_replaced_combined_context = replaced
    material.resolve_current_combined_material_plan = plan


def provision_disposable_broker(packet, bound, broker, root_token):
    """Fixture-only native KV version and broker enrollment; no real credential.

    Runs only in the existing labelled disposable seed container with its
    generated memory-backed OpenBao root. Return public SSH key and version
    selector only; worker retrieves the synthetic private key via its actual
    isolated one-use broker path later.
    """
    from app.bootstrap.ssh_material_broker import install_material_broker, material_broker_install_fingerprint
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.secrets_pki.issuer_authority import resolve_deployment_authority
    from app.secrets_pki.native_credential_reader import NativeCredentialSelection

    require(
        packet.get('full_collect') is True
        and packet.get('material_stage') is True
        and packet['project'] == bound.project
    )
    require(os.getenv('KAORI_LOCAL_RECOVERY_TARGET') == bound.project and packet['cluster'] == bound.cluster)
    require(
        packet['volume'].startswith('kaori-qa-prepared-') and packet['checkout'].startswith('/tmp/kaori-combined-app-')
    )
    witness = packet['material_witness']
    scope = CredentialIssuerScope(**witness['scope'])
    deployment = resolve_deployment_authority(scope, now=datetime.now(UTC))
    require(
        deployment is not None
        and deployment.evidence_ref == witness['issuer_evidence_ref']
        and deployment.transit.cluster_id == bound.cluster
    )
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    status, health = transport._request('/v1/sys/health')
    require(status == 200 and health.get('cluster_id') == bound.cluster)
    status, mounts = transport._request('/v1/sys/mounts', token=root_token)
    require(status == 200 and 'kaori-automation/' not in mounts.get('data', mounts))
    status, _ = transport._request(
        '/v1/sys/mounts/kaori-automation',
        method='POST',
        token=root_token,
        payload={'type': 'kv', 'options': {'version': '2'}},
    )
    require(status in (200, 204))
    path = witness['path']
    require(re.fullmatch(r'ssh-enrollment/[a-f0-9-]{36}', path) is not None)
    key = Ed25519PrivateKey.generate()
    status, _ = transport._request(
        '/v1/kaori-automation/data/' + path,
        method='POST',
        token=root_token,
        payload={
            'options': {'cas': 0},
            'data': {
                'schema': 'kaori.secrets.kv2.ssh_private_key.v1',
                'username': 'fixture',
                'private_key': key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
                ).decode('ascii'),
            },
        },
    )
    require(status in (200, 204))
    status, response = transport._request('/v1/kaori-automation/metadata/' + path, token=root_token)
    require(status == 200 and response['data']['current_version'] == 1)
    created = (
        datetime.fromisoformat(response['data']['versions']['1']['created_time'].replace('Z', '+00:00'))
        .astimezone(UTC)
        .isoformat()
    )
    row = witness['selector']
    selector = ProviderCredentialVersionSelector(
        **{**row, 'credential': CredentialVersionSelector(**{**row['credential'], 'provider_created_time': created})}
    )
    selection = NativeCredentialSelection(selector, deployment, path)
    fingerprint = material_broker_install_fingerprint(selection, project=bound.project, public_key=broker.public_key())
    plan = install_material_broker(
        selection,
        project=bound.project,
        public_key=broker.public_key(),
        transport=transport,
        bootstrap_root=root_token,
        authority_current=lambda value: value == fingerprint,
    )
    require(plan is not None)
    return {
        'selector': asdict(selector),
        'ssh_public': key.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode('ascii'),
    }


if __name__ == '__main__':
    import sys

    if sys.argv[1:] == ['selfcheck']:
        selfcheck()
    elif sys.argv[1:] == ['seed']:
        print(json.dumps(seed_public_issuer(json.load(sys.stdin)['cluster'])))
    else:
        raise SystemExit(1)
