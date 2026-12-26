import contextlib
import io
import json
import os
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from flask import Flask

from app.bootstrap.ssh_credential_enrollment import (
    SSHEnrollmentScope,
    enroll_ssh_credential,
    enrollment_policies,
)
from app.bootstrap.ssh_task_issuer import issuer_plan
from app.common.secret_provider_contracts import SecretProviderError
from app.infrastructure_automation.ssh_import_review import public_fingerprint
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
from app.integrations.secrets_management.secrets_pki.providers.kv2_metadata import collect_kv2_metadata_with_token
from app.integrations.secrets_management.secrets_pki.providers.openbao import ssh_inventory
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import LocalOpenBaoInventoryScope
from app.integrations.secrets_management.secrets_pki.providers.ssh_credential_material import SCHEMA
from scripts import openbao_native_recovery as recovery
from scripts import ssh_enrollment_approval as producer
from scripts import ssh_native_enrollment as installer
from scripts.devcontainer import ssh_import_handoff as handoff

os.environ['APP_ENV'] = 'development'
os.environ['INTEGRATION_OPENBAO_ALLOWED_ORIGINS'] = 'https://secret-store:8200'
os.environ['INTEGRATION_OPENBAO_CA_BUNDLE'] = '/qa-ca.pem'
app = Flask(__name__)
app.config['APP_ENV'] = 'development'
session = requests.Session()
session.verify = '/qa-ca.pem'
session.trust_env = False
root = None


def request(method, path, data=None, *, token=None, statuses=(200, 204)):
    response = session.request(
        method,
        'https://secret-store:8200/v1/' + path,
        json=data,
        headers={'X-Vault-Token': token or root} if (token or root) else {},
        timeout=3,
    )
    if response.status_code not in statuses:
        raise RuntimeError(f'{method} {path.split("/")[0]} unexpected HTTP {response.status_code}')
    return response.json() if response.content else {}


for _ in range(30):
    try:
        request('GET', 'sys/health', statuses=(501,))
        break
    except requests.exceptions.SSLError:
        raise RuntimeError('Disposable OpenBao could not establish verified TLS') from None
    except requests.ConnectionError:
        time.sleep(0.3)
else:
    raise RuntimeError('Disposable OpenBao did not become reachable')

bootstrap = request('PUT', 'sys/init', {'secret_shares': 5, 'secret_threshold': 3})
root = bootstrap['root_token']
synthetic_shares = tuple(bytes.fromhex(value) for value in bootstrap['keys'][:3])
for share in synthetic_shares:
    request('PUT', 'sys/unseal', {'key': share.hex()})
del bootstrap, share
cluster = request('GET', 'sys/health')['cluster_id']
request('POST', 'sys/mounts/kaori-automation', {'type': 'kv', 'options': {'version': '2'}})
request('POST', 'kaori-automation/config', {'cas_required': True})
receipt_scope = SSHEnrollmentScope(cluster, str(uuid4()), datetime.now(UTC) + timedelta(seconds=150))
policies = enrollment_policies(receipt_scope)
record = 'kaori-automation/data/ssh-enrollment/' + receipt_scope.record_id
metadata = 'kaori-automation/metadata/ssh-enrollment/' + receipt_scope.record_id
for name, acl in policies.values():
    request('PUT', 'sys/policies/acl/' + name, {'policy': acl})
request('PUT', 'sys/policies/acl/qa-metadata-only', {'policy': 'path "' + metadata + '" { capabilities = ["read"] }'})


def token(policy):
    return request(
        'POST',
        'auth/token/create',
        {
            'policies': [policy],
            'no_default_policy': True,
            'renewable': False,
            'ttl': '140s',
        },
    )['auth']['client_token']


