"""Explicit disposable native JWT+Transit worker custody smoke (#6460).

Use locally cached pinned OpenBao and a development fixture image. Every
identity, root, token and Transit key is generated only for this disposable
provider. Actual TLS/native ACL and the source controller's custody port are
exercised; optional connected mode relays only public fixture statement and
signature between isolated custodian and root writer, then reads both exact
read-only containers. No production credentials, existing provider or hosts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import uuid4

IMAGE = 'docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9'
MATERIAL = '/fixture'
PURPOSES = ('review', 'measurement')
TECHNICAL_PURPOSES = (
    'technical-appointment',
    'technical-dns-policy',
    'technical-dns',
    'technical-network',
    'technical-privilege',
    'technical-clock',
)
CONFIG = """
disable_mlock = true
api_addr = "https://secret-store:8200"
storage "inmem" {}
listener "tcp" {
  address = "0.0.0.0:8200"
  tls_cert_file = "/fixture-tls/server.crt"
  tls_key_file = "/fixture-tls/server.key"
}
audit "file" "kaori-operator" {
  description = "Restricted disposable audit evidence"
  options { file_path = "/openbao/audit/audit.jsonl" }
}
"""


def require(condition, stage):
    if not condition:
        raise ValueError(stage)


def run(args, data=b'', timeout=45):
    return subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False)


def checked(args, stage, data=b''):
    result = run(args, data)
    if result.returncode != 0 and stage in (
        'NATIVE_CANONICAL_CREATE_ONLY_PROVISION',
        'TECHNICAL_NATIVE_ROLE_SIGN',
        'NATIVE_MATERIAL_BROKER_INSTALL',
        'NATIVE_MATERIAL_BROKER_READ',
    ):
        print(result.stderr.decode('utf-8', errors='replace')[-2500:], flush=True)
    require(result.returncode == 0, stage)
    return result.stdout


def enroll():
    from cryptography.hazmat.primitives import serialization

    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        worker_custody_contract,
        worker_custody_enrollment,
        worker_custody_policy,
    )

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    result = {}
    for purpose in PURPOSES:
        public_key = serialization.load_pem_public_key(Path(MATERIAL + '/' + purpose + '.pub').read_bytes())
        enrollment = worker_custody_enrollment(
            project=m['project'],
            purpose=purpose,
            cluster_id=m['cluster'],
            public_key=public_key,
        )
        result[purpose] = {
            'mount': enrollment.mount,
            'role': enrollment.role,
            'config': enrollment.config,
            'role_config': enrollment.role_config,
            'contract': worker_custody_contract(m['project'], purpose),
            'hcl': worker_custody_policy(m['project'], purpose),
        }
    print(json.dumps(result))


def provision_fixture(*, runtime=False, technical=False):
    """Synthetic, isolated provider only; exercise the actual installer function."""
    from cryptography.hazmat.primitives import serialization

    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from scripts.devcontainer import provision_native_startup as native

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    purposes = TECHNICAL_PURPOSES if technical else ('admission', 'transition') if runtime else PURPOSES
    keys = [
        serialization.load_pem_public_key(Path(MATERIAL + '/' + purpose + '.pub').read_bytes()) for purpose in purposes
    ]
    plan = (
        native.plan_technical_witness_enrollment(
            project=m['project'], cluster_id=m['cluster'], keys=dict(zip(purposes, keys, strict=True))
        )
        if technical
        else (
            native.plan_worker_custody_enrollment(
                project=m['project'], cluster_id=m['cluster'], review_key=keys[0], measurement_key=keys[1]
            )
            if not runtime
            else native.plan_runtime_authority_enrollment(
                project=m['project'], cluster_id=m['cluster'], admission_key=keys[0], transition_key=keys[1]
            )
        )
    )
    root = sys.stdin.readline().strip()
    require(bool(root), 'FIXTURE_ROOT_MISSING')
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )

    if technical:
        # Exercise the actual protected recovery class with a freshly minted
        # disposable provider root. No operator password/share or real provider.
        from datetime import UTC, datetime

        from scripts import worker_custody_recovery as recovery
        from scripts.devcontainer.technical_witness_authority_install import qualify_technical_handoff

        recovery.INTAKE = Path(MATERIAL + '/intake.json')
        recovery.OUTPUT = Path('/tmp/technical-custody-readback')
        recovery.OUTPUT.mkdir(mode=0o700)
        raw = recovery._read_intake()
        intake = recovery.parse_intake(
            raw,
            project=m['project'],
            cluster=m['cluster'],
            source=m['source'],
            image=m['image'],
            now=datetime.now(UTC),
            technical=True,
        )
        require(intake.plan == plan, 'EXACT_TECHNICAL_RECOVERY_PLAN')
        worker = recovery.WorkerCustodyRecovery(intake)
        try:
            worker.enroll(transport, root)
        except ValueError:
            pass
        else:
            raise ValueError('UNCONFIRMED_TECHNICAL_RECOVERY_ACCEPTED')
        before = native.bootstrap._read_metadata(transport, root, '/v1/sys/mounts')
        require(plan.transit_mount + '/' not in before, 'UNAUTHORIZED_TECHNICAL_NATIVE_WRITE')
        worker.confirmed = True
        worker.enroll(transport, root)
        pins = worker.pins
        try:
            native.provision_worker_custody(
                transport=transport,
                root=root,
                plan=plan,
                authority_current=lambda fingerprint: fingerprint == plan.fingerprint,
            )
        except RuntimeError:
            pass
        else:
            raise ValueError('REPEATED_TECHNICAL_CREATE_ACCEPTED')
        for item in plan.purposes:
            metadata = native.bootstrap._data(transport, root, f'/v1/{plan.transit_mount}/keys/{item.key}')
            require(
                base64.b64decode(metadata['keys']['1']['public_key']).hex() == pins[item.purpose],
                'REPEATED_TECHNICAL_CREATE_CHANGED_KEY',
            )
        # Public handoff is written only after the disposable initial root
        # token is retired and independently refused. This is not a quorum UAT.
        status, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=root, payload={})
        require(status == 204, 'TECHNICAL_TEST_ROOT_RETIRED')
        status, _ = transport._request('/v1/auth/token/lookup-self', token=root)
        require(status == 403, 'TECHNICAL_TEST_ROOT_STILL_ACTIVE')
        worker.write_handoff()
        proof = (recovery.OUTPUT / 'public-pins.json').read_bytes()
        qualify_technical_handoff(
            raw, proof, project=m['project'], cluster=m['cluster'], source=m['source'], image=m['image']
        )
        print(json.dumps({'pins': pins, 'proof': proof.decode('ascii')}))
        return

    def run(approved):
        return native.provision_worker_custody(
            transport=transport,
            root=root,
            plan=plan,
            authority_current=lambda fingerprint: approved and fingerprint == plan.fingerprint,
        )

    try:
        run(False)
    except RuntimeError:
        pass
    else:
        raise ValueError('UNAPPROVED_PROVISION_NOT_REFUSED')
    # First actual provider operation must remain virgin after negative case.
    before = native.bootstrap._read_metadata(transport, root, '/v1/sys/mounts')
    require(plan.transit_mount + '/' not in before, 'UNAUTHORIZED_NATIVE_WRITE')
    pins = run(True)
    try:
        run(True)
    except RuntimeError:
        pass
    else:
        raise ValueError('REPEATED_CREATE_NOT_REFUSED')
    for purpose in plan.purposes:
        metadata = native.bootstrap._data(transport, root, f'/v1/{plan.transit_mount}/keys/{purpose.key}')
        require(
            base64.b64decode(metadata['keys']['1']['public_key']).hex() == pins[purpose.purpose],
            'REPEATED_CREATE_MODIFIED_KEY',
        )
    print(json.dumps(pins))


def technical_sign_fixture(native_purpose):
    """Actual separately mounted disposable native role; exact synthetic statement only."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from datetime import UTC, datetime, timedelta

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.common.credential_version_proof import canonical_statement
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        acquire_worker_custody_token,
        worker_custody_contract,
    )
    from scripts.devcontainer.combined_native_witness_custody import (
        _ROLE_PURPOSES,
        _ROLE_SCHEMAS,
        NativeTechnicalCustodyPort,
    )
    from scripts.devcontainer.combined_native_witness_producer import (
        NativePublicPin,
        NativeWitnessInstallation,
        NativeWitnessScope,
    )
    from tests.integrations.test_remote_combined_technical_result_4800 import _binding
    from tests.integrations.test_remote_technical_context_summary_4800 import _context
    from tests.integrations.test_remote_technical_signed_handoff_4800 import _TARGETS

    require(native_purpose in TECHNICAL_PURPOSES, 'TECHNICAL_PURPOSE_SCOPE')
    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    # The native readback executes with one purpose workload mounted, reads
    # protected public receipts only, and independently checks all other keys
    # are denied. It occurs before any synthetic signing exercise.
    from scripts.devcontainer import technical_witness_authority_install as installed_readback

    installed_readback.BASE = Path(MATERIAL)
    native = installed_readback.verify_native_technical_pin(
        native_purpose, project=m['project'], cluster=m['cluster'], source=m['source'], image=m['image']
    )
    require(
        native.purpose == native_purpose
        and native.custody_fingerprint == hashlib.sha256(Path(MATERIAL + '/public-pins.json').read_bytes()).hexdigest(),
        'TECHNICAL_NATIVE_PUBLIC_HANDOFF_READBACK',
    )
    session = installed_readback.NativeTechnicalMetadataSession()
    for _ in range(2):
        warm = installed_readback.verify_native_technical_pin(
            native_purpose,
            project=m['project'],
            cluster=m['cluster'],
            source=m['source'],
            image=m['image'],
            acquire=session.acquire,
        )
        require(warm == native, 'TECHNICAL_WARM_NATIVE_READBACK')
    print('TECHNICAL_CUSTODY_WARM_READBACK=PASS; actual same-purpose workload, current metadata twice')
    print('TECHNICAL_CUSTODY_NATIVE_READBACK=PASS; purpose-only native key, cross-purpose reads denied')
    roles = {role: key for role, key in _ROLE_PURPOSES.items()}
    role = next(r for r, k in roles.items() if k == native_purpose)
    own_pin = bytes.fromhex(m['pins'][native_purpose])

    def public(key):
        return key.public_key().public_bytes_raw()

    parsed, public_custody = installed_readback.qualify_technical_handoff(
        Path(MATERIAL + '/intake.json').read_bytes(),
        Path(MATERIAL + '/public-pins.json').read_bytes(),
        project=m['project'],
        cluster=m['cluster'],
        source=m['source'],
        image=m['image'],
    )
    pins = {r: installed_readback.derive_native_pin(parsed, public_custody, k) for r, k in roles.items()}
    require(native.pin == pins[role] and native.pin.public_key == own_pin, 'TECHNICAL_NATIVE_ROLE_REFERENCE_READBACK')
    # Synthetic unrelated provider pins here prove role exclusion; no native provider observation claim.
    pins.update(
        {
            r: NativePublicPin(public(Ed25519PrivateKey.generate()), hashlib.sha256(r.encode()).hexdigest())
            for r in (
                'provider:dns_resolution',
                'provider:network_path_policy',
                'provider:privileged_identity',
                'provider:independent_clock_reference',
            )
        }
    )
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=45)
    binding = _binding()
    installed = NativeWitnessInstallation(
        NativeWitnessScope(
            m['project'],
            m['cluster'],
            'a' * 40,
            'sha256:' + 'b' * 64,
            binding.connection_id,
            binding.source_review_fingerprint,
            binding.ee_digest,
        ),
        'a' * 64,
        public(Ed25519PrivateKey.generate()),
        tuple(sorted(pins.items())),
        now,
        expiry,
    )
    schema, purpose = _ROLE_SCHEMAS[role]
    payload = {'schema': schema, 'purpose': purpose, 'issued_at': now.isoformat(), 'expires_at': expiry.isoformat()}
    base = _context()
    if role == 'dns-policy':
        payload.update(
            {
                'connection_id': binding.connection_id,
                'base_context_fingerprint': base.fingerprint(_TARGETS),
                'provider_policy_ref': 'b' * 64,
                'requirements': [
                    {'asset_id': t.asset_id, 'name': 'fixture.example.invalid', 'expected_ipv4': '192.0.2.10'}
                    for t in _TARGETS
                ],
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        )
    else:
        payload['binding'] = binding.statement()
        if role == 'appointment':
            payload.update(
                {
                    'pins': {
                        r.split(':', 1)[1]: {'public_key': p.public_key.hex(), 'authority_ref': p.authority_ref}
                        for r, p in pins.items()
                        if r.startswith('witness:')
                    },
                    'execution_authorized': False,
                    'mutation_authorized': False,
                }
            )
        elif role == 'witness:independent_clock_reference':
            epoch = int(now.timestamp() * 1000)
            payload.update(
                {
                    'result_fingerprint': 'b' * 64,
                    'reference_authority_ref': pins[role].authority_ref,
                    'reference_synchronized': True,
                    'windows': [
                        {'asset_id': t.asset_id, 'before_epoch_ms': epoch, 'after_epoch_ms': epoch} for t in _TARGETS
                    ],
                }
            )
        else:
            from app.infrastructure_automation.kubernetes.technical_topology_intent import assess_technical_topology

            if role == 'witness:dns_resolution':
                rows = [
                    {
                        'asset_id': t.asset_id,
                        'name': 'fixture.example.invalid',
                        'state': 'resolved',
                        'answers': ['192.0.2.10'],
                        'native_evidence_ref': 'c' * 64,
                    }
                    for t in _TARGETS
                ]
            elif role == 'witness:network_path_policy':
                rows = [
                    {
                        'kind': t.kind,
                        'source_asset': t.source_asset,
                        'destination_asset': t.destination_asset,
                        'protocol': t.protocol,
                        'port': t.port,
                        'state': 'allowed',
                        'native_evidence_ref': 'c' * 64,
                    }
                    for t in assess_technical_topology(base.inventory(), base.topology()).peer_paths
                ]
            else:
                rows = [
                    {
                        'asset_id': t.asset_id,
                        'effective_uid': 1000,
                        'state': 'eligible',
                        'privilege_scope': 'prospective_kubespray_privilege_policy',
                        'native_evidence_ref': 'c' * 64,
                    }
                    for t in _TARGETS
                ]
            payload.update(
                {
                    'result_fingerprint': 'b' * 64,
                    'context_fingerprint': binding.target_review_fingerprint,
                    'authority_ref': pins[role].authority_ref,
                    'observations': rows,
                }
            )
    statement = canonical_statement(payload)
    # The synthetic fixture supplies an exact trusted permitted statement; the
    # integrated producer/receiver tests validate real observation grammar.
    port = NativeTechnicalCustodyPort(
        installation=installed,
        role=role,
        workload_public_sha256=m['workload_pins'][native_purpose],
        binding=None if role == 'dns-policy' else binding,
        not_before=now,
        not_after=expiry,
        read_current=lambda: installed,
        read_authorized_statement=lambda: statement,
        clock=lambda: datetime.now(UTC),
        base_context_fingerprint=base.fingerprint(_TARGETS) if role == 'dns-policy' else None,
    )
    require(len(port.sign(statement)) == 64, 'TECHNICAL_NATIVE_SIGN')
    transport, token = acquire_worker_custody_token(
        project=m['project'],
        purpose=native_purpose,
        cluster_id=m['cluster'],
        expected_public_sha256=m['workload_pins'][native_purpose],
    )
    for other in TECHNICAL_PURPOSES:
        if other == native_purpose:
            continue
        _, _, mount, key = worker_custody_contract(m['project'], other)
        status, _ = transport._request(f'/v1/{mount}/keys/{key}', token=token)
        require(status == 403, 'CROSS_PURPOSE_METADATA_DENIED')
        status, _ = transport._request(
            f'/v1/{mount}/sign/{key}',
            method='POST',
            token=token,
            payload={'input': base64.b64encode(b'fixture-denied').decode('ascii'), 'key_version': 1},
        )
        require(status == 403, 'CROSS_PURPOSE_SIGN_DENIED')
    require(own_pin == pins[role].public_key, 'TECHNICAL_NATIVE_PIN')
    print(
        'TECHNICAL_NATIVE_ROLE=PASS; purpose=' + native_purpose + '; other five key metadata and sign denied',
        flush=True,
    )


def sign(purpose):
    from dataclasses import replace
    from datetime import UTC, datetime

    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        acquire_worker_custody_token,
        worker_custody_contract,
    )
    from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody
    from tests.integrations import test_worker_authority_controller_6460 as fixture

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    fixture.NOW = datetime.now(UTC)
    h = fixture.Harness()
    h.policy = replace(
        h.policy,
        project=m['project'],
        review_root=bytes.fromhex(m['pins']['review']),
        runtime_root=bytes.fromhex(m['pins']['measurement']),
    )
    # Existing controller requires actual paired mount metadata. This provider
    # smoke is about the native custody port; paired mount QA is separately real.
    old = fixture.PROJECT
    new = m['project']

    def remap(value):
        if isinstance(value, dict):
            return {k: remap(v) for k, v in value.items()}
        if isinstance(value, list):
            return [remap(v) for v in value]
        if isinstance(value, str):
            return value.replace(old, new)
        return value

    h.deployment = replace(h.deployment, volume=remap(h.deployment.volume), consumers=remap(h.deployment.consumers))
    approved = []

    def authorize(policy, requested_purpose, statement):
        payload = json.loads(statement)
        if policy != h.policy or requested_purpose != purpose or payload['selector'] != h.observation.selector:
            return False
        approved.append(statement)
        return True

    port = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id=m['cluster'],
        purpose=purpose,
        key_version=1,
        workload_public_sha256=m['workload_pins'][purpose],
        authorize_statement=authorize,
        clock=lambda: datetime.now(UTC),
    )
    controller = h.controller()
    if purpose == 'review':
        controller._request_worker_review = port.sign
        result = controller.prepare_worker_review()
    else:
        measurement = fixture._source_only_measurement(h)
        controller._request_runtime_measurement = port.sign
        result = controller.prepare_runtime_measurement(lambda: measurement)
    require(result is not None and approved, 'NATIVE_CONTROLLER_SIGN')
    require(not result.execution_authorized and not result.delivery_authorized, 'NO_ACTIVATION')

    # Real native ACL must deny signing the other purpose and writing key data.
    transport, token = acquire_worker_custody_token(
        project=m['project'],
        purpose=purpose,
        cluster_id=m['cluster'],
        expected_public_sha256=m['workload_pins'][purpose],
    )
    other = 'measurement' if purpose == 'review' else 'review'
    _, _, mount, other_key = worker_custody_contract(m['project'], other)
    status, _ = transport._request(
        f'/v1/{mount}/sign/{other_key}',
        method='POST',
        token=token,
        payload={'input': base64.b64encode(b'fixture denial').decode('ascii'), 'key_version': 1},
    )
    require(status == 403, 'CROSS_PURPOSE_SIGN_DENIED')
    _, _, mount, key = worker_custody_contract(m['project'], purpose)
    status, _ = transport._request(f'/v1/{mount}/keys/{key}/rotate', method='POST', token=token, payload={})
    require(status == 403, 'KEY_LIFECYCLE_DENIED')
    status, _ = transport._request('/v1/sys/mounts', token=token)
    require(status == 403, 'PROVIDER_ADMIN_DENIED')
    # The port refuses a statement without exact independent authorization.
    denied = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id=m['cluster'],
        purpose=purpose,
        key_version=1,
        workload_public_sha256=m['workload_pins'][purpose],
        authorize_statement=lambda *_: False,
        clock=lambda: datetime.now(UTC),
    )
    try:
        denied.sign(approved[0])
    except ValueError:
        pass
    else:
        raise ValueError('UNAUTHORIZED_STATEMENT_ACCEPTED')
    if purpose == 'measurement':
        from scripts.devcontainer.worker_authority_principals import appointment_fingerprint
        from scripts.devcontainer.worker_result_key_delivery import (
            authorize_result_key,
            result_key_candidate,
            sign_result_key,
            signed_result_key,
        )
        from scripts.devcontainer.worker_result_session import ResultWorkerSession
        from tests.integrations.test_result_worker_delivery_5557 import context

        p, keys, value, now = context.__wrapped__()
        p = replace(
            p,
            project=m['project'],
            cluster=m['cluster'],
            runtime_root=bytes.fromhex(m['pins']['measurement']),
            review_root=bytes.fromhex(m['pins']['review']),
            measurement_identity_ref=m['workload_pins']['measurement'],
            review_identity_ref=m['workload_pins']['review'],
        )
        value = replace(value, appointment=appointment_fingerprint(p), project=p.project)
        worker = ResultWorkerSession(value)
        offer = worker.offer()
        candidate = result_key_candidate(p, value, offer, issued_at=now, now=now)
        require(candidate is not None, 'NATIVE_RESULT_KEY_CANDIDATE')
        auth = authorize_result_key(
            p,
            keys['reviewer'],
            value,
            offer,
            candidate,
            observed_launch_nonce=value.scope['launch_nonce'],
            signing_nonce='c' * 64,
            delivery_nonce='d' * 64,
            now=now,
        )
        require(auth is not None, 'NATIVE_RESULT_KEY_AUTHORIZATION')
        kwargs = dict(signing_nonce='c' * 64, delivery_nonce='d' * 64, clock=lambda: datetime.now(UTC))
        try:
            sign_result_key(p, value, offer, candidate, auth, current=lambda: None, **kwargs)
        except ValueError:
            pass
        else:
            raise ValueError('NATIVE_RESULT_KEY_NONCURRENT_ACCEPTED')
        sig = sign_result_key(p, value, offer, candidate, auth, current=lambda: value, **kwargs)
        wire = signed_result_key(candidate, sig, p.runtime_root, now=datetime.now(UTC))
        require(json.loads(wire)['payload']['public_key'] == offer.public_key.hex(), 'NATIVE_RESULT_KEY_READBACK')
        print('NATIVE_RESULT_KEY_SIGNATURE=PASS; stale authorization refused', flush=True)
        # Exercise the fixed guarded role pipe against the real native Transit
        # signer. The reviewer key here is synthetic test-only; the deployed
        # reviewer role is a separate network-disabled process.
        from concurrent.futures import ThreadPoolExecutor

        from app.bootstrap.result_transaction_operator import LaunchIdentity
        from scripts.devcontainer import worker_result_key_transport as delivery_transport

        launch = LaunchIdentity(value.scope['task_id'], value.scope['launch_nonce'], 'a' * 64)
        req = delivery_transport.DeliveryRequest(value, offer, 'e' * 64, 'f' * 64)
        approved = delivery_transport.authorize_delivery(
            p, keys['reviewer'], delivery_transport.delivery_request_wire(req), now=datetime.now(UTC)
        )
        require(approved is not None, 'NATIVE_GUARDED_RESULT_APPROVAL')
        assert approved is not None
        checked = delivery_transport.decode_authorized_delivery(approved, p, now=datetime.now(UTC))
        require(checked is not None, 'NATIVE_GUARDED_RESULT_CANONICAL')
        assert checked is not None
        with ThreadPoolExecutor(max_workers=1) as pool:
            read_in, write_in = os.pipe()
            read_out, write_out = os.pipe()
            with (
                os.fdopen(read_in, 'rb') as child_reader,
                os.fdopen(write_out, 'wb') as child_writer,
                os.fdopen(write_in, 'wb') as parent_writer,
                os.fdopen(read_out, 'rb') as parent_reader,
            ):

                def custody():
                    try:
                        delivery_transport.serve_prewarmed_guarded(
                            p, 'custody', launch, child_reader, child_writer, current=lambda: True
                        )
                    finally:
                        child_writer.close()

                child = pool.submit(custody)
                require(
                    json.loads(delivery_transport._line(parent_reader))
                    == delivery_transport.guarded_ready('custody', launch),
                    'NATIVE_GUARDED_PREWARM_READY',
                )
                delivery_transport._send(parent_writer, delivery_transport.custody_packet(approved))
                nonces = set()
                while True:
                    frame = json.loads(delivery_transport._line(parent_reader))
                    if frame['kind'] == 'signed-result-key':
                        require(len(nonces) == 3, 'NATIVE_GUARDED_RESULT_CHALLENGES')
                        guarded_sig = bytes.fromhex(frame['signature'])
                        break
                    nonce = frame['challenge']
                    require(
                        frame['kind'] == 'verify-current' and nonce not in nonces, 'NATIVE_GUARDED_RESULT_CHALLENGE'
                    )
                    nonces.add(nonce)
                    proof = delivery_transport.confirm_current_context(
                        p, keys['reviewer'], value, nonce=nonce, now=datetime.now(UTC)
                    )
                    require(proof is not None, 'NATIVE_GUARDED_RESULT_CURRENTNESS')
                    assert proof is not None
                    delivery_transport._send(parent_writer, delivery_transport.current_response(value, proof))
                child.result(timeout=5)
        guarded_wire = signed_result_key(checked.candidate, guarded_sig, p.runtime_root, now=datetime.now(UTC))
        require(
            json.loads(guarded_wire)['payload']['public_key'] == offer.public_key.hex(),
            'NATIVE_GUARDED_RESULT_READBACK',
        )
        print(
            'NATIVE_GUARDED_RESULT_KEY=PASS; prewarmed launch, three fresh exact challenges, native signature verified',
            flush=True,
        )

    print('NATIVE_' + purpose.upper() + '_CUSTODY=PASS')


