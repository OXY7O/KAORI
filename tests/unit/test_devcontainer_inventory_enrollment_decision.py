"""Signed local publisher enrollment decisions are distinct from snapshot reviews."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import plan_inventory_publisher_enrollment

NOW = datetime(2026, 12, 20, tzinfo=UTC)
TARGET = 'kaori-dev-fresh-vscode-899c53eeb1450103'
CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'


@pytest.fixture(scope='module')
def candidate():
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=3072)
        .public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode('ascii')
    )
    ref = InventoryStoreReference(1, 'openbao', CLUSTER, 'kaori-automation', 2, 'e' * 64)
    return dict(
        schema='kaori.inventory.publisher.local_candidate.v1',
        target=TARGET,
        source_sha='a' * 40,
        image='sha256:' + 'b' * 64,
        cluster_id=CLUSTER,
        inventory_review_event=9,
        review_expires_at=(NOW + timedelta(minutes=8)).isoformat(),
        enrollment_authorized=False,
        publication_authorized=False,
        execution_authorized=False,
        plan=plan_inventory_publisher_enrollment(ref, pem),
    )


@pytest.mark.parametrize(
    'mode',
    [
        'valid',
        'unsigned',
        'foreign_pin',
        'changed_plan',
        'wrong_live_image',
        'expired',
        'late_decision',
        'wrong_purpose',
    ],
)
def test_exact_deployment_decision_is_required(candidate, mode):
    from scripts.devcontainer.inventory_enrollment_decision import verify_local_enrollment_decision

    signer = Ed25519PrivateKey.generate()
    signable = dict(
        schema='kaori.inventory.publisher.local_decision.v1',
        candidate_sha256=sha256(canonical_statement(candidate)).hexdigest(),
        action='enroll_inventory_publisher',
        issued_at=NOW.isoformat(),
        expires_at=(NOW + timedelta(minutes=5)).isoformat(),
    )
    if mode == 'late_decision':
        signable['expires_at'] = (NOW + timedelta(minutes=9)).isoformat()
    if mode == 'wrong_purpose':
        signable['action'] = 'publish_inventory'
    signature = signer.sign(canonical_statement(signable)).hex()
    pin = signer.public_key()
    if mode == 'foreign_pin':
        pin = Ed25519PrivateKey.generate().public_key()
    tested = candidate if mode != 'changed_plan' else {**candidate, 'inventory_review_event': 10}
    actual = dict(
        target=TARGET,
        source=candidate['source_sha'],
        image=candidate['image'] if mode != 'wrong_live_image' else 'sha256:' + 'c' * 64,
        cluster=CLUSTER,
        now=NOW if mode != 'expired' else NOW + timedelta(minutes=5),
    )
    decision = {**signable, 'signature': signature if mode != 'unsigned' else ''}
    if mode != 'valid':
        with pytest.raises(ValueError):
            verify_local_enrollment_decision(tested, decision, verification_key=pin, **actual)
        return
    packet = verify_local_enrollment_decision(tested, decision, verification_key=pin, **actual)
    assert packet['schema'] == 'kaori.inventory.publisher.local_admission.v1'
    assert packet['plan'] == candidate['plan']
    assert packet['expires_at'] == signable['expires_at']


@pytest.mark.parametrize('mode', ['exact', 'legacy_context', 'legacy_action', 'changed_request'])
def test_pending_setup_signature_cannot_be_replayed_as_legacy_or_publication(candidate, mode):
    from scripts.devcontainer.inventory_enrollment_decision import verify_local_enrollment_decision
    signer = Ed25519PrivateKey.generate()
    setup = {**candidate, 'schema': 'kaori.inventory.publisher.local_setup_candidate.v1'}
    payload = {
        'schema': 'kaori.inventory.publisher.local_decision.v1',
        'action': 'enroll_inventory_publisher' if mode == 'legacy_action' else 'enroll_inventory_publisher_setup',
        'candidate_sha256': sha256(canonical_statement(setup)).hexdigest(),
        'issued_at': NOW.isoformat(), 'expires_at': (NOW+timedelta(minutes=5)).isoformat(),
    }
    signed = {**payload, 'signature': signer.sign(canonical_statement(payload)).hex()}
    tested = {**setup, 'inventory_review_event': 10} if mode == 'changed_request' else setup
    args = dict(verification_key=signer.public_key(), target=TARGET, source=candidate['source_sha'],
                image=candidate['image'], cluster=CLUSTER, now=NOW, setup_only=mode!='legacy_context')
    if mode != 'exact':
        with pytest.raises(ValueError):
            verify_local_enrollment_decision(tested, signed, **args)
        return
    result = verify_local_enrollment_decision(tested, signed, **args)
    assert result['plan']['publication_authorized'] is False
    assert result['plan']['execution_authorized'] is False