key = Ed25519PrivateKey.generate()
payload = {
    'schema': SCHEMA,
    'username': 'qa-operator',
    'private_key': key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
    ).decode('ascii'),
}
with app.app_context():

    def run(verify_existing=False):
        writer, verifier = [token(policies[p][0]) for p in ('writer', 'verifier')]
        request('GET', record, token=writer, statuses=(403,))
        request('GET', 'kaori-automation/data/unrelated', token=verifier, statuses=(403,))
        receipt = enroll_ssh_credential(
            receipt_scope,
            writer_token=writer,
            verifier_token=verifier,
            load_payload=lambda: payload,
            authority_current=lambda: True,
            verify_existing=verify_existing,
        )
        for used in (writer, verifier):
            request('GET', 'auth/token/lookup-self', token=used, statuses=(403,))
        return receipt

    assert run().created and not run(verify_existing=True).created
    try:
        run()
    except SecretProviderError:
        pass
    else:
        raise AssertionError('Existing record accepted for creation')
    read_metadata = token('qa-metadata-only')
    assert request('GET', metadata, token=read_metadata)['data']['current_version'] == 1
    request('GET', record + '?version=1', token=read_metadata, statuses=(403,))
    request('POST', 'auth/token/revoke', {'token': read_metadata})
print(
    'PASS: OpenBao 2.7.3 TLS, CAS v1, verification-only repeat, existing-create refusal, exact scope, retirement, metadata cannot read key'
)