def integrated_harness():
    from dataclasses import replace
    from datetime import datetime

    from app.infrastructure_automation.remote_worker_review import worker_review_selector
    from scripts.devcontainer.worker_authority_inputs import WorkerArtifact
    from tests.integrations import test_worker_authority_controller_6460 as fixture

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    fixture.NOW = datetime.fromisoformat(m['fixture_now'])
    h = fixture.Harness()
    h.policy = replace(
        h.policy,
        project=m['project'],
        review_root=bytes.fromhex(m['pins']['review']),
        runtime_root=bytes.fromhex(m['pins']['measurement']),
    )
    artifact = WorkerArtifact('linux/amd64', None, m['manifest'], m['config'])
    current = replace(
        h.deployment.current,
        worker_identity='automation@' + m['consumers']['automation-worker']['Id'][:12],
        runtime_id=m['consumers']['automation-worker']['Id'],
        runtime_revision=m['revision'],
        artifact=artifact,
    )
    h.deployment = replace(h.deployment, current=current, volume=m['volume'], consumers=m['consumers'])
    h.observation = replace(
        h.observation,
        selector=worker_review_selector(current.source, current.target, worker_identity=current.worker_identity),
        runtime_id=current.runtime_id,
        runtime_revision=current.runtime_revision,
        artifact=artifact,
    )
    h.provenance = replace(h.provenance, artifact=artifact)
    return m, fixture, h


def isolated_custodian(purpose):
    from datetime import UTC, datetime

    from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody

    m, fixture, h = integrated_harness()
    captured = []

    def capture(statement):
        captured.append(statement)
        raise ValueError('Synthetic independent statement projection only.')

    controller = h.controller()
    if purpose == 'review':
        controller._request_worker_review = capture
        require(controller.prepare_worker_review() is None, 'FIXTURE_PROJECTION')
    else:
        measurement = fixture._source_only_measurement(h)
        controller._request_runtime_measurement = capture
        require(controller.prepare_runtime_measurement(lambda: measurement) is None, 'FIXTURE_PROJECTION')
    require(len(captured) == 1, 'EXACT_APPROVED_STATEMENT')
    statement = base64.b64decode(sys.stdin.buffer.readline(24000).strip(), validate=True)
    require(statement == captured[0], 'INDEPENDENT_STATEMENT_MISMATCH')
    port = OpenBaoWorkerCustody(
        policy=h.policy,
        cluster_id=m['cluster'],
        purpose=purpose,
        key_version=1,
        workload_public_sha256=m['workload_pins'][purpose],
        authorize_statement=lambda policy, selected, content: (
            policy == h.policy and selected == purpose and content == captured[0]
        ),
        clock=lambda: datetime.now(UTC),
    )
    signed = port.sign(statement)
    print(json.dumps({'custodian_id': signed.custodian_id, 'signature': signed.signature.hex()}), flush=True)