# Exercise the signed installer process using a second synthetic record. The
# private intake is mounted only in this disposable runner's tmpfs.
# Reuse the nonroot workspace image; the real installer job's UID is tested
# separately. This fixture overrides only the operator UID check.
with (
    patch.object(installer, '_installer_operator', return_value=True),
    TemporaryDirectory(prefix='ssh-intake-') as location,
):
    intake = Path(location)
    installer._BASE = intake
    release = 'ghcr.io/oxy7o/kaori@sha256:' + 'a' * 64
    target = 'kaori-app-uat-ssh-smoke'
    source = 'b' * 40
    signer, owner = (Ed25519PrivateKey.generate() for _ in range(2))
    reviewer_pin, custody_pin = (
        signing_key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        for signing_key in (signer, owner)
    )
    record_id = str(uuid4())
    now = datetime.now(UTC)
    approved_scope = dict(target=target, source=source, image=release, cluster=cluster)
    trust = producer.ApprovalTrust('synthetic-custodian', 'synthetic-reviewer', custody_pin, reviewer_pin)
    approved = producer.make_enrollment_payload(
        **approved_scope,
        record=record_id,
        mode='create',
        username=payload['username'],
        public_credential=key.public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        ),
        trust=trust,
        now=now,
    )
    owner_signature = owner.sign(producer.custodian_statement(approved, **approved_scope, trust=trust, now=now))
    reviewed = producer.review_statement(
        approved, **approved_scope, owner_signature=owner_signature, trust=trust, now=now
    )
    packet = producer.package_approval(
        approved,
        **approved_scope,
        owner_signature=owner_signature,
        reviewer_signature=signer.sign(reviewed),
        trust=trust,
        now=now,
    )
    scope = SSHEnrollmentScope(cluster, record_id, now + timedelta(seconds=150))
    plan = issuer_plan(scope)
    for policy_name, acl in (plan.policies | {plan.name: plan.policy}).items():
        request('PUT', 'sys/policies/acl/' + policy_name, {'policy': acl})
    for role, config in plan.roles.items():
        request('POST', 'auth/token/roles/' + role, config)
    broker = token(plan.name)
    request('GET', 'kaori-automation/data/ssh-enrollment/' + record_id, token=broker, statuses=(403,))
    request('POST', 'auth/token/create', {'policies': ['root']}, token=broker, statuses=(403,))
    for name, raw in {
        'admission.json': packet,
        'reviewer.pub': reviewer_pin,
        'custodian.pub': custody_pin,
        'issuer-token': (broker + '\n').encode(),
        'credential': payload['private_key'].encode(),
    }.items():
        with (intake / name).open('xb') as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(raw)
    os.environ['APP_ENV'] = 'production'
    os.environ['KAORI_SERVER_NATIVE_TARGET'] = target
    with contextlib.redirect_stdout(io.StringIO()) as output:
        sys.argv = ['ssh_native_enrollment', 'check', target, source, release, cluster]
        installer.main()
    observed_record, admitted_digest, mode = output.getvalue().split()
    assert observed_record == record_id and mode == 'create'
    with contextlib.redirect_stdout(io.StringIO()) as output:
        sys.argv = ['ssh_native_enrollment', 'enroll', target, source, release, cluster, admitted_digest]
        installer.main()
    result, stamp = output.getvalue().strip().split(' created_at=')
    assert result == 'NATIVE_SSH_READBACK=PASS version=1 tokens=retired issuer=retired execution=denied'
    assert datetime.fromisoformat(stamp).utcoffset() == timedelta(0)
    request('GET', 'auth/token/lookup-self', token=broker, statuses=(403,))
    print('PASS: signed installer intake and delegated token roles; parent and task identities retired')

    name, acl = ssh_inventory.enrolled_metadata_policy()
    request('PUT', 'sys/policies/acl/' + name, {'policy': acl})
    collector = token(name)
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    ssh_inventory.qualify_enrolled_metadata_identity(transport, collector)
    evidence = collect_kv2_metadata_with_token(transport, mount='kaori-automation', token=collector)
    expected = ssh_inventory.EnrolledSSHVersion(cluster, record_id, datetime.fromisoformat(stamp))
    scope = LocalOpenBaoInventoryScope(1, 'kaori-automation', transport.endpoint, cluster, 'internal')
    ssh_inventory.require_enrolled_record(scope, evidence, expected)
    request('GET', 'kaori-automation/data/ssh-enrollment/' + record_id, token=collector, statuses=(403,))
    ssh_inventory.retire_enrolled_metadata_identity(transport, collector)
    print('PASS: enrolled version matched by the existing complete metadata collector; secret read denied')

    # A separate synthetic record exercises the actual installer recovery ceremony.
    from hashlib import sha256

    recovery_record = str(uuid4())
    recovery_password = token_hex(24)
    recovery.enroll(transport, cluster, root, recovery_password)
    operator = recovery.operator_login(transport, recovery_password)
    fixture_recovery_password = recovery_password
    del recovery_password
    recovery_now = datetime.now(UTC)
    approved = producer.make_enrollment_payload(
        **approved_scope,
        record=recovery_record,
        mode='create',
        username=payload['username'],
        public_credential=key.public_key().public_bytes(
            serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
        ),
        trust=trust,
        now=recovery_now,
    )
    owner_signature = owner.sign(
        producer.custodian_statement(approved, **approved_scope, trust=trust, now=recovery_now)
    )
    reviewed = producer.review_statement(
        approved,
        **approved_scope,
        owner_signature=owner_signature,
        trust=trust,
        now=recovery_now,
    )
    recovered_packet = producer.package_approval(
        approved,
        **approved_scope,
        owner_signature=owner_signature,
        reviewer_signature=signer.sign(reviewed),
        trust=trust,
        now=recovery_now,
    )
    (intake / 'admission.json').write_bytes(recovered_packet)
    readback = intake / 'recovery-readback'
    readback.touch(mode=0o600, exist_ok=False)
    approval = installer.SSHRecoveryIntake(target, source, release, cluster, sha256(recovered_packet).hexdigest())
    try:
        receipt = recovery.prove_quorum(
            transport,
            cluster,
            operator,
            lambda _: (_ for _ in ()).throw(AssertionError('unexpected prompt')),
            verify_identity=True,
            prepared_shares=synthetic_shares,
            ssh_enrollment=approval,
        )
    finally:
        recovery.revoke(transport, operator)
    assert receipt is not None and receipt.record_id == recovery_record and receipt.version == 1
    approval.write_recovery_readback(receipt)
    assert 'execution=denied' in readback.read_text(encoding='ascii')
    recovered_plan = issuer_plan(approval.validate().scope)
    for name in (*recovered_plan.policies, recovered_plan.name):
        request('GET', 'sys/policies/acl/' + name, statuses=(404,))
    for role in recovered_plan.roles:
        request('GET', 'auth/token/roles/' + role, statuses=(404,))
    request('GET', 'auth/token/lookup-self', token=operator, statuses=(403,))
    print('PASS: native recovery quorum, exact issuer bootstrap, cleanup, and sanitized readback')

    local_target = 'kaori-dev-fresh-vscode-1234567890abcdef'
    local_image = 'sha256:' + 'd' * 64
    local_source = 'e' * 40
    local_now = datetime.now(UTC)
    target_scope = dict(target=local_target, image=local_image, source=local_source, cluster=cluster)
    local_scope = dict(**target_scope, local=True, trust=trust, now=local_now)
    public = key.public_key().public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
    ui_review = handoff.BrokerReview(
        2, 45, 46, trust.requester, trust.checker, public_fingerprint(public.decode()),
        cluster, local_now + timedelta(seconds=150),
    )
    approved = handoff.prepare_reviewed_packet(ui_review, trust, target_scope, public, payload['username'], local_now)
    local_record = json.loads(approved)['record']
    owner_signature = owner.sign(producer.custodian_statement(approved, **local_scope))
    reviewer_bytes = producer.review_statement(approved, owner_signature=owner_signature, **local_scope)
    packet = producer.package_approval(
        approved, owner_signature=owner_signature, reviewer_signature=signer.sign(reviewer_bytes), **local_scope
    )
    verified_digest = handoff.verify_reviewed_packet(
        ui_review, trust, target_scope, public, payload['username'], datetime.now(UTC), packet
    )
    assert verified_digest == sha256(packet).hexdigest()
    request('GET', 'kaori-automation/metadata/ssh-enrollment/' + local_record, statuses=(404,))
    (intake / 'admission.json').write_bytes(packet)
    readback.write_bytes(b'')
    selected = dict(
        KAORI_SERVER_NATIVE_TARGET='',
        KAORI_LOCAL_RECOVERY_TARGET=local_target,
        KAORI_NATIVE_SSH_RECOVERY='1',
        KAORI_LOCAL_SSH_RECOVERY='1',
        APP_BUILD_SHA=local_source,
        KAORI_NATIVE_RECOVERY_IMAGE=local_image,
        KAORI_NATIVE_SSH_ADMISSION_DIGEST=verified_digest,
    )
    # The single-process TLS fixture uses temp files, not the installer's
    # individual readonly Docker binds. Those are exercised separately.
    read_file = installer.read_private_file

    def read_fixture_file(path, max_size, *, read_only=False):
        assert read_only
        return read_file(path, max_size)

    operator = recovery.operator_login(transport, fixture_recovery_password)
    with patch.dict(os.environ, selected), patch.object(installer, 'read_private_file', read_fixture_file):
        approval = recovery.ssh_recovery_admission(local_target, cluster)
        try:
            receipt = recovery.prove_quorum(
                transport,
                cluster,
                operator,
                lambda _: (_ for _ in ()).throw(AssertionError('unexpected prompt')),
                verify_identity=True,
                prepared_shares=synthetic_shares,
                ssh_enrollment=approval,
            )
        finally:
            recovery.revoke(transport, operator)
        assert receipt is not None and receipt.record_id == local_record and receipt.version == 1
        approval.write_recovery_readback(receipt)
        recovered_plan = issuer_plan(approval.validate().scope)
    assert 'execution=denied' in readback.read_text(encoding='ascii')
    for name in (*recovered_plan.policies, recovered_plan.name):
        request('GET', 'sys/policies/acl/' + name, statuses=(404,))
    for role in recovered_plan.roles:
        request('GET', 'auth/token/roles/' + role, statuses=(404,))
    request('GET', 'auth/token/lookup-self', token=operator, statuses=(403,))
    local_metadata_policy, _ = ssh_inventory.enrolled_metadata_policy()
    local_collector = token(local_metadata_policy)
    ssh_inventory.qualify_enrolled_metadata_identity(transport, local_collector)
    local_metadata = collect_kv2_metadata_with_token(transport, mount='kaori-automation', token=local_collector)
    ssh_inventory.require_enrolled_record(
        scope, local_metadata, ssh_inventory.EnrolledSSHVersion(cluster, local_record, receipt.created_at)
    )
    request('GET', 'kaori-automation/data/ssh-enrollment/' + local_record, token=local_collector, statuses=(403,))
    ssh_inventory.retire_enrolled_metadata_identity(transport, local_collector)
    print('PASS: local UI approval-bound packet -> OpenBao write -> verified metadata, all temporary authority retired')


    # A fresh simulated approval exercises portable import with a
    # pre-provisioned scoped issuer, not a recovery/root credential.
    direct_now = datetime.now(UTC)
    direct_review = replace(
        ui_review, request_event=47, approval_event=48, expires=direct_now + timedelta(seconds=150)
    )
    direct_options = dict(**target_scope, trust=trust, now=direct_now, local=True)
    statement = handoff.prepare_reviewed_packet(
        direct_review, trust, target_scope, public, payload['username'], direct_now
    )
    owner_signature = owner.sign(producer.custodian_statement(statement, **direct_options))
    reviewer_bytes = producer.review_statement(statement, owner_signature=owner_signature, **direct_options)
    direct_packet = producer.package_approval(
        statement, owner_signature=owner_signature, reviewer_signature=signer.sign(reviewer_bytes), **direct_options
    )
    direct_digest = handoff.verify_reviewed_packet(
        direct_review, trust, target_scope, public, payload['username'], datetime.now(UTC), direct_packet
    )
    direct_record = json.loads(statement)['record']
    direct_plan = issuer_plan(SSHEnrollmentScope(cluster, direct_record, direct_review.expires))
    for policy_name, acl in (direct_plan.policies | {direct_plan.name: direct_plan.policy}).items():
        request('PUT', 'sys/policies/acl/' + policy_name, {'policy': acl})
    for role, config in direct_plan.roles.items():
        request('POST', 'auth/token/roles/' + role, config)
    direct_issuer = token(direct_plan.name)
    (intake / 'admission.json').write_bytes(direct_packet)
    (intake / 'issuer-token').write_bytes((direct_issuer + '\n').encode('ascii'))
    with (
        patch.dict(os.environ, {
            'KAORI_SERVER_NATIVE_TARGET': '',
            'KAORI_LOCAL_RECOVERY_TARGET': target_scope['target'],
            'KAORI_LOCAL_SSH_ENROLLMENT': '1',
        }),
        patch.object(installer, 'read_private_file', read_fixture_file),
        patch.object(sys, 'argv', [
            'ssh_native_enrollment', 'enroll-local', target_scope['target'], local_source, local_image,
            cluster, direct_digest,
        ]),
        contextlib.redirect_stdout(io.StringIO()) as output,
    ):
        installer.main()
    result, created_at = output.getvalue().strip().split(' created_at=')
    assert result == 'NATIVE_SSH_READBACK=PASS version=1 tokens=retired issuer=retired execution=denied'
    request('GET', 'auth/token/lookup-self', token=direct_issuer, statuses=(403,))
    metadata_token = token(local_metadata_policy)
    ssh_inventory.qualify_enrolled_metadata_identity(transport, metadata_token)
    direct_metadata = collect_kv2_metadata_with_token(transport, mount='kaori-automation', token=metadata_token)
    ssh_inventory.require_enrolled_record(
        scope, direct_metadata, ssh_inventory.EnrolledSSHVersion(cluster, direct_record, datetime.fromisoformat(created_at))
    )
    request('GET', 'kaori-automation/data/ssh-enrollment/' + direct_record, token=metadata_token, statuses=(403,))
    ssh_inventory.retire_enrolled_metadata_identity(transport, metadata_token)
    print('PASS: portable one-shot writer used only the scoped issuer; OpenBao v1 metadata verified')

    from scripts.ssh_metadata_delegation import MetadataDelegation

    delegated = MetadataDelegation(
        ssh_inventory.EnrolledSSHVersion(cluster, direct_record, datetime.fromisoformat(created_at))
    )
    operator = recovery.operator_login(transport, fixture_recovery_password)
    try:
        assert recovery.prove_quorum(
            transport, cluster, operator, lambda _: (_ for _ in ()).throw(AssertionError('unexpected prompt')),
            verify_identity=True, prepared_shares=synthetic_shares, ssh_metadata=delegated,
        ) is None
    finally:
        recovery.revoke(transport, operator)
    assert delegated.token
    request('GET', 'kaori-automation/data/ssh-enrollment/' + direct_record, token=delegated.token, statuses=(403,))
    collected = collect_kv2_metadata_with_token(transport, mount='kaori-automation', token=delegated.token)
    ssh_inventory.require_enrolled_record(scope, collected, delegated.expected)
    ssh_inventory.retire_enrolled_metadata_identity(transport, delegated.token)
    print('PASS: recovery issued independent short-lived metadata-only token for committed SSH v1; no key data read')