def isolated_writer():
    from scripts.devcontainer.worker_authority_controller import CustodianSignature

    _, fixture, h = integrated_harness()
    directory = Path('/run/kaori/automation-worker-authority')
    require(os.geteuid() == 0, 'ROOT_WRITER')
    require(not Path('/run/kaori/worker-authority-custody').exists(), 'NO_PRIVATE_CUSTODY_IN_WRITER')
    # Public pins only, from synthetic fixture enrollment.
    for name, key in (('root.pub', h.policy.review_root), ('runtime-root.pub', h.policy.runtime_root)):
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o444)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(key.hex().encode())

    def request(purpose):
        def sign_statement(statement):
            print(
                json.dumps({'purpose': purpose, 'statement': base64.b64encode(statement).decode('ascii')}), flush=True
            )
            response = json.loads(sys.stdin.readline(1024))
            return CustodianSignature(response['custodian_id'], bytes.fromhex(response['signature']))

        return sign_statement

    def authorized_delivery(policy, purpose, statement):
        return (
            policy == h.policy and purpose in PURPOSES and json.loads(statement)['selector'] == h.observation.selector
        )

    # Instrument only this disposable native custody fixture. This is the real
    # root atomic writer, with synthetic controller input ports (not the
    # launcher fresh DB/observer challenge yet).
    from scripts.devcontainer import worker_authority_controller as writer_module

    original_install = writer_module.install_worker_authority_candidate

    def timed_install(**kw):
        checkpoints = []
        original_current = kw['verify_current']

        def current():
            started = time.monotonic()
            try:
                return original_current()
            finally:
                checkpoints.append(round(time.monotonic() - started, 6))

        kw['verify_current'] = current
        started = time.monotonic()
        output = original_install(**kw)
        print(
            'NATIVE_ROOT_WRITER_TIMING='
            + json.dumps(
                {
                    'purpose': kw['purpose'],
                    'checkpoints': checkpoints,
                    'elapsed': round(time.monotonic() - started, 6),
                }
            ),
            file=sys.stderr,
            flush=True,
        )
        return output

    writer_module.install_worker_authority_candidate = timed_install
    controller = h.controller()
    controller._request_worker_review = request('review')
    require(controller.deliver_worker_review(authorize_delivery=authorized_delivery), 'NATIVE_TO_WRITER_REVIEW')
    measurement = fixture._source_only_measurement(h)
    controller._request_runtime_measurement = request('measurement')
    require(
        controller.deliver_runtime_measurement(lambda: measurement, authorize_delivery=authorized_delivery),
        'NATIVE_TO_WRITER_MEASUREMENT',
    )
    print('NATIVE_TO_ROOT_WRITER=PASS', flush=True)


def isolated_reader():
    from datetime import UTC, datetime, timedelta

    from app.infrastructure_automation.kubernetes.source_policy import SOURCE_CANDIDATE_SHA
    from app.infrastructure_automation.remote_preflight_source import REMOTE_CANDIDATE_SHA, RemoteSourceReview
    from app.infrastructure_automation.remote_preflight_target import RemoteTargetReview
    from app.infrastructure_automation.remote_runtime_measurement import _selector, _verify_receipt
    from app.infrastructure_automation.remote_worker_review import resolve_remote_worker_review

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    initial = datetime.fromisoformat(m['fixture_now'])
    now = datetime.now(UTC)
    runtime = m['consumers']['automation-worker']['Id']
    identity = 'automation@' + runtime[:12]
    source = RemoteSourceReview(REMOTE_CANDIDATE_SHA, '1' * 64)
    ee = 'sha256:' + '2' * 64
    target = RemoteTargetReview(
        7, 8, SOURCE_CANDIDATE_SHA, ee, '3' * 64, '4' * 64, '5' * 64, (), initial + timedelta(minutes=5)
    )
    require(
        os.geteuid() == 1000 and os.statvfs('/run/kaori/automation-worker-authority').f_flag & os.ST_RDONLY,
        'RO_CONSUMER',
    )
    require(not Path('/run/kaori/worker-authority-custody').exists(), 'NO_PRIVATE_CUSTODY_IN_CONSUMER')
    review = resolve_remote_worker_review(source, target, worker_identity=identity, now=now)
    require(review is not None and not review.execution_authorized, 'REAL_REVIEW_READBACK')
    expiry = (initial + timedelta(minutes=2)).isoformat()
    flags = {'runtime_activation_authorized': False, 'execution_authorized': False, 'mutation_authorized': False}
    request = {
        'connection_id': 7,
        'requested_by': 8,
        'request_fingerprint': 'd' * 64,
        'profile_sha': SOURCE_CANDIDATE_SHA,
        'remote_candidate_sha': REMOTE_CANDIDATE_SHA,
        'expires_at': expiry,
        'inventory_fingerprint': target.inventory_fingerprint,
        'host_registry_fingerprint': target.host_registry_fingerprint,
        'access_fingerprint': target.access_fingerprint,
        'execution_environment_digest': ee,
        **flags,
    }
    ack = {
        'connection_id': 7,
        'requested_by': 8,
        'acknowledged_by': 14,
        'request_fingerprint': 'd' * 64,
        'acknowledgement_fingerprint': 'e' * 64,
        'expires_at': expiry,
        'acknowledged_at': (initial - timedelta(seconds=20)).isoformat(),
        **flags,
    }
    selector = _selector(
        request,
        ack,
        connection_id=7,
        maker_id=8,
        checker_id=14,
        worker_identity=identity,
        runtime_identity=runtime,
        request_fingerprint='d' * 64,
    )
    require(selector is not None, 'MEASUREMENT_SELECTOR')
    proof = _verify_receipt(
        selector, acknowledged_at=initial - timedelta(seconds=20), deadline=initial + timedelta(minutes=2), now=now
    )
    require(proof is not None and not proof.execution_authorized, 'REAL_MEASUREMENT_READBACK')
    print('ACTUAL_NATIVE_TO_RO_READER=PASS', flush=True)


def connected_fixture(tool_image, worker_ref, config, revision, source, public, tls, identities, network, metadata):
    from datetime import UTC, datetime

    project = metadata['project']
    volume = project + '-automation-worker-authority'
    writer_name = project + '-writer-native-fixture'
    require(run(['docker', 'inspect', '--type', 'container', writer_name]).returncode != 0, 'FRESH_WRITER_FIXTURE')
    require(run(['docker', 'volume', 'inspect', volume]).returncode != 0, 'FRESH_FIXTURE_VOLUME')
    checked(
        [
            'docker',
            'volume',
            'create',
            '--label',
            'org.kaori.automation-worker-authority.project=' + project,
            '--label',
            'org.kaori.automation-worker-authority.purpose=independent-review',
            volume,
        ],
        'FIXTURE_VOLUME',
    )
    created = []
    module = 'tests.integrations.worker_authority_custody_native_6460'
    writer_process = None
    try:
        metadata['manifest'] = worker_ref.split('@', 1)[1]
        metadata['config'] = config
        metadata['revision'] = revision
        consumers = {}
        for service, image in [('workspace', tool_image), ('automation-worker', worker_ref)]:
            name = project + '-' + service + '-native-fixture'
            checked(
                [
                    'docker',
                    'run',
                    '-d',
                    '--name',
                    name,
                    '--network',
                    'none',
                    '--read-only',
                    '--user',
                    '1000:1000',
                    '--label',
                    'com.docker.compose.project=' + project,
                    '--label',
                    'com.docker.compose.service=' + service,
                    '--mount',
                    f'type=volume,src={volume},dst=/run/kaori/automation-worker-authority,readonly,volume-nocopy',
                    '--mount',
                    f'type=bind,src={source},dst=/qa,readonly',
                    '--mount',
                    f'type=bind,src={public},dst=/fixture,readonly',
                    '--workdir',
                    '/qa',
                    '-e',
                    'PYTHONDONTWRITEBYTECODE=1',
                    '--entrypoint',
                    'sleep',
                    image,
                    '300',
                ],
                'FIXTURE_CONSUMER',
            )
            created.append(name)
            row = json.loads(checked(['docker', 'inspect', '--type', 'container', name], 'OBSERVE_FIXTURE'))[0]
            consumers[service] = {k: row[k] for k in ('Id', 'Image', 'State', 'Mounts')}
            consumers[service]['Config'] = {'Labels': row['Config']['Labels']}
            consumers[service]['HostConfig'] = {
                k: row['HostConfig'].get(k) for k in ('Privileged', 'Binds', 'VolumesFrom', 'Mounts', 'Tmpfs')
            }
        require(consumers['automation-worker']['Image'] == metadata['manifest'], 'EXACT_FIXTURE_MANIFEST')
        require(
            consumers['automation-worker']['Config']['Labels']['org.opencontainers.image.revision'] == revision,
            'EXACT_FIXTURE_REVISION',
        )
        metadata['consumers'] = consumers
        metadata['volume'] = json.loads(checked(['docker', 'volume', 'inspect', volume], 'OBSERVE_VOLUME'))
        metadata['fixture_now'] = datetime.now(UTC).isoformat()
        (public / 'metadata.json').write_text(json.dumps(metadata))
        common = [
            'docker',
            'run',
            '--rm',
            '--pull',
            'never',
            '--read-only',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=128m',
            '-e',
            'PYTHONDONTWRITEBYTECODE=1',
            '--mount',
            f'type=bind,src={source},dst=/qa,readonly',
            '--mount',
            f'type=bind,src={public},dst=/fixture,readonly',
            '--workdir',
            '/qa',
            '--entrypoint',
            'python',
        ]
        writer_process = subprocess.Popen(
            common
            + [
                '-i',
                '--name',
                writer_name,
                '--network',
                'none',
                '--user',
                '0:0',
                '--mount',
                f'type=volume,src={volume},dst=/run/kaori/automation-worker-authority,volume-nocopy',
                tool_image,
                '-m',
                module,
                'writer',
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        # Fixture harness relays only public canonical statement and signature.
        # The native custodian and writer share neither a JWT key nor a writable mount.
        for expected in PURPOSES:
            require(bool(select.select([writer_process.stdout], [], [], 25)[0]), 'WRITER_STATEMENT_TIMEOUT')
            line = writer_process.stdout.readline(24000)
            message = json.loads(line)
            require(message['purpose'] == expected, 'PURPOSE_ORDER')
            statement = base64.b64decode(message['statement'], validate=True)
            private = identities / (expected + '.pem')
            reply = checked(
                common
                + [
                    '-i',
                    '--network',
                    network,
                    '--user',
                    '1000:1000',
                    '--mount',
                    f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                    '--mount',
                    f'type=bind,src={private},dst=/run/kaori/worker-authority-custody/{expected}.pem,readonly',
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                    tool_image,
                    '-m',
                    module,
                    'custodian-' + expected,
                ],
                'INDEPENDENT_NATIVE_SIGNATURE',
                base64.b64encode(statement) + b'\n',
            )
            signed = json.loads(reply)
            require(re.fullmatch(r'[a-f0-9]{128}', signed['signature']) is not None, 'SIGNATURE_SHAPE')
            writer_process.stdin.write(json.dumps(signed) + '\n')
            writer_process.stdin.flush()
        output, stderr = writer_process.communicate(timeout=20)
        require(writer_process.returncode == 0 and 'NATIVE_TO_ROOT_WRITER=PASS' in output, 'CONNECTED_WRITER')
        print('NATIVE_TO_ROOT_WRITER=PASS', flush=True)
        for line in stderr.splitlines():
            if line.startswith('NATIVE_ROOT_WRITER_TIMING='):
                print(line, flush=True)
        for name in created:
            result = checked(
                ['docker', 'exec', '-w', '/qa', name, 'python', '-m', module, 'reader'], 'CONNECTED_RO_READER'
            )
            require(b'ACTUAL_NATIVE_TO_RO_READER=PASS' in result, 'CONNECTED_RO_READER')
            print('ACTUAL_NATIVE_TO_RO_READER=PASS', flush=True)
        print('CONNECTED_NATIVE_CUSTODY_DELIVERY=PASS', flush=True)
    finally:
        if writer_process is not None and writer_process.poll() is None:
            writer_process.terminate()
            writer_process.wait(timeout=10)
        if run(['docker', 'inspect', '--type', 'container', writer_name]).returncode == 0:
            checked(['docker', 'rm', '-f', writer_name], 'FIXTURE_WRITER_CLEANUP')
        for name in created:
            checked(['docker', 'rm', '-f', name], 'FIXTURE_CONSUMER_CLEANUP')
        checked(['docker', 'volume', 'rm', volume], 'FIXTURE_AUTHORITY_VOLUME_CLEANUP')
        print('CONNECTED_FIXTURE_CLEANED', flush=True)


def runtime_metadata_fixture(purpose):
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
        acquire_worker_custody_token,
        worker_custody_contract,
    )

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    transport, token = acquire_worker_custody_token(
        project=m['project'],
        purpose=purpose,
        cluster_id=m['cluster'],
        expected_public_sha256=m['workload_pins'][purpose],
    )
    _, _, mount, key = worker_custody_contract(m['project'], purpose)
    root = bytes.fromhex(m['pins'][purpose])
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', m['cluster'], '', mount, key, 1, hashlib.sha256(root).hexdigest()
    )
    status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
    require(status == 200 and qualify_transit_public_key(response['data'], binding) == root, 'RUNTIME_PIN_READBACK')
    for other in ('review', 'measurement', 'admission', 'transition'):
        if other == purpose:
            continue
        _, _, other_mount, other_key = worker_custody_contract(m['project'], other)
        status, _ = transport._request(f'/v1/{other_mount}/keys/{other_key}', token=token)
        require(status == 403, 'CROSS_PURPOSE_METADATA_DENIED')
        status, _ = transport._request(
            f'/v1/{other_mount}/sign/{other_key}',
            method='POST',
            token=token,
            payload={'input': base64.b64encode(b'fixture denial').decode('ascii'), 'key_version': 1},
        )
        require(status == 403, 'CROSS_PURPOSE_SIGN_DENIED')
    status, _ = transport._request(f'/v1/{mount}/keys/{key}/rotate', method='POST', token=token, payload={})
    require(status == 403, 'KEY_LIFECYCLE_DENIED')
    print('NATIVE_' + purpose.upper() + '_RUNTIME_METADATA=PASS', flush=True)

    # Actual purpose-specific signing using only disposable OpenBao identities.
    from dataclasses import replace
    from datetime import UTC, datetime

    from app.bootstrap.runtime_decision_operator import project_current_decisions
    from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins
    from scripts.devcontainer.runtime_decision_delivery import (
        authorize_decision,
        decision_candidates,
        sign_decision,
        verify_candidate_signature,
        verify_decision_authorization,
    )
    from tests.integrations.test_runtime_decision_delivery_5562 import current

    p, keys, ledger, prep, review, scope, now, h = current.__wrapped__()
    p = replace(
        p,
        project=m['project'],
        cluster=m['cluster'],
        review_root=bytes.fromhex(m['pins']['review']),
        runtime_root=bytes.fromhex(m['pins']['measurement']),
        review_identity_ref=m['workload_pins']['review'],
        measurement_identity_ref=m['workload_pins']['measurement'],
    )
    pins = RuntimeAuthorityPins(
        p.project,
        p.cluster,
        p.source_revision,
        'sha256:' + 'e' * 64,
        '1' * 64,
        '2' * 64,
        bytes.fromhex(m['pins']['admission']),
        bytes.fromhex(m['pins']['transition']),
        m['workload_pins']['admission'],
        m['workload_pins']['transition'],
    )
    projection = project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    require(projection is not None, 'RUNTIME_DECISION_PROJECTION')
    candidates = decision_candidates(p, pins, projection, h.deployment.current.source, issued=now, now=now)
    require(candidates is not None, 'RUNTIME_DECISION_CANDIDATES')
    candidate = next(c for c in candidates if c.purpose == purpose)
    proof = authorize_decision(
        p, keys['reviewer'], candidate, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=now
    )

    def authorized():
        return verify_decision_authorization(
            p, candidate, proof, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=datetime.now(UTC)
        )

    try:
        sign_decision(p, pins, candidate, current=lambda: False, clock=lambda: datetime.now(UTC))
    except ValueError:
        pass
    else:
        raise ValueError('UNAUTHORISED_RUNTIME_DECISION_SIGNATURE')
    signature = sign_decision(p, pins, candidate, current=authorized, clock=lambda: datetime.now(UTC))
    require(
        verify_candidate_signature(candidate, root, signature, now=datetime.now(UTC)),
        'NATIVE_RUNTIME_DECISION_SIGNATURE',
    )
    print('NATIVE_' + purpose.upper() + '_DECISION_SIGNATURE=PASS', flush=True)


def material_broker_fixture(mode):
    """Actual provider-native token issuance and exact version read, synthetic material only."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256
    from unittest.mock import patch

    from cryptography.hazmat.primitives import serialization

    from app.access.scope_policy import CredentialIssuerScope
    from app.bootstrap.ssh_material_broker import (
        acquire_material_broker_issuer,
        install_material_broker,
        material_broker_plan,
        read_material_with_issuer,
    )
    from app.common.credential_version_proof import CredentialVersionSelector, ProviderCredentialVersionSelector
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.secrets_pki.issuer_authority import (
        DeploymentAuthority,
        deployment_identity_ref,
        resolve_deployment_authority,
    )
    from app.secrets_pki.native_credential_reader import NativeCredentialSelection

    m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
    now = datetime.now(UTC)
    transit = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', m['cluster'], '', 'issuer', 'fixture', 1, 'a' * 64
    )
    scope = CredentialIssuerScope(1, 'openbao', '', 'kaori-automation', 'b' * 64)
    scope = replace(scope, deployment_ref=deployment_identity_ref(scope, transit))
    deployment = DeploymentAuthority(
        scope, transit, 1, 2, now - timedelta(minutes=1), now + timedelta(minutes=5), 'c' * 64
    )
    if mode == 'broker-facts':
        verified = resolve_deployment_authority(scope, now=now)
        require(verified is not None and verified.transit == transit, 'GATED_SIGNED_ISSUER_RECEIPT')
        assert verified is not None
        deployment = verified
        print('GATED_SIGNED_ISSUER_AUTHORITY=PASS; native readonly independent receipt', flush=True)
    path = m['broker_path']
    selector = ProviderCredentialVersionSelector(
        'openbao',
        scope.deployment_ref,
        1,
        str(uuid4()),
        1,
        CredentialVersionSelector(
            1,
            '',
            'kaori-automation',
            sha256(path.encode()).hexdigest(),
            1,
            datetime.fromisoformat(m['broker_created'].replace('Z', '+00:00')).astimezone(UTC).isoformat(),
        ),
    )
    selection = NativeCredentialSelection(selector, deployment, path)
    plan = material_broker_plan(selection, project=m['project'])
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    if mode == 'broker-install':
        root = sys.stdin.readline().strip()
        public = serialization.load_pem_public_key(Path(MATERIAL + '/broker.pub').read_bytes())
        try:
            install_material_broker(
                selection,
                project=m['project'],
                public_key=public,
                transport=transport,
                bootstrap_root=root,
                authority_current=lambda _: False,
            )
        except ValueError:
            pass
        else:
            # SecretProviderError is a ValueError.
            raise ValueError('UNAPPROVED_BROKER_INSTALLED')
        from cryptography.hazmat.primitives.asymmetric import rsa

        from app.bootstrap.ssh_material_broker import material_broker_install_fingerprint
        from app.bootstrap.ssh_material_broker_preparation import MaterialBrokerInstallIntent
        from scripts import ssh_material_broker_recovery as broker_recovery
        from scripts.devcontainer.worker_broker_plan_transport import key_pin
        from tests.unit.test_worker_authority_principals_6460 import fixture as fixture_appointment

        assert isinstance(public, rsa.RSAPublicKey)
        p, _ = fixture_appointment()
        p = replace(p, project=m['project'], cluster=m['cluster'])
        prepared = (
            selection,
            MaterialBrokerInstallIntent(
                material_broker_install_fingerprint(selection, project=p.project, public_key=public),
                key_pin(public),
                'a' * 64,
                'b' * 64,
                ('c' * 64, 'd' * 64, 'e' * 64),
                'f' * 64,
                min(deployment.expires_at, datetime.now(UTC) + timedelta(minutes=2)),
            ),
        )
        # Only the canonical DB plan is synthetic here. Native writes execute
        # through the actual provider-only recovery adapter; no root token is
        # passed to any DB/signer process.
        broker = broker_recovery.BrokerRecovery(p, public, prepared, confirmed=True, reconcile=True)
        with patch.object(broker_recovery, 'request_current', return_value=prepared) as refresh:
            broker.enroll(transport, root)
            require(broker.installed and refresh.call_count >= 7, 'NATIVE_GUARDED_BROKER_INSTALL_READBACK')
        print(
            'NATIVE_GUARDED_BROKER_RECOVERY_ADAPTER=PASS; synthetic current plan and real initial-only native writes',
            flush=True,
        )
        completed = broker_recovery.BrokerRecovery(p, public, prepared, confirmed=True, reconcile=True)
        with (
            patch.object(broker_recovery, 'request_current', return_value=prepared),
            patch.object(broker_recovery, 'install_material_broker', side_effect=ValueError('BROKER_REPLAY_REFUSED')),
        ):
            completed.enroll(transport, root)
            require(completed.installed, 'NATIVE_BROKER_RECONCILIATION_COMPLETE')
        print(
            'NATIVE_BROKER_RECONCILIATION=PASS; absent initial install and exact complete metadata-only readback',
            flush=True,
        )
        try:
            install_material_broker(
                selection,
                project=m['project'],
                public_key=public,
                transport=transport,
                bootstrap_root=root,
                authority_current=lambda _: True,
            )
        except ValueError:
            pass
        else:
            raise ValueError('BROKER_REPEATED_CREATE')
        print('NATIVE_MATERIAL_BROKER_INSTALL=PASS', flush=True)
    elif mode == 'broker-facts':
        # Only the disposable native fixture uses this explicit test path.
        # The exact production worker still requires committed signed authorization.
        deadline = datetime.now(UTC) + timedelta(seconds=42)
        if m.get('parent_bridge') is True:
            # Mirror the production prewarmed worker: local imports and public
            # receipt/plan qualification only while kernel gate stays closed.
            # No broker authentication/material/SSH until the committed parent
            # hands over its actual bounded deadline through the private pipe.
            print('GATED_NATIVE_LOCAL_READY', flush=True)
            deadline = datetime.fromisoformat(sys.stdin.readline().strip())
            require(datetime.now(UTC) < deadline <= datetime.now(UTC) + timedelta(seconds=90), 'GATED_DEADLINE')
        print('GATED_NATIVE_BROKER_ACQUIRE', flush=True)
        transport, parent = acquire_material_broker_issuer(
            plan, cluster_id=m['cluster'], expected_public_sha256=m['broker_pin']
        )
        print('GATED_NATIVE_BROKER_ACQUIRED', flush=True)
        checks = 0

        def current():
            nonlocal checks
            checks += 1
            if m.get('broker_callback_latency') is True:
                # The second independently authenticated check precedes the
                # native child-token issue. Model the measured X300 handoff
                # there, not only before entering the provider boundary.
                time.sleep(2.5 if checks == 2 else 0.9)
            return datetime.now(UTC) < deadline

        material = read_material_with_issuer(
            selection,
            project=m['project'],
            transport=transport,
            issuer_token=parent,
            deadline=deadline,
            authority_current=current,
        )
        require(checks == 8, 'GATED_BROKER_CURRENTNESS_COUNT')
        print(f'GATED_NATIVE_MATERIAL_READ; currentness_checks={checks}', flush=True)
        require(transport._request('/v1/auth/token/lookup-self', token=parent)[0] == 403, 'GATED_PARENT_RETIRED')
        require(material.private_key.public_key().public_bytes_raw().hex() == m['broker_ssh_public'], 'GATED_KEY_MATCH')
        gated_remote_facts(m, material)
    else:
        from app.common.secret_provider_contracts import SecretProviderError

        transport, parent = acquire_material_broker_issuer(
            plan, cluster_id=m['cluster'], expected_public_sha256=m['broker_pin']
        )
        require(
            transport._request('/v1/auth/token/renew-self', method='POST', token=parent, payload={})[0] == 403,
            'BROKER_PARENT_RENEW_DENIED',
        )
        require(
            transport._request('/v1/kaori-automation/data/' + path, token=parent, kv2_version=1)[0] == 403,
            'BROKER_PARENT_DATA_DENIED',
        )
        with patch('app.secrets_pki.native_credential_reader.resolve_deployment_authority', return_value=deployment):
            material = read_material_with_issuer(
                selection,
                project=m['project'],
                transport=transport,
                issuer_token=parent,
                deadline=datetime.now(UTC) + timedelta(seconds=42),
                authority_current=lambda: True,
            )
        require(
            material.private_key.public_key().public_bytes_raw().hex() == m['broker_ssh_public'],
            'BROKER_MATERIAL_PUBLIC_MATCH',
        )
        require(transport._request('/v1/auth/token/lookup-self', token=parent)[0] == 403, 'BROKER_PARENT_RETIRED')
        transport, parent = acquire_material_broker_issuer(
            plan, cluster_id=m['cluster'], expected_public_sha256=m['broker_pin']
        )
        try:
            read_material_with_issuer(
                selection,
                project=m['project'],
                transport=transport,
                issuer_token=parent,
                deadline=datetime.now(UTC) + timedelta(seconds=42),
                authority_current=lambda: False,
            )
        except SecretProviderError:
            pass
        else:
            raise ValueError('BROKER_STALE_READ_ACCEPTED')
        require(transport._request('/v1/auth/token/lookup-self', token=parent)[0] == 403, 'BROKER_STALE_PARENT_RETIRED')
        print('NATIVE_MATERIAL_BROKER_READ=PASS; scoped parent/child retired', flush=True)


def gated_remote_facts(metadata, material):
    from app.infrastructure_automation.ephemeral_ssh import SSHMaterialTarget, _worker_tmpfs_root, prepare_ephemeral_ssh
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
    from app.infrastructure_automation.remote_preflight_source import prepare_remote_source_candidate
    from app.infrastructure_automation.remote_runner_execution import _collect_supervised_native_facts
    from app.infrastructure_automation.remote_runner_inputs import prepare_remote_runner_inputs
    from scripts.devcontainer.worker_result_runtime import require_result_worker_identity

    require_result_worker_identity()
    root = _worker_tmpfs_root()
    before = set(root.iterdir())
    hosts = tuple(
        SSHMaterialTarget(row['alias'], row['address'], 2222, row['host_key'], row['host_key_digest'], material)
        for row in metadata['fixture_hosts']
    )
    targets = tuple(RemoteFactsTarget(row['alias'], row['asset_id'], row['role']) for row in metadata['fixture_hosts'])
    start = time.monotonic()
    with prepare_remote_source_candidate('/fixture-source') as source, prepare_ephemeral_ssh(hosts) as ssh:
        # Standalone gate test separately proves direct strict SSH. The composed
        # performance fixture mirrors the production worker: Ansible consumes
        # the exact same pinned SSH configuration and must normalize all three
        # hosts with effective uid 1000; no redundant per-host SSH command.
        if metadata.get('parent_bridge') is not True:
            # Exact strict SSH file contract, no credential echo or forwarded agent.
            for host in hosts:
                result = subprocess.run(
                    ['ssh', '-F', str(ssh.config), host.alias, 'id -u'], capture_output=True, timeout=10
                )
                if result.returncode:
                    category = next(
                        (
                            label
                            for label, token in (
                                ('auth', b'Permission denied'),
                                ('timeout', b'timed out'),
                                ('host-key', b'Host key verification failed'),
                                ('identity', b'No user exists'),
                            )
                            if token in result.stderr
                        ),
                        'other',
                    )
                    print(f'GATED_SSH_REFUSED={category}; exit={result.returncode}', flush=True)
                require(result.returncode == 0 and result.stdout.strip() == b'1000', 'GATED_EXACT_SSH_FIXTURE')
            print('GATED_NATIVE_BROKER_SSH=PASS; 3/3 disposable SSH targets; scoped token retired', flush=True)
        else:
            print('GATED_NATIVE_STRICT_SSH_CONFIG_READY; exact native Ansible facts must qualify all 3', flush=True)
        print('GATED_RUNNER_INPUT_PREPARATION', flush=True)
        with prepare_remote_runner_inputs(source, ssh, targets) as inputs:
            print('GATED_RUNNER_INPUT=PASS', flush=True)
            os.environ.clear()
            os.environ.update(dict(inputs.replacement_environment))
            # Disposable diagnostics: classify exact Runner boundary/result and
            # callback transitions without logging any event contents, SSH key,
            # raw facts, provider response or exception message.
            from unittest.mock import patch

            from app.infrastructure_automation import remote_runner_execution as native_runner
            from app.infrastructure_automation.remote_preflight_facts import RemoteFactsStream

            original_event = RemoteFactsStream.event_handler
            original_run = native_runner._run_prepared_native
            original_supervisor = native_runner._run_supervised_native
            counters = {}

            def observed_event(stream, event):
                kind = event.get('event') if isinstance(event, dict) else None
                label = (
                    kind
                    if kind
                    in {
                        'runner_on_ok',
                        'runner_on_start',
                        'runner_on_failed',
                        'runner_on_unreachable',
                        'runner_on_skipped',
                        'playbook_on_stats',
                        'playbook_on_start',
                        'playbook_on_task_start',
                        'playbook_on_play_start',
                    }
                    else 'other'
                )
                counters[label] = counters.get(label, 0) + 1
                was_denied = stream.cancel_callback()
                result = original_event(stream, event)
                if not was_denied and stream.cancel_callback():
                    print('GATED_RUNNER_STREAM_DENIED=' + label, flush=True)
                return result

            def observed_run(**kwargs):
                print('GATED_RUNNER_NATIVE_STARTED', flush=True)
                try:
                    outcome = original_run(**kwargs)
                    print(f'GATED_RUNNER_NATIVE_TERMINAL={outcome.status}; rc={outcome.rc}', flush=True)
                    return outcome
                except Exception:
                    print('GATED_RUNNER_NATIVE_EXCEPTION', flush=True)
                    raise

            def observed_supervisor(callback):
                print(
                    f'GATED_RUNNER_SUPERVISOR_ENTRY; tasks={len(list(Path("/proc/self/task").iterdir()))}', flush=True
                )
                try:
                    return original_supervisor(callback)
                except Exception:
                    print('GATED_RUNNER_SUPERVISOR_EXCEPTION', flush=True)
                    raise

            with (
                patch.object(RemoteFactsStream, 'event_handler', observed_event),
                patch.object(native_runner, '_run_prepared_native', observed_run),
                patch.object(native_runner, '_run_supervised_native', observed_supervisor),
            ):
                try:
                    facts = _collect_supervised_native_facts(
                        root=inputs.private_data_dir,
                        project=inputs.project_dir,
                        inventory=inputs.inventory,
                        targets=targets,
                    )
                finally:
                    print('GATED_RUNNER_EVENT_COUNTS=' + json.dumps(counters, sort_keys=True), flush=True)
            require(
                len(facts.hosts) == 3 and facts.changed is False and facts.execution_authorized is False,
                'GATED_NATIVE_FACTS',
            )
            require(all(host.effective_user_id == 1000 for host in facts.hosts), 'GATED_FACTS_NONROOT')
            if metadata.get('parent_bridge') is True:
                print(
                    'GATED_NATIVE_FACTS_WIRE='
                    + json.dumps(facts.committed_summary(), sort_keys=True, separators=(',', ':')),
                    flush=True,
                )
    require(set(root.iterdir()) == before, 'GATED_PRIVATE_TMPFS_CLEANUP')
    print(
        f'GATED_NATIVE_REMOTE_FACTS=PASS; 3/3 normalized facts; elapsed={time.monotonic() - start:.3f}s; disposable only',
        flush=True,
    )


def fixture_inventory_parser_reply(fingerprint):
    """Exact one-line fixture parser response; never an admission statement."""
    require(
        isinstance(fingerprint, str) and re.fullmatch(r'[a-f0-9]{64}', fingerprint), 'FIXTURE_INVENTORY_PARSER_REPLY'
    )
    return json.dumps({'fingerprint': fingerprint}, sort_keys=True, separators=(',', ':')).encode('ascii') + bytes([10])


def drive_parent_postgres_fixture(
    workspace, checkout, run_facts, hosts=None, prepare_gate=None, native_roles=None, inventory_ee=None
):
    # Explicit test-only connection: the DB is newly created on a dedicated
    # loopback port in the existing workspace namespace. Never use its live DB.
    import select
    from datetime import UTC, datetime

    require(
        re.fullmatch(r'[a-f0-9]{64}', workspace) is not None and checkout.startswith('/tmp/kaori-qa-'),
        'COMPOSED_FIXTURE_SCOPE',
    )
    label = uuid4().hex

    def d(*args):
        return checked(['docker', *args], 'COMPOSED_FIXTURE_DOCKER').decode().strip()

    database = d(
        'run',
        '-d',
        '--pull',
        'never',
        '--network',
        'container:' + workspace,
        '--label',
        'org.kaori.qa.temporary=' + label,
        '-e',
        'POSTGRES_PASSWORD=fixture-owner-test',
        '-e',
        'POSTGRES_DB=kaori_test',
        'postgres:16',
        'postgres',
        '-c',
        'listen_addresses=127.0.0.1',
        '-p',
        '55447',
    )
    process = None
    supervisor = None
    try:
        for _ in range(40):
            if (
                run(
                    [
                        'docker',
                        'exec',
                        database,
                        'pg_isready',
                        '-h',
                        '127.0.0.1',
                        '-p',
                        '55447',
                        '-U',
                        'postgres',
                        '-d',
                        'kaori_test',
                    ]
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            raise ValueError('COMPOSED_FIXTURE_DB_UNAVAILABLE')
        env = {
            'APP_ENV': 'testing',
            'AUTH_LOGIN_BUDGET_MATERIAL_FILE': '',
            'TEST_DATABASE_URL': 'postgresql://postgres:fixture-owner-test@127.0.0.1:55447/kaori_test',
            'KAORI_QA_POSTGRES_RUNTIME_ADMISSION': '1',
            'KAORI_QA_POSTGRES_RESULT_ATTEMPT': '1',
            'KAORI_QA_NATIVE_FACTS_PIPE': '1',
            'TEST_CELERY_BROKER_URL': 'memory://',
            'TEST_CELERY_RESULT_BACKEND': 'cache+memory://',
            'TEST_RATELIMIT_STORAGE_URI': 'memory://',
        }
        real_parent = os.environ.get('KAORI_QA_REAL_PARENT_PIPE') == '1'
        if real_parent:
            assert hosts is not None and len(hosts) == 3
            env.update(
                {
                    'KAORI_QA_REAL_PARENT_PIPE': '1',
                    'KAORI_QA_NATIVE_PUBLIC_HOSTS': json.dumps(hosts),
                    'KAORI_QA_COMPOSE_REAL_TRANSITION': '1',
                    'DATABASE_URL': env['TEST_DATABASE_URL'],
                }
            )
            if os.environ.get('KAORI_QA_REAL_MATERIAL_PLAN') == '1':
                env['KAORI_QA_REAL_MATERIAL_PLAN'] = '1'
            if os.environ.get('KAORI_QA_RENEWAL_STRESS') == '1':
                env['KAORI_QA_RENEWAL_STRESS'] = '1'
            if os.environ.get('KAORI_QA_AGED_MEASUREMENT') == '1':
                env['KAORI_QA_AGED_MEASUREMENT'] = '1'
                env['KAORI_QA_AGED_SECONDS'] = os.environ.get('KAORI_QA_AGED_SECONDS', '30')
        if native_roles is not None:
            require(real_parent and prepare_gate is not None, 'COMPOSED_NATIVE_UPSTREAM_SCOPE')
            env['KAORI_QA_NATIVE_UPSTREAM'] = json.dumps(
                {key: native_roles.metadata[key] for key in ('project', 'cluster', 'pins', 'workload_pins')}
            )
        if os.environ.get('KAORI_QA_NATIVE_SUPERVISOR') == '1':
            require(native_roles is not None and real_parent, 'COMPOSED_SUPERVISOR_FIXTURE_SCOPE')
            from tests.integrations.native_runtime_supervisor_host_5562 import NativeDecisionSupervisor

            supervisor = NativeDecisionSupervisor(native_roles, workspace=workspace, checkout=checkout)
            env['KAORI_QA_NATIVE_SUPERVISOR'] = '1'
            env['KAORI_QA_FIXTURE_HEAD'] = os.environ['KAORI_QA_FIXTURE_HEAD']
            if os.environ.get('KAORI_QA_FULL_SUPERVISOR_MEASUREMENT') == '1':
                env['KAORI_QA_FULL_SUPERVISOR_MEASUREMENT'] = '1'
            if os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1':
                env['KAORI_QA_FULL_ROLE_TRANSPORT'] = '1'
            if os.environ.get('KAORI_QA_REAL_PUBLIC_PROOFS') == '1':
                env['KAORI_QA_REAL_PUBLIC_PROOFS'] = '1'
            if os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1':
                env['KAORI_QA_OBSERVED_HEADROOM_STRESS'] = '1'
        if prepare_gate is not None:
            require(real_parent, 'COMPOSED_FIXTURE_DEFERRED_SCOPE')
            env['KAORI_QA_DEFERRED_GATE'] = '1'
        cmd = ['docker', 'exec', '-i', '-u', 'vscode', '-w', checkout]
        for k, v in env.items():
            cmd += ['-e', k + '=' + v]
        cmd += [workspace, 'python', '-B']
        require(
            run(
                cmd
                + [
                    '-c',
                    "from app import create_app;from app.extensions.db import db;from sqlalchemy import text;app=create_app('testing');ctx=app.app_context();ctx.push();assert db.session.execute(text('select current_database()')).scalar()=='kaori_test';db.session.rollback();db.create_all()",
                ],
                timeout=70,
            ).returncode
            == 0,
            'COMPOSED_FIXTURE_SCHEMA',
        )
        process = subprocess.Popen(
            cmd
            + [
                '-m',
                'pytest',
                '-q',
                '-s',
                '-p',
                'no:cacheprovider',
                (
                    'tests/integrations/test_host_access_binding_persistence_5162.py'
                    if real_parent
                    else 'tests/integrations/test_remote_runtime_consumption_4799.py'
                ),
                '-k',
                ('test_native_projection_three_persisted_hosts_benchmark' if real_parent else 'owner_connected_parent'),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        assert process.stdout is not None and process.stdin is not None
        # Only disposable harness wall time, includes schema, seed and seven-role
        # prewarm. Actual signed freshness/attempt and child calls remain bounded.
        outer_seconds = (
            240 if native_roles is not None else (150 if os.environ.get('KAORI_QA_AGED_MEASUREMENT') == '1' else 95)
        )
        if os.environ.get('KAORI_QA_FULL_SUPERVISOR_MEASUREMENT') == '1':
            outer_seconds = 300
        if os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1':
            outer_seconds = 340
        expiry = time.monotonic() + outer_seconds
        print(f'COMPOSED_FIXTURE_OUTER_BOUND={outer_seconds}s', flush=True)
        buf = bytearray()
        triggered = False
        gate_prepared = prepare_gate is None
        committed = False
        parser_completed = False
        while time.monotonic() < expiry:
            ready = select.select([process.stdout], [], [], max(0, expiry - time.monotonic()))[0]
            require(bool(ready), 'COMPOSED_FIXTURE_PIPE_TIMEOUT')
            raw = os.read(process.stdout.fileno(), 65536)
            if not raw:
                break
            buf.extend(raw)
            require(len(buf) < 1000000, 'COMPOSED_FIXTURE_OUTPUT_BOUND')
            while b'\n' in buf:
                line, _, tail = buf.partition(b'\n')
                buf = bytearray(tail)
                message = line.decode('utf-8', errors='replace')
                if message.startswith('FIXTURE_INVENTORY_PARSER_REQUEST='):
                    require(
                        os.environ.get('KAORI_QA_REAL_PUBLIC_PROOFS') == '1'
                        and not parser_completed
                        and not gate_prepared
                        and hosts is not None
                        and isinstance(inventory_ee, str)
                        and re.fullmatch(r'ghcr[.]io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', inventory_ee),
                        'FIXTURE_NATIVE_INVENTORY_PARSER_SCOPE',
                    )
                    raw_doc = message.split('=', 1)[1].encode('ascii')
                    require(0 < len(raw_doc) <= 32768, 'FIXTURE_NATIVE_INVENTORY_PARSER_SIZE')
                    document = json.loads(raw_doc)
                    require(
                        document['schema'] == 'kaori.kubespray.inventory_config.v1'
                        and document['environment'] == 'laboratory'
                        and document['execution_authorized'] is False
                        and len(document['hosts']) == 3
                        and {(h['asset_id'], h['address'], h['role']) for h in document['hosts']}
                        == {(h['asset_id'], h['address'], h['role']) for h in hosts}
                        and all(
                            set(h) == {'asset_id', 'name', 'address', 'ssh_port', 'role'} for h in document['hosts']
                        ),
                        'FIXTURE_NATIVE_INVENTORY_PARSER_DOCUMENT',
                    )
                    parser_code = (
                        'import json,sys;from hashlib import sha256;'
                        'from app.common.credential_version_proof import canonical_statement;'
                        'from app.infrastructure_automation.kubernetes.inventory_parser import verify_ansible_inventory;'
                        'raw=sys.stdin.buffer.read(32769);doc=json.loads(raw);'
                        'assert 0<len(raw)<=32768 and canonical_statement(doc)==raw and doc["execution_authorized"] is False;'
                        'verify_ansible_inventory(doc);print(sha256(raw).hexdigest())'
                    )
                    parsed = subprocess.run(
                        [
                            'docker',
                            'run',
                            '--rm',
                            '--pull',
                            'never',
                            '--network',
                            'none',
                            '--user',
                            '1000:1000',
                            '--read-only',
                            '--tmpfs',
                            '/tmp:rw,nosuid,nodev,size=128m',
                            '--cap-drop',
                            'ALL',
                            '--security-opt',
                            'no-new-privileges:true',
                            '--log-driver',
                            'none',
                            '--mount',
                            f'type=bind,source={checkout}/app,target=/workspace/kaori/app,readonly',
                            '--workdir',
                            '/workspace/kaori',
                            '-e',
                            'HOME=/tmp',
                            '-i',
                            '--entrypoint',
                            'python',
                            inventory_ee,
                            '-B',
                            '-c',
                            parser_code,
                        ],
                        input=raw_doc,
                        capture_output=True,
                        timeout=60,
                    )
                    fingerprint = hashlib.sha256(raw_doc).hexdigest()
                    require(
                        parsed.returncode == 0 and parsed.stdout.strip() == fingerprint.encode('ascii'),
                        'FIXTURE_NATIVE_INVENTORY_PARSER_REFUSED',
                    )
                    parser_completed = True
                    process.stdin.write(fixture_inventory_parser_reply(fingerprint))
                    process.stdin.flush()
                    print('ACTUAL_PINNED_INVENTORY_PARSER=PASS; same disposable canonical document', flush=True)
                elif message.startswith('FIXTURE_SUPERVISOR_PREPARE='):
                    require(supervisor is not None and not gate_prepared, 'COMPOSED_SUPERVISOR_PREPARE_SCOPE')
                    if os.environ.get('KAORI_QA_REAL_PUBLIC_PROOFS') == '1':
                        require(parser_completed, 'FIXTURE_NATIVE_INVENTORY_PARSER_NOT_VERIFIED')
                    request = message.split('=', 1)[1]
                    if os.environ.get('KAORI_QA_FULL_ROLE_TRANSPORT') == '1':
                        config = json.loads(request)
                        require(set(config) == {'appointment', 'owner_public'}, 'FIXTURE_OWNER_PUBLIC_SCOPE')
                        supervisor.prepare(config['appointment'], owner_public=config['owner_public'])
                        ready = {'observed': supervisor.observed, 'launch': supervisor.role_launch}
                    else:
                        supervisor.prepare(request)
                        ready = supervisor.observed
                    process.stdin.write(
                        json.dumps(ready, sort_keys=True, separators=(',', ':')).encode('ascii') + b'\n'
                    )
                    process.stdin.flush()
                elif message.startswith('FIXTURE_SUPERVISOR_MEASURE='):
                    require(supervisor is not None and gate_prepared, 'COMPOSED_SUPERVISOR_MEASUREMENT_SCOPE')
                    supervisor.measure(json.loads(message.split('=', 1)[1]), process)
                elif message.startswith('FIXTURE_SUPERVISOR_DELIVER='):
                    require(supervisor is not None and gate_prepared, 'COMPOSED_SUPERVISOR_DELIVER_SCOPE')
                    print('COMPOSED_SUPERVISOR_DELIVERY_RELAY_ENTER', flush=True)
                    supervisor.deliver(json.loads(message.split('=', 1)[1]), process)
                elif message.startswith('FIXTURE_SUPERVISOR_ROLE_CALL='):
                    require(supervisor is not None and gate_prepared, 'COMPOSED_SUPERVISOR_ROLE_SCOPE')
                    supervisor.role_request(json.loads(message.split('=', 1)[1]), process)
                elif message == 'FIXTURE_SUPERVISOR_GUARD':
                    require(supervisor is not None, 'COMPOSED_SUPERVISOR_GUARD_SCOPE')
                    supervisor.guard()
                    process.stdin.write(b'FIXTURE_SUPERVISOR_CURRENT\n')
                    process.stdin.flush()
                elif message == 'FIXTURE_GATE_PREPARE':
                    require(
                        not gate_prepared and not triggered and prepare_gate is not None, 'COMPOSED_FIXTURE_GATE_REPLAY'
                    )
                    prepare_gate()
                    gate_prepared = True
                    process.stdin.write(b'FIXTURE_GATE_PREPARED\n')
                    process.stdin.flush()
                elif message.startswith('FIXTURE_AUTHORITY_PAIR='):
                    require(gate_prepared and native_roles is not None, 'COMPOSED_NATIVE_UPSTREAM_NOT_PREPARED')
                    native_roles.call_pair(json.loads(message.split('=', 1)[1]), process)
                elif message.startswith('FIXTURE_AUTHORITY_REQUEST='):
                    require(gate_prepared and native_roles is not None, 'COMPOSED_NATIVE_UPSTREAM_NOT_PREPARED')
                    authority_request = json.loads(message.split('=', 1)[1])
                    require(set(authority_request) == {'role', 'request'}, 'COMPOSED_NATIVE_UPSTREAM_PACKET')
                    native_roles.call(
                        authority_request['role'],
                        authority_request['request'],
                        process,
                        guard=supervisor.guard if supervisor is not None else None,
                    )
                elif message.startswith('FIXTURE_FACTS_REQUEST='):
                    require(gate_prepared and not triggered, 'COMPOSED_FIXTURE_REPLAY')
                    triggered = True
                    request = json.loads(message.split('=', 1)[1])
                    require(set(request) == {'deadline', 'hosts'} and request['hosts'] == 3, 'COMPOSED_FACTS_REQUEST')
                    remaining = (datetime.fromisoformat(request['deadline']) - datetime.now(UTC)).total_seconds()
                    require(0 < remaining <= 90, 'COMPOSED_FIXTURE_DEADLINE')
                    print(
                        f'COMPOSED_DB_MATERIAL_COMMITTED; opening fixture gate only now; remaining={remaining:.3f}s',
                        flush=True,
                    )
                    output = run_facts(datetime.fromisoformat(request['deadline']))
                    rows = [
                        line.removeprefix('GATED_NATIVE_FACTS_WIRE=')
                        for line in output.decode('ascii').splitlines()
                        if line.startswith('GATED_NATIVE_FACTS_WIRE=')
                    ]
                    require(len(rows) == 1, 'COMPOSED_FIXTURE_FACTS_RESPONSE')
                    require(
                        datetime.now(UTC) < datetime.fromisoformat(request['deadline']), 'COMPOSED_FIXTURE_LATE_FACTS'
                    )
                    process.stdin.write(rows[0].encode('ascii') + b'\n')
                    process.stdin.flush()
                elif message.startswith('COMPOSED_POSTGRES_PARENT=PASS'):
                    if not real_parent:
                        committed = True
                    print(message, flush=True)
                elif real_parent and message.startswith('REAL_PERSISTED_PARENT_COMMIT=PASS'):
                    committed = True
                    print(message, flush=True)
                elif real_parent and message.startswith(
                    (
                        'RENEWAL_STRESS_HISTORY_PER_HOST',
                        'ACTUAL_FIXTURE_OBSERVED_HEADROOM_STRESS=',
                        'ACTUAL_FIXTURE_TYPED_CREDENTIAL_PROOF=PASS',
                        'ACTUAL_FIXTURE_INVENTORY_RECEIPT=PASS',
                        'REAL_OWNER_STAGE',
                        'FIXTURE_SUPERVISOR_PROFILE=',
                        'PERSISTED_REAL_PROJECTION',
                        'REMOTE_PREFLIGHT_STAGE_TIMING=',
                        'FULL_LOCKED_SCOPE_EVALUATIONS',
                        'PROJECTION_EXACT_CREDENTIAL_PROOF_EVALUATIONS',
                        'FAILED ',
                        'E   AssertionError',
                        'E   ValueError',
                        'E   TypeError',
                        'E   AttributeError',
                        'E   ImportError',
                        'E   NameError',
                        'E   sqlalchemy.',
                        'tests/integrations/',
                    )
                ):
                    print(message[:500], flush=True)
        require(time.monotonic() < expiry or process.poll() is not None, 'COMPOSED_FIXTURE_OUTER_EXPIRED')
        status = process.wait(timeout=5)
        print(f'COMPOSED_FIXTURE_PARENT_EXIT={status}; triggered={triggered}; committed={committed}', flush=True)
        require(status == 0 and triggered and committed, 'COMPOSED_FIXTURE_PARENT_REFUSED')
        print(
            (
                'COMPOSED_NATIVE_FIXTURE=PASS; actual persisted three-host scope and owner + native gated TLS broker/SSH/facts; fixture authority keys and external typed proof remain synthetic'
                if real_parent
                else 'COMPOSED_NATIVE_FIXTURE=PASS; actual disposable PostgreSQL parent + real gated TLS broker and three-host SSH/facts within the same result attempt deadline; synthetic authorization/measurement'
            ),
            flush=True,
        )
    finally:
        supervisor_cleanup_ok = True
        if supervisor is not None:
            try:
                supervisor.close()
            except Exception:
                supervisor_cleanup_ok = False
        if process is not None and process.poll() is None:
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        require(
            d('inspect', '--format', '{{index .Config.Labels "org.kaori.qa.temporary"}}', database) == label,
            'COMPOSED_FIXTURE_DB_SCOPE',
        )
        require(d('rm', '-f', database) == database, 'COMPOSED_FIXTURE_DB_REMOVE')
        require(supervisor_cleanup_ok, 'COMPOSED_SUPERVISOR_CLEANUP')


def gated_broker_fixture(
    *,
    provider,
    network,
    project,
    gate_image,
    ssh_image,
    ee,
    remote_source,
    material_key,
    metadata,
    write_metadata,
    broker_args,
    identity,
    module,
    parent_workspace=None,
    parent_checkout=None,
    native_roles=None,
):
    from dataclasses import dataclass

    from cryptography.hazmat.primitives import serialization

    from scripts.devcontainer.worker_result_identity import prepare_identity_volume, remove_identity_volume
    from scripts.devcontainer.worker_result_network import GateBinding, ResultNetworkGate

    @dataclass(frozen=True)
    class Host:
        address: str
        port: int

    def d(*args):
        return checked(['docker', *args], 'GATED_FIXTURE_DOCKER').decode().strip()

    def inspect(cid):
        return json.loads(d('inspect', cid))[0]

    fixture = []
    prepared_identity = None
    issuer_volume = None
    public = (
        material_key.public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode('ascii')
    )
    start_ssh = """set -eu
# Synthetic VM-like mount record for overlay fixture only; setup statvfs stays real.
rm -f /etc/mtab
printf "/dev/kaori-fixture-root / overlay rw 0 0\\n" > /etc/mtab
mkdir -p /home/fixture/.ssh
printf '%s\n' "$1" > /home/fixture/.ssh/authorized_keys
chown -R fixture:fixture /home/fixture/.ssh
chmod 700 /home/fixture/.ssh
chmod 600 /home/fixture/.ssh/authorized_keys
ssh-keygen -q -t ed25519 -N '' -f /tmp/host-ed25519
exec /usr/sbin/sshd -D -e -p 2222 -h /tmp/host-ed25519 -o UsePAM=no -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o PermitRootLogin=no -o AllowUsers=fixture -o AllowTcpForwarding=no -o X11Forwarding=no
"""
    try:
        from datetime import UTC, datetime, timedelta

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        # Deliberately synthetic issuer enrollment, independently signed by a
        # generated root. Unlike the earlier fixture the production resolver
        # must read/verify the actual root-owned read-only files on every read.
        def encode(value):
            return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')

        endpoint = 'https://secret-store:8200'
        scope = {'instance_id': 1, 'provider_key': 'openbao', 'provider_namespace': '', 'mount': 'kaori-automation'}
        deployment_ref = hashlib.sha256(
            encode(
                {
                    'schema': 'kaori.secrets.deployment_identity.v1',
                    **scope,
                    'endpoint': endpoint,
                    'cluster_id': metadata['cluster'],
                }
            )
        ).hexdigest()
        scope['deployment_ref'] = deployment_ref
        now = datetime.now(UTC)
        transit = {
            'provider_key': 'openbao',
            'endpoint': endpoint,
            'cluster_id': metadata['cluster'],
            'namespace': '',
            'transit_mount': 'issuer',
            'key_name': 'fixture',
            'key_version': 1,
            'key_sha256': 'a' * 64,
        }
        payload = {
            'schema': 'kaori.secrets.issuer_deployment.v1',
            'state': 'active',
            'scope': scope,
            'transit': transit,
            'key_sha256': transit['key_sha256'],
            'source_owner_id': 1,
            'checker_id': 2,
            'issued_at': (now - timedelta(minutes=1)).isoformat(),
            'expires_at': (now + timedelta(minutes=5)).isoformat(),
        }
        signer = Ed25519PrivateKey.generate()
        data = {
            'root.pub': signer.public_key().public_bytes_raw().hex().encode().hex(),
            'deployment-' + deployment_ref + '.json': encode(
                {'payload': payload, 'signature': signer.sign(encode(payload)).hex()}
            ).hex(),
        }
        proposed_volume = project + '-gated-fixture-issuer'
        require(
            proposed_volume not in d('volume', 'ls', '--format', '{{.Name}}').splitlines(), 'GATED_ISSUER_VOLUME_EXISTS'
        )
        require(
            d('volume', 'create', '--label', 'kaori.gated-fixture=' + project, proposed_volume) == proposed_volume,
            'GATED_ISSUER_VOLUME_CREATE',
        )
        issuer_volume = proposed_volume
        writer = """import json,os,sys
from pathlib import Path
d=Path('/fixture-authority')
assert not list(d.iterdir())
for name,value in json.loads(sys.stdin.buffer.read()).items():
 path=d/name
 with path.open('xb') as output:output.write(bytes.fromhex(value))
 path.chmod(0o444)
"""
        checked(
            [
                'docker',
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--network',
                'none',
                '--read-only',
                '--cap-drop',
                'ALL',
                '--user',
                '0:0',
                '--mount',
                f'type=volume,source={issuer_volume},target=/fixture-authority,volume-nocopy',
                '--entrypoint',
                'python',
                ee,
                '-B',
                '-c',
                writer,
            ],
            'GATED_ISSUER_PUBLIC_SETUP',
            encode(data),
        )
        hosts = []
        for i in range(1, 4):
            cid = d(
                'run',
                '-d',
                '--pull',
                'never',
                '--network',
                network,
                '--label',
                'kaori.gated-fixture=' + project,
                '--log-driver',
                'none',
                '--entrypoint',
                '/bin/sh',
                ssh_image,
                '-ec',
                start_ssh,
                'fixture',
                public,
            )
            fixture.append(cid)
            deadline = time.monotonic() + 10
            while True:
                result = run(['docker', 'exec', cid, 'cat', '/tmp/host-ed25519.pub'])
                if result.returncode == 0:
                    break
                require(time.monotonic() < deadline, 'GATED_FIXTURE_SSH_START')
                time.sleep(0.2)
            key = ' '.join(result.stdout.decode().split()[:2])
            digest = 'sha256:' + hashlib.sha256(base64.b64decode(key.split()[1])).hexdigest()
            hosts.append(
                {
                    'alias': 'kaori-' + str(i),
                    'asset_id': (f'00000000-0000-4000-8000-{i:012d}' if parent_workspace else str(uuid4())),
                    'role': 'control_plane' if i == 1 else 'worker',
                    'address': inspect(cid)['NetworkSettings']['Networks'][network]['IPAddress'],
                    'host_key': key,
                    'host_key_digest': digest,
                }
            )
        metadata['fixture_hosts'] = hosts
        metadata['parent_bridge'] = parent_workspace is not None
        metadata['broker_callback_latency'] = os.environ.get('KAORI_QA_OBSERVED_HEADROOM_STRESS') == '1'
        write_metadata()
        provider_address = inspect(provider)['NetworkSettings']['Networks'][network]['IPAddress']
        network_id = json.loads(d('network', 'inspect', network))[0]['Id']
        binding = GateBinding(project, network_id, provider, provider_address, gate_image, uuid4().hex * 2)
        from contextlib import ExitStack

        with ExitStack() as resources:
            gate = None
            gate_created = None
            args = None
            process = None
            fixture_worker = project + '-gated-facts-child'

            def prepare_gate():
                nonlocal gate, gate_created, args, process, prepared_identity
                require(gate is None, 'GATED_FIXTURE_PREPARE_REPLAY')
                if native_roles is not None:
                    native_roles.prepare()
                gate = resources.enter_context(ResultNetworkGate(binding))
                gate_created = time.monotonic()
                namespace = gate.closed_namespace()
                # No HTTP or token before kernel admission, and local hostname is pinned.
                code = (
                    "import socket;assert socket.gethostbyname('secret-store')=="
                    + repr(provider_address)
                    + "\ntry:\n socket.create_connection(('secret-store',8200),timeout=.6)\nexcept OSError: print('CLOSED')\nelse: raise AssertionError('gate open')"
                )
                require(
                    d(
                        'run',
                        '--rm',
                        '--pull',
                        'never',
                        '--network',
                        namespace,
                        '--user',
                        '1000:1000',
                        '--cap-drop',
                        'ALL',
                        '--read-only',
                        '--entrypoint',
                        'python',
                        ee,
                        '-B',
                        '-c',
                        code,
                    )
                    == 'CLOSED',
                    'GATED_BROKER_CLOSED',
                )
                args = broker_args.copy()
                args += [
                    '--mount',
                    f'type=volume,source={issuer_volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
                ]
                source = Path(__file__).resolve().parents[2]
                image_id = json.loads(d('image', 'inspect', ee))[0]['Id']
                identity_volume = prepare_identity_volume(project, binding.launch_nonce, image_id, source)
                prepared_identity = binding.launch_nonce
                for name in ('passwd', 'group'):
                    args += [
                        '--mount',
                        f'type=volume,source={identity_volume},target=/etc/{name},volume-subpath={name},volume-nocopy,readonly',
                    ]
                args[args.index('--network') + 1] = namespace
                args += [
                    '--cap-drop',
                    'ALL',
                    '--security-opt',
                    'no-new-privileges:true',
                    '--ipc',
                    'private',
                    '--shm-size',
                    '64m',
                    '--pids-limit',
                    '64',
                    '--mount',
                    f'type=bind,src={remote_source},dst=/fixture-source,readonly',
                    '--mount',
                    f'type=bind,src={identity},dst=/run/kaori/ssh-material-broker/identity.pem,readonly',
                    ee,
                    '-B',
                    '-m',
                    module,
                    'broker-facts',
                ]

                if parent_workspace is not None:
                    import select

                    require(parent_checkout is not None, 'COMPOSED_FIXTURE_CHECKOUT')
                    require(
                        fixture_worker not in d('ps', '-a', '--format', '{{.Names}}').splitlines(),
                        'GATED_CHILD_ALREADY_EXISTS',
                    )
                    child_args = (
                        args[:2] + ['--name', fixture_worker, '--label', 'kaori.gated-fixture=' + project] + args[2:]
                    )
                    process = subprocess.Popen(
                        child_args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
                    )
                    assert process.stdout is not None
                    warm_deadline = time.monotonic() + 30
                    while True:
                        require(time.monotonic() < warm_deadline, 'GATED_PREWARM_TIMEOUT')
                        require(
                            bool(select.select([process.stdout], [], [], max(0, warm_deadline - time.monotonic()))[0]),
                            'GATED_PREWARM_TIMEOUT',
                        )
                        line = process.stdout.readline()
                        require(bool(line), 'GATED_PREWARM_EXIT')
                        sanitized(line)
                        if line.strip() == b'GATED_NATIVE_LOCAL_READY':
                            break
                print('GATED_NATIVE_PREPARED_BEFORE_MEASUREMENT', flush=True)

            def sanitized(output):
                # Only bounded fixture stage markers; never raw facts, token,
                # private key, provider payload or exception stderr.
                for line in (output or b'').decode('ascii', errors='replace').splitlines():
                    if line.startswith(
                        ('GATED_NATIVE_', 'GATED_RUNNER_', 'GATED_SSH_REFUSED=')
                    ) and not line.startswith('GATED_NATIVE_FACTS_WIRE='):
                        print(line[:240], flush=True)

            def run_facts(deadline):
                require(
                    gate is not None and gate_created is not None and args is not None, 'GATED_FIXTURE_NOT_PREPARED'
                )
                endpoints = tuple(Host(row['address'], 2222) for row in hosts)
                remaining = (deadline - datetime.now(UTC)).total_seconds()
                print(
                    f'GATED_NATIVE_GATE_AGE={time.monotonic() - gate_created:.3f}s; attempt_remaining={remaining:.3f}s',
                    flush=True,
                )
                try:
                    gate.activate(endpoints, deadline=deadline)
                    require(gate.verify_active(endpoints), 'GATED_BROKER_OPEN')
                except Exception:
                    if gate.identifier is not None:
                        gate_state = inspect(gate.identifier)['State']
                        print(
                            f'GATED_NATIVE_GATE_REFUSED; running={gate_state["Running"]}; exit={gate_state["ExitCode"]}',
                            flush=True,
                        )
                    raise
                print(f'GATED_NATIVE_FACTS_BUDGET={remaining:.3f}s', flush=True)
                try:
                    if process is None:
                        result = run(args, timeout=min(65, remaining))
                        output, status = result.stdout, result.returncode
                    else:
                        output, _ = process.communicate(
                            (deadline.isoformat() + '\n').encode('ascii'),
                            timeout=max(0.01, (deadline - datetime.now(UTC)).total_seconds()),
                        )
                        status = process.returncode
                except subprocess.TimeoutExpired as exc:
                    sanitized(exc.output)
                    raise ValueError('GATED_FACTS_ATTEMPT_DEADLINE') from None
                sanitized(output)
                print(f'GATED_NATIVE_FACTS_CHILD_EXIT={status}', flush=True)
                require(status == 0 and b'GATED_NATIVE_REMOTE_FACTS=PASS' in output, 'GATED_BROKER_FACTS')
                require(gate.verify_active(endpoints), 'GATED_BROKER_FINAL_READBACK')
                return output

            try:
                if parent_workspace is not None:
                    if os.environ.get('KAORI_QA_REAL_PARENT_PIPE') == '1':
                        drive_parent_postgres_fixture(
                            parent_workspace,
                            parent_checkout,
                            run_facts,
                            hosts=hosts,
                            prepare_gate=prepare_gate,
                            native_roles=native_roles,
                            inventory_ee=ee,
                        )
                    else:
                        prepare_gate()
                        drive_parent_postgres_fixture(parent_workspace, parent_checkout, run_facts, hosts=hosts)
                else:
                    prepare_gate()
                    run_facts(datetime.now(UTC) + timedelta(seconds=65))
            finally:
                if process is not None:
                    # Only our exact disposable worker, never any other named
                    # or live container. On deadline, retire before gate closes.
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)
                    row = run(['docker', 'inspect', '--type', 'container', fixture_worker])
                    if row.returncode == 0:
                        record = json.loads(row.stdout)[0]
                        require(
                            record['Config']['Labels']['kaori.gated-fixture'] == project, 'GATED_CHILD_CLEANUP_SCOPE'
                        )
                        require(d('rm', '-f', record['Id']) == record['Id'], 'GATED_CHILD_CLEANUP')

        print(
            'GATED_BROKER_FIXTURE=PASS; exact TLS provider and three SSH endpoints; synthetic root representation; no deployment admission',
            flush=True,
        )
    finally:
        if prepared_identity is not None:
            remove_identity_volume(project, prepared_identity)
        if issuer_volume is not None:
            require(
                d('volume', 'inspect', '--format', '{{index .Labels "kaori.gated-fixture"}}', issuer_volume) == project,
                'GATED_ISSUER_VOLUME_SCOPE',
            )
            require(d('volume', 'rm', issuer_volume) == issuer_volume, 'GATED_ISSUER_VOLUME_REMOVE')
        for cid in fixture:
            require(inspect(cid)['Config']['Labels']['kaori.gated-fixture'] == project, 'GATED_FIXTURE_CLEANUP_SCOPE')
            require(d('rm', '-f', cid) == cid, 'GATED_FIXTURE_CLEANUP')


def host(tool_image, worker_ref=None, config=None, revision=None, *, runtime=False, gated=None, technical=False):
    require(not technical or (not runtime and not gated and worker_ref is None), 'TECHNICAL_FIXTURE_SCOPE')
    checked(['docker', 'image', 'inspect', IMAGE], 'PINNED_PROVIDER')
    checked(['docker', 'image', 'inspect', tool_image], 'FIXTURE_TOOL_IMAGE')
    tag = uuid4().hex[:16]
    if os.environ.get('KAORI_QA_NATIVE_UPSTREAM') == '1':
        proposed = os.environ['KAORI_QA_NATIVE_PROJECT']
        require(
            gated is not None
            and runtime
            and re.fullmatch(r'kaori-dev-fresh-vscode-[0-9a-f]{16}', proposed) is not None,
            'NATIVE_UPSTREAM_FIXTURE_SCOPE',
        )
        tag = proposed.removeprefix('kaori-dev-fresh-vscode-')
    project = 'kaori-dev-fresh-vscode-' + tag
    network = project + '_default' if gated else 'kaori-worker-custody-fixture-' + tag
    provider = None
    source = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix='kaori-worker-native-custody.') as directory:
        root = Path(directory)
        tls = root / 'tls'
        tls.mkdir(mode=0o755)
        public = root / 'public'
        public.mkdir(mode=0o755)
        identities = root / 'identities'
        identities.mkdir(mode=0o700)
        root.chmod(0o755)
        stage = 'TLS_FIXTURE'
        checked(
            [
                'openssl',
                'req',
                '-x509',
                '-newkey',
                'rsa:2048',
                '-nodes',
                '-keyout',
                str(tls / 'server.key'),
                '-out',
                str(tls / 'server.crt'),
                '-days',
                '1',
                '-subj',
                '/CN=secret-store',
                '-addext',
                'subjectAltName=DNS:secret-store',
                '-addext',
                'basicConstraints=critical,CA:TRUE',
            ],
            stage,
        )
        # Only this ephemeral TLS pair is mounted in the disposable provider.
        (tls / 'server.key').chmod(0o644)
        (tls / 'server.crt').chmod(0o644)
        os.chmod(tls, 0o755)
        checked(
            ['docker', 'network', 'create', '--internal', '--label', 'com.docker.compose.project=' + project, network],
            'CREATE_ISOLATED_NETWORK',
        )
        try:
            stage = 'DISPOSABLE_PROVIDER'
            provider = (
                checked(
                    [
                        'docker',
                        'run',
                        '-d',
                        '--rm',
                        '--pull',
                        'never',
                        '--network',
                        network,
                        '--network-alias',
                        'secret-store',
                        '--label',
                        'com.docker.compose.project=' + project,
                        '--label',
                        'com.docker.compose.service=secret-store',
                        '--read-only',
                        '--tmpfs',
                        '/tmp:rw,noexec,nosuid,nodev,size=32m,mode=1777',
                        '--tmpfs',
                        '/openbao/audit:rw,noexec,nosuid,nodev,size=32m,mode=1777',
                        '--cap-drop',
                        'ALL',
                        '--security-opt',
                        'no-new-privileges:true',
                        '--mount',
                        f'type=bind,src={tls},dst=/fixture-tls,readonly',
                        '--entrypoint',
                        '/bin/sh',
                        IMAGE,
                        '-ec',
                        'umask 077; printf "%s" "$1" > /tmp/native.hcl; exec bao server -config=/tmp/native.hcl',
                        'fixture',
                        CONFIG,
                    ],
                    stage,
                )
                .decode('ascii')
                .strip()
            )
            require(re.fullmatch(r'[a-f0-9]{64}', provider) is not None, stage)

            def bao(args, token='', payload=b''):
                result = run(
                    [
                        'docker',
                        'exec',
                        '-i',
                        provider,
                        '/bin/sh',
                        '-ec',
                        'IFS= read -r BAO_TOKEN; export BAO_TOKEN; export BAO_ADDR=https://secret-store:8200 BAO_CACERT=/fixture-tls/server.crt; unset VAULT_TOKEN VAULT_ADDR BAO_NAMESPACE VAULT_NAMESPACE; exec bao "$@"',
                        'fixture',
                        *args,
                    ],
                    token.encode('ascii') + b'\n' + payload,
                )
                return result

            def command(args, token='', payload=b'', expect_json=False):
                result = bao(args, token, payload)
                require(result.returncode == 0, stage)
                return json.loads(result.stdout) if expect_json else None

            def write(path, data, token='', expect_json=False):
                return command(
                    ['write', '-format=json', path, '-'], token, json.dumps(data).encode('ascii'), expect_json
                )

            stage = 'SYNTHETIC_INIT'
            deadline = time.monotonic() + 30
            while True:
                status = bao(['status', '-format=json'])
                if status.returncode in (0, 2) and status.stdout:
                    state = json.loads(status.stdout)
                    if state.get('initialized') is False and state.get('sealed') is True:
                        break
                require(time.monotonic() < deadline, stage)
                time.sleep(1)
            require(state.get('version') == '2.7.3', stage)
            init = command(['operator', 'init', '-key-shares=1', '-key-threshold=1', '-format=json'], expect_json=True)
            root_token = init['root_token']
            write('sys/unseal', {'key': init['unseal_keys_b64'][0]})
            health = command(['status', '-format=json'], expect_json=True)
            cluster = health['cluster_id']
            require(health['sealed'] is False, stage)
            stage = 'EXACT_KV_VERSION_ACL'
            write('sys/mounts/kaori-automation', {'type': 'kv', 'options': {'version': '2'}}, root_token)
            path = 'kaori-automation/data/ssh-enrollment/fixture'
            write(path, {'data': {'fixture': 'v1'}}, root_token)
            write(path, {'data': {'fixture': 'v2'}}, root_token)
            acl = (
                'path "'
                + path
                + '" { capabilities = ["read"] required_parameters = ["version"] allowed_parameters = {"version" = ["1"]} }'
            )
            write('sys/policies/acl/qa-exact-version', {'policy': acl}, root_token)
            t = write(
                'auth/token/create',
                {'policies': ['qa-exact-version'], 'no_default_policy': True, 'renewable': False, 'ttl': '30s'},
                root_token,
                True,
            )['auth']['client_token']
            # Deliberately test provider enforcement independently of client.
            a = bao(['read', '-format=json', path, 'version=1'], t)
            b = bao(['read', '-format=json', path, 'version=2'], t)
            c = bao(['read', '-format=json', path], t)
            print('NATIVE_EXACT_VERSION_ACL=PASS; wrong and omitted versions denied', flush=True)
            require(a.returncode == 0 and b.returncode != 0 and c.returncode != 0, stage)
            metadata = {'project': 'kaori-dev-fresh-vscode-' + tag, 'cluster': cluster, 'pins': {}, 'workload_pins': {}}
            for purpose in (
                TECHNICAL_PURPOSES if technical else (*PURPOSES, 'admission', 'transition') if runtime else PURPOSES
            ):
                private = identities / (purpose + '.pem')
                public_key = public / (purpose + '.pub')
                checked(
                    [
                        'openssl',
                        'genpkey',
                        '-algorithm',
                        'RSA',
                        '-pkeyopt',
                        'rsa_keygen_bits:3072',
                        '-out',
                        str(private),
                    ],
                    stage,
                )
                private.chmod(0o600)
                checked(['openssl', 'pkey', '-in', str(private), '-pubout', '-out', str(public_key)], stage)
                public_key.chmod(0o600 if technical else 0o644)
                der = checked(['openssl', 'pkey', '-in', str(private), '-pubout', '-outform', 'DER'], stage)
                metadata['workload_pins'][purpose] = hashlib.sha256(der).hexdigest()

            def write_metadata():
                p = public / 'metadata.json'
                p.write_text(json.dumps(metadata))
                p.chmod(0o644)

            write_metadata()
            common = [
                'docker',
                'run',
                '--rm',
                '--pull',
                'never',
                '--read-only',
                '--user',
                '1000:1000',
                '--tmpfs',
                '/tmp:rw,nosuid,nodev,size=128m',
                '-e',
                'PYTHONDONTWRITEBYTECODE=1',
                '--mount',
                f'type=bind,src={source},dst=/qa,readonly',
                '--mount',
                f'type=bind,src={public},dst=/fixture,readonly',
                '--workdir',
                '/qa',
                '--entrypoint',
                'python',
            ]
            module = 'tests.integrations.worker_authority_custody_native_6460'

            stage = 'NATIVE_CANONICAL_CREATE_ONLY_PROVISION'
            if technical:
                metadata.update(source='a' * 40, image=tool_image)
                write_metadata()
                raw = checked(common + ['--network', 'none', tool_image, '-m', module, 'technical-plan-fixture'], stage)
                path = public / 'intake.json'
                path.write_bytes(raw)
                path.chmod(0o600)
            actual_pins = json.loads(
                checked(
                    common
                    + [
                        '-i',
                        '--network',
                        network,
                        '--mount',
                        f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                        '-e',
                        'APP_ENV=development',
                        '-e',
                        'KAORI_LOCAL_RECOVERY_TARGET=' + metadata['project'],
                        '-e',
                        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                        '-e',
                        'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                        tool_image,
                        '-m',
                        module,
                        'provision-technical-fixture' if technical else 'provision-fixture',
                    ],
                    stage,
                    root_token.encode('ascii') + b'\n',
                )
            )
            if technical:
                metadata['pins'] = actual_pins['pins']
                path = public / 'public-pins.json'
                path.write_text(actual_pins['proof'])
                path.chmod(0o600)
                print(
                    'TECHNICAL_NATIVE_PUBLIC_HANDOFF=PASS; disposable root retired; no real provider observation',
                    flush=True,
                )
                require(
                    set(metadata['pins']) == set(TECHNICAL_PURPOSES) and len(set(metadata['pins'].values())) == 6, stage
                )
                write_metadata()
                print(
                    'TECHNICAL_NATIVE_CREATE_ONLY_PROVISION=PASS; six unique nonexportable purpose keys, unauthorized/repeated create denied',
                    flush=True,
                )
                for purpose in TECHNICAL_PURPOSES:
                    stage = 'TECHNICAL_NATIVE_ROLE_SIGN'
                    role_args = common + [
                        '--network',
                        network,
                        '--mount',
                        f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                        '--mount',
                        f'type=bind,src={identities / (purpose + ".pem")},dst=/run/kaori/worker-authority-custody/{purpose}.pem,readonly',
                        '-e',
                        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                        '-e',
                        'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                        tool_image,
                        '-m',
                        module,
                        'technical-sign',
                        '--technical-purpose',
                        purpose,
                    ]
                    result = checked(role_args, 'TECHNICAL_NATIVE_ROLE_SIGN')
                    print(result.decode('ascii').strip(), flush=True)
                    require(b'TECHNICAL_NATIVE_ROLE=PASS' in result, 'TECHNICAL_NATIVE_ROLE_SIGN')
                print('TECHNICAL_NATIVE_CUSTODY_FIXTURE=PASS; no real provider observation', flush=True)
                return
            metadata['pins'] = actual_pins
            require(metadata['pins']['review'] != metadata['pins']['measurement'], stage)
            write_metadata()
            print('CANONICAL_NATIVE_CUSTODY_PROVISION=PASS; unauthorized and repeated create denied', flush=True)
            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

            stage = 'NATIVE_MATERIAL_BROKER_SYNTHETIC_RECORD'
            material_key = Ed25519PrivateKey.generate()
            metadata['broker_path'] = 'ssh-enrollment/' + str(uuid4())
            record_path = 'kaori-automation/data/' + metadata['broker_path']
            write(
                record_path,
                {
                    'options': {'cas': 0},
                    'data': {
                        'schema': 'kaori.secrets.kv2.ssh_private_key.v1',
                        'username': 'fixture',
                        'private_key': material_key.private_bytes(
                            serialization.Encoding.PEM,
                            serialization.PrivateFormat.OpenSSH,
                            serialization.NoEncryption(),
                        ).decode('ascii'),
                    },
                },
                root_token,
            )
            obs = command(
                ['read', '-format=json', 'kaori-automation/metadata/' + metadata['broker_path']],
                root_token,
                expect_json=True,
            )
            metadata['broker_created'] = obs['data']['versions']['1']['created_time']
            metadata['broker_ssh_public'] = material_key.public_key().public_bytes_raw().hex()
            stage = 'NATIVE_MATERIAL_BROKER_KEY'
            private = identities / 'broker.pem'
            checked(
                ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072', '-out', str(private)],
                stage,
            )
            private.chmod(0o600)
            checked(['openssl', 'pkey', '-in', str(private), '-pubout', '-out', str(public / 'broker.pub')], stage)
            (public / 'broker.pub').chmod(0o644)
            metadata['broker_pin'] = hashlib.sha256(
                checked(['openssl', 'pkey', '-in', str(private), '-pubout', '-outform', 'DER'], stage)
            ).hexdigest()
            write_metadata()
            broker_args = common + [
                '-i',
                '--network',
                network,
                '--mount',
                f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
            ]
            stage = 'NATIVE_MATERIAL_BROKER_INSTALL'
            result = checked(
                broker_args + [tool_image, '-m', module, 'broker-install'], stage, root_token.encode('ascii') + b'\n'
            )
            require(b'NATIVE_MATERIAL_BROKER_INSTALL=PASS' in result, stage)
            print(result.decode('ascii').strip(), flush=True)
            if gated:
                native_roles = None
                if os.environ.get('KAORI_QA_NATIVE_UPSTREAM') == '1':
                    from tests.integrations.native_persisted_authority_host_5562 import NativeFixtureRoles

                    stage = 'NATIVE_UPSTREAM_RUNTIME_PROVISION'
                    new_pins = json.loads(
                        checked(
                            common
                            + [
                                '-i',
                                '--network',
                                network,
                                '--mount',
                                f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                                '-e',
                                'APP_ENV=development',
                                '-e',
                                'KAORI_LOCAL_RECOVERY_TARGET=' + metadata['project'],
                                '-e',
                                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                                '-e',
                                'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                                tool_image,
                                '-m',
                                module,
                                'provision-runtime-fixture',
                            ],
                            stage,
                            root_token.encode('ascii') + b'\n',
                        )
                    )
                    require(
                        set(new_pins) == {'admission', 'transition'}
                        and len(set(metadata['pins'].values()) | set(new_pins.values())) == 4,
                        stage,
                    )
                    metadata['pins'].update(new_pins)
                    write_metadata()
                    native_roles = NativeFixtureRoles(
                        common=common,
                        tool=tool_image,
                        tls=tls,
                        identities=identities,
                        network=network,
                        metadata=metadata,
                        remote_source=gated['remote_source']
                        if os.environ.get('KAORI_QA_RENEWAL_STRESS') == '1'
                        else None,
                    )
                    native_roles.seed_pins()
                stage = 'GATED_NATIVE_BROKER_FACTS'
                try:
                    gated_broker_fixture(
                        provider=provider,
                        network=network,
                        project=project,
                        material_key=material_key,
                        metadata=metadata,
                        write_metadata=write_metadata,
                        broker_args=broker_args,
                        identity=private,
                        module=module,
                        native_roles=native_roles,
                        **gated,
                    )
                finally:
                    if native_roles is not None:
                        native_roles.close()
                return
            stage = 'NATIVE_MATERIAL_BROKER_READ'
            result = checked(
                broker_args
                + [
                    '--mount',
                    f'type=bind,src={private},dst=/run/kaori/ssh-material-broker/identity.pem,readonly',
                    tool_image,
                    '-m',
                    module,
                    'broker-read',
                ],
                stage,
            )
            require(b'NATIVE_MATERIAL_BROKER_READ=PASS' in result, stage)
            print(result.decode('ascii').strip(), flush=True)

            if runtime:
                stage = 'NATIVE_RUNTIME_CREATE_ONLY_PROVISION'
                old_pins = dict(metadata['pins'])
                new_pins = json.loads(
                    checked(
                        common
                        + [
                            '-i',
                            '--network',
                            network,
                            '--mount',
                            f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                            '-e',
                            'APP_ENV=development',
                            '-e',
                            'KAORI_LOCAL_RECOVERY_TARGET=' + metadata['project'],
                            '-e',
                            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                            '-e',
                            'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                            tool_image,
                            '-m',
                            module,
                            'provision-runtime-fixture',
                        ],
                        stage,
                        root_token.encode('ascii') + b'\n',
                    )
                )
                require(
                    set(new_pins) == {'admission', 'transition'}
                    and len(set(old_pins.values()) | set(new_pins.values())) == 4,
                    stage,
                )
                metadata['pins'].update(new_pins)
                write_metadata()
                for purpose in ('admission', 'transition'):
                    private = identities / (purpose + '.pem')
                    result = checked(
                        common
                        + [
                            '--network',
                            network,
                            '--mount',
                            f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                            '--mount',
                            f'type=bind,src={private},dst=/run/kaori/worker-authority-custody/{purpose}.pem,readonly',
                            '-e',
                            'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                            '-e',
                            'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                            tool_image,
                            '-m',
                            module,
                            'metadata-' + purpose,
                        ],
                        stage,
                    )
                    require(('NATIVE_' + purpose.upper() + '_RUNTIME_METADATA=PASS').encode() in result, stage)
                    print(result.decode('ascii').strip(), flush=True)
                # Existing native roots still match: original role tests below
                # use the original signed key pins, and prove actual signatures.
                print('RUNTIME_AUTHORITY_NATIVE_PROVISION=PASS; four distinct roots; cross-purpose denial', flush=True)

            for purpose in PURPOSES:
                stage = 'NATIVE_' + purpose.upper() + '_CONTROLLER_PORT'
                private = identities / (purpose + '.pem')
                result = checked(
                    common
                    + [
                        '--network',
                        network,
                        '--mount',
                        f'type=bind,src={tls / "server.crt"},dst=/fixture-ca.crt,readonly',
                        '--mount',
                        f'type=bind,src={private},dst=/run/kaori/worker-authority-custody/{purpose}.pem,readonly',
                        '-e',
                        'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                        '-e',
                        'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
                        tool_image,
                        '-m',
                        module,
                        purpose,
                    ],
                    stage,
                )
                require(('NATIVE_' + purpose.upper() + '_CUSTODY=PASS').encode() in result, stage)
                print(result.decode('ascii').strip(), flush=True)
            print('DISPOSABLE_NATIVE_CUSTODY=PASS', flush=True)
            if worker_ref is not None:
                stage = 'CONNECTED_NATIVE_CUSTODY_DELIVERY'
                connected_fixture(
                    tool_image, worker_ref, config, revision, source, public, tls, identities, network, metadata
                )
        except Exception:
            print('DISPOSABLE_NATIVE_CUSTODY=FAIL stage=' + stage, flush=True)
            raise ValueError(stage) from None
        finally:
            if provider is not None:
                checked(['docker', 'rm', '-f', provider], 'FIXTURE_PROVIDER_CLEANUP')
            checked(['docker', 'network', 'rm', network], 'FIXTURE_NETWORK_CLEANUP')
            print('FIXTURE_CLEANED', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        'mode',
        choices=(
            'host',
            'enroll',
            'provision-fixture',
            'provision-runtime-fixture',
            'provision-technical-fixture',
            'technical-plan-fixture',
            'technical-sign',
            'metadata-admission',
            'metadata-transition',
            'review',
            'measurement',
            'writer',
            'reader',
            'custodian-review',
            'custodian-measurement',
            'broker-install',
            'broker-read',
            'broker-facts',
        ),
    )
    parser.add_argument('--runtime-authority', action='store_true')
    parser.add_argument('--technical-witness', action='store_true')
    parser.add_argument('--technical-purpose', choices=TECHNICAL_PURPOSES)
    parser.add_argument('--tool-image')
    parser.add_argument('--worker-ref')
    parser.add_argument('--config')
    parser.add_argument('--revision')
    parser.add_argument('--gate-image')
    parser.add_argument('--ssh-image')
    parser.add_argument('--facts-ee')
    parser.add_argument('--remote-source')
    parser.add_argument('--parent-workspace')
    parser.add_argument('--parent-checkout')
    args = parser.parse_args()
    if args.mode == 'host':
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', args.tool_image or ''):
            parser.error('Exact locally cached fixture tool image required.')
        if args.worker_ref is not None and not (
            re.fullmatch(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', args.worker_ref)
            and re.fullmatch(r'sha256:[a-f0-9]{64}', args.config or '')
            and re.fullmatch(r'[a-f0-9]{40}', args.revision or '')
        ):
            parser.error('Connected smoke requires exact verified worker identity.')
        gated = None
        if any((args.gate_image, args.ssh_image, args.facts_ee, args.remote_source)):
            if (
                not all(
                    re.fullmatch(r'sha256:[a-f0-9]{64}', value or '') for value in (args.gate_image, args.ssh_image)
                )
                or not re.fullmatch(r'ghcr\.io/oxy7o/kaori-automation-worker@sha256:[a-f0-9]{64}', args.facts_ee or '')
                or not args.remote_source
            ):
                parser.error('Exact isolated gate/SSH/selected-EE and reviewed source required.')
            gated = dict(
                gate_image=args.gate_image,
                ssh_image=args.ssh_image,
                ee=args.facts_ee,
                remote_source=args.remote_source,
                parent_workspace=args.parent_workspace,
                parent_checkout=args.parent_checkout,
            )
        host(
            args.tool_image,
            args.worker_ref,
            args.config,
            args.revision,
            runtime=args.runtime_authority,
            gated=gated,
            technical=args.technical_witness,
        )
    elif args.mode == 'enroll':
        enroll()
    elif args.mode in ('provision-fixture', 'provision-runtime-fixture', 'provision-technical-fixture'):
        provision_fixture(
            runtime=args.mode == 'provision-runtime-fixture', technical=args.mode == 'provision-technical-fixture'
        )
    elif args.mode == 'technical-plan-fixture':
        from scripts import worker_custody_recovery as recovery

        m = json.loads(Path(MATERIAL + '/metadata.json').read_text())
        recovery.BASE = Path(MATERIAL)
        sys.stdout.buffer.write(
            recovery.render_intake(m['project'], m['cluster'], m['source'], m['image'], technical=True)
        )
    elif args.mode == 'technical-sign':
        technical_sign_fixture(args.technical_purpose)
    elif args.mode.startswith('metadata-'):
        runtime_metadata_fixture(args.mode.removeprefix('metadata-'))
    elif args.mode in ('broker-install', 'broker-read', 'broker-facts'):
        material_broker_fixture(args.mode)
    elif args.mode == 'writer':
        isolated_writer()
    elif args.mode == 'reader':
        isolated_reader()
    elif args.mode.startswith('custodian-'):
        isolated_custodian(args.mode.removeprefix('custodian-'))
    else:
        sign(args.mode)


if __name__ == '__main__':
    main()
