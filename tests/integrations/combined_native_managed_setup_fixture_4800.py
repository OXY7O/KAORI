"""Disposable managed installation vertical fixture, no X300 credentials or execution.

Real native custody and clock source metadata are queried through distinct
private fixture processes. Canonical host package signatures, per-phase Docker
volume delivery and selector consumption are exercised without starting any
actual provider/worker/controller service. Owner approvals and host custody
supervisor binding are fixture inputs.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from tests.integrations.combined_prepared_roles_native_4800 import require


def custody_service(*, dns_policy_fixture=False):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
        TransitIssuerBinding,
        qualify_transit_public_key,
    )
    from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy
    from app.integrations.secrets_management.secrets_pki.providers.openbao import runtime_workload_identity as identity
    from scripts import worker_custody_recovery as recovery
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer.combined_native_witness_custody import _ROLE_PURPOSES
    from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
    from scripts.devcontainer.provision_native_startup import provision_worker_custody

    packet = json.loads(sys.stdin.readline())
    scope = NativeWitnessScope(**packet['scope'])
    root = packet.pop('root')
    require(scope.project.startswith('kaori-dev-fresh-vscode-') and bool(root))
    transport = KV2HTTPTransport(
        endpoint='https://secret-store:8200',
        policy=KV2TransportPolicy(
            provider_label='OpenBao',
            allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
            ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
        ),
    )
    keys, tokens, pins, prior_workloads, prior_roots = {}, {}, {}, [], []
    now = datetime.now(UTC)
    technical_intake = technical_proof = None
    for runtime, technical in ((False, False), (True, False), (False, True)):
        purposes = recovery.purposes(runtime, technical)
        for purpose in purposes:
            keys[purpose] = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        plan = recovery.exact_plan(
            scope.project, scope.cluster, [keys[p].public_key() for p in purposes], runtime=runtime, technical=technical
        )
        common = dict(
            project=scope.project,
            cluster=scope.cluster,
            source=scope.source,
            image=scope.image,
            plan_fingerprint=plan.fingerprint,
        )
        raw = recovery.canonical(
            dict(
                schema=recovery.schema(runtime, technical),
                **common,
                issued_at=now.isoformat(),
                expires_at=(now + timedelta(minutes=15)).isoformat(),
                **{
                    p + '_public_key': keys[p]
                    .public_key()
                    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
                    .decode('ascii')
                    for p in purposes
                },
            )
        )
        # Disposable owner fixture approves one exact immutable plan.
        public = provision_worker_custody(
            transport=transport,
            root=root,
            plan=plan,
            authority_current=lambda fingerprint: fingerprint == plan.fingerprint,
        )
        pins.update(public)
        if technical:
            technical_intake = raw
            technical_proof = recovery.canonical(
                dict(
                    schema=recovery.readback_schema(technical=True),
                    **common,
                    intake_sha256=sha256(raw).hexdigest(),
                    pins=public,
                )
            )
        else:
            prior_workloads.extend(p.public_sha256 for p in plan.purposes)
            prior_roots.extend(public.values())

    def read_pin(purpose, *, isolation=False):
        authority, policy, mount, name = identity.worker_custody_contract(scope.project, purpose)
        # Refresh the same fixture read-only role before its 300-second lease expires.
        if purpose not in tokens or time.monotonic() - tokens[purpose][1] >= 120:
            tokens[purpose] = (
                identity._runtime_login(
                    transport,
                    cluster_id=scope.cluster,
                    key=keys[purpose],
                    authority=authority,
                    role='custodian',
                    policy=policy,
                ),
                time.monotonic(),
            )
        token = tokens[purpose][0]
        status, body = transport._request(f'/v1/{mount}/keys/{name}', token=token)
        require(status == 200)
        metadata = body['data']
        raw = base64.b64decode(metadata['keys']['1']['public_key'], validate=True)
        binding = TransitIssuerBinding(
            'openbao', 'https://secret-store:8200', scope.cluster, '', mount, name, 1, sha256(raw).hexdigest()
        )
        require(qualify_transit_public_key(metadata, binding) == raw and raw.hex() == pins[purpose])
        if isolation:
            other = next(p for p in keys if p != purpose)
            _, _, other_mount, other_name = identity.worker_custody_contract(scope.project, other)
            denied, _ = transport._request(f'/v1/{other_mount}/keys/{other_name}', token=token)
            require(denied == 403)
        return raw.hex()

    for p in pins:
        require(read_pin(p, isolation=True) == pins[p])
    code, _ = transport._request('/v1/auth/token/revoke-self', method='POST', token=root, payload={})
    require(code == 204)
    code, _ = transport._request('/v1/auth/token/lookup-self', token=root)
    require(code == 403)
    del root
    role_pins = dict(package.custody_pins(scope, technical_intake, technical_proof))
    require(len(role_pins) == 6 and len(prior_roots) == 4)
    public = dict(
        origin=scope.source,
        intake=technical_intake.hex(),
        proof=technical_proof.hex(),
        prior_workloads=prior_workloads,
        prior_roots=prior_roots,
        pins=[[p, role_pins[r].public_key.hex(), role_pins[r].authority_ref] for r, p in _ROLE_PURPOSES.items()],
    )
    if dns_policy_fixture:
        # Test-only workload identity for a separate read-only native role
        # container. OpenBao Transit private material is never exported.
        import stat
        from pathlib import Path

        directory = Path('/fixture-dns')
        require(os.geteuid() == 1000 and directory.resolve(strict=True) == directory)
        info = directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 1000 and stat.S_IMODE(info.st_mode) == 0o700)
        files = {
            'technical-dns-policy.pem': keys['technical-dns-policy'].private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
            'intake.json': technical_intake,
            'public-pins.json': technical_proof,
        }
        for name, value in files.items():
            fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(value)
                stream.flush()
                os.fsync(stream.fileno())
    print(json.dumps(public, separators=(',', ':')), flush=True)
    for line in sys.stdin:
        role = line.strip()
        if role == 'STOP':
            break
        require(role in _ROLE_PURPOSES)
        native = read_pin(_ROLE_PURPOSES[role])
        expected = role_pins[role]
        require(native == expected.public_key.hex())
        print(json.dumps({'public_key': native, 'authority_ref': expected.authority_ref}), flush=True)


def package_phase(mode, packet, scope, metadata, active_fingerprint, expectation):
    """Native package child with actual source metadata and separate custody query pipe."""
    from app.infrastructure_automation.remote_combined_setup_status import parse_setup_status
    from scripts.devcontainer import combined_native_installation_delivery as delivery
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import combined_native_provider_readback as provider_readback
    from scripts.devcontainer import combined_native_setup_status_delivery as status_delivery
    from scripts.devcontainer import combined_native_setup_supervisor as supervisor
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as job
    from scripts.devcontainer import combined_native_witness_installer as topology
    from scripts.devcontainer import combined_native_workspace_attachment as workspace
    from scripts.devcontainer import portable_docker
    from scripts.devcontainer.combined_native_witness_producer import NativePublicPin
    from scripts.devcontainer.portable_technical_witness_install import (
        CompletedTechnicalCustody,
        PriorCustody,
        TechnicalCustodyPreflight,
    )

    volume = packet['volume']
    for module in (delivery, provider_readback, status_delivery, active, identity, job, topology, portable_docker):
        module.VOLUME = volume
    custody = packet['custody']
    prior = PriorCustody(tuple(custody['prior_workloads']), tuple(custody['prior_roots']))
    snapshot = CompletedTechnicalCustody(
        custody['origin'],
        bytes.fromhex(custody['intake']),
        bytes.fromhex(custody['proof']),
        prior,
        tuple(tuple(row) for row in custody['pins']),
    )
    # Fixture scope is real native provider/custody readback, but the host
    # canonical portable installer/checkout receipt is simulated here;
    # package child has no host Docker socket.
    supervisor.read_technical_custody_preflight = lambda *a: TechnicalCustodyPreflight('qualified', prior, snapshot)
    supervisor.recheck_qualified_technical_custody = lambda *a: TechnicalCustodyPreflight('qualified', prior, snapshot)
    owner = bytes.fromhex(packet['owner_pin'])
    excluded = tuple(sorted(bytes.fromhex(row) for row in prior.roots))
    catalog = bytes.fromhex(packet['catalog'])
    digest = packet['catalog_fingerprint']
    issued, expires = (
        datetime.fromisoformat(packet['package_issued']),
        datetime.fromisoformat(packet['package_expires']),
    )

    def read_pin(role):
        if role.startswith('provider:'):
            return metadata(role)
        print('READ_CUSTODY_PIN:' + role, flush=True)
        row = json.loads(sys.stdin.readline())
        return NativePublicPin(bytes.fromhex(row['public_key']), row['authority_ref'])

    def role_mounts():
        print('READ_ROLE_MOUNTS', flush=True)
        row = json.loads(sys.stdin.readline())
        return {role: tuple(mounts) for role, mounts in row.items()}

    ports = supervisor.ProtectedNativeSetupPorts(
        read_scope=lambda: scope,
        read_checkout=lambda: '/home/fixture/KAORI',
        qualify_custody_origin=lambda origin, current: origin == current.source,
        read_owner_authorities=lambda: (owner, excluded),
        read_native_pin=read_pin,
        read_source_expectation=expectation,
        read_policy_generation=lambda: None,
        clock=lambda: datetime.now(UTC),
    )
    ports = supervisor.bind_catalog_native_setup_ports(
        scope=scope,
        ports=ports,
        read_catalog=lambda: catalog,
        read_catalog_fingerprint=lambda: digest,
    )
    review = supervisor.prepare_native_setup_review(scope=scope, issued_at=issued, expires_at=expires, ports=ports)
    intent = review.preparation.intent if review.preparation else None
    require(intent is not None and len(intent.sources) == 1)
    if mode == 'prepare-package':
        print(
            json.dumps(
                dict(
                    intent=package.public_installation_intent_wire(intent).hex(),
                    intent_fingerprint=intent.fingerprint,
                    package_writer=delivery.package_mount(intent, 'writer'),
                    package_reader=delivery.package_mount(intent, 'reader'),
                    status_writer=status_delivery.setup_status_mount(intent, 'writer'),
                    status_reader=status_delivery.setup_status_mount(intent, 'reader'),
                )
            ),
            flush=True,
        )
        return

    require(review.approval_fingerprint == packet['intent_fingerprint'])
    expected = packet['package_fingerprint']
    args = dict(
        review=review, ports=ports, read_approval=lambda: packet['intent_fingerprint'], expected_fingerprint=expected
    )
    if mode == 'publish-package':
        wire = bytes.fromhex(packet['package_wire'])
        require(supervisor.publish_reviewed_native_setup_package(wire, **args) == 'published')
        print('MANAGED_SOURCE_PACKAGE_WRITER=PASS; independently host signed, exact intent, actual mount', flush=True)
        return
    package_ports = supervisor.reviewed_native_setup_package_read_ports(**args)
    installed = delivery.read_public_package(**package_ports)
    if mode == 'read-package':
        print(json.dumps(dict(installed.topology.roles)), flush=True)
        return
    if mode == 'publish-status':
        require(
            status_delivery.install_native_setup_status(package_read_ports=package_ports, read_role_mounts=role_mounts)
            == 'published'
        )
        print('MANAGED_SOURCE_STATUS_WRITER=PASS; package independently read; actual role mount readback', flush=True)
        return

    activation_ports = dict(
        scope=scope,
        read_scope=lambda: scope,
        read_owner_key=lambda: owner,
        read_catalog=lambda: catalog,
        read_expected_fingerprint=lambda: digest,
        read_native_pin=read_pin,
        clock=lambda: datetime.now(UTC),
        excluded_keys=excluded,
        package_read_ports=package_ports,
        read_role_mounts=role_mounts,
        read_enrollment_approval=lambda: digest,
        read_active_catalog_fingerprint=active_fingerprint,
    )
    if mode == 'activate-package':
        marker = job.commit_managed_source_enrollment_activation(**activation_ports)
        require(marker.successor_fingerprint == digest and marker.full_preflight_verified is False)
        print('MANAGED_SOURCE_ACTIVATION_MARKER=PASS; actual receipt/package/status, no execution', flush=True)
    elif mode == 'select-package':
        selected = active.select_managed_source_generation(
            scope=scope,
            read_scope=lambda: scope,
            activation_ports=activation_ports,
            initial=True,
        )
        require(selected.catalog_fingerprint == digest and selected.execution_authorized is False)
        print('MANAGED_SOURCE_ACTIVE_SELECTION=PASS; actual verified marker and CAS', flush=True)
    elif mode == 'read-installed-package':
        require(os.geteuid() == 1000)
        read_current = active.bind_active_source_package_read_ports(package_ports)
        require(delivery.read_public_package(**read_current) == installed)
        raw = status_delivery.read_installed_setup_status(package_read_ports=read_current, read_role_mounts=role_mounts)
        value = parse_setup_status(raw)
        require(value['registered'] == ['independent_clock_reference'] and len(value['unavailable']) == 3)
        attachment = workspace.prepare_native_workspace_attachment(
            expected_deployment=None,
            read_deployment=lambda: None,
            read_target=lambda: None,
            package_read_ports=read_current,
            read_role_mounts=role_mounts,
        )
        require(attachment.mode == 'setup_required' and not attachment.controller_public_mounts)
        require(not value['execution_authorized'] and not value['full_preflight_verified'])
        print(
            'MANAGED_SOURCE_INSTALLED_READBACK=PASS; current clock 1/4; status-only workspace; full preflight held',
            flush=True,
        )
    else:
        raise ValueError('Unknown managed package phase')


def stock_native_fixture(volume):
    # Fixture-only adapter: keep production's fixed canonical volume
    # untouched. The stock command and private protocol are otherwise exact.
    import re

    from scripts.devcontainer import combined_native_installation_delivery as delivery
    from scripts.devcontainer import combined_native_provider_readback as provider_readback
    from scripts.devcontainer import combined_native_setup_job as job
    from scripts.devcontainer import combined_native_setup_status_delivery as status
    from scripts.devcontainer import combined_native_source_active_selection as active
    from scripts.devcontainer import combined_native_source_identity as identity
    from scripts.devcontainer import combined_native_source_owner_job as owner_job
    from scripts.devcontainer import combined_native_witness_installer as topology
    from scripts.devcontainer import portable_docker

    require(re.fullmatch(r'kaori-source-clock-fixture-[a-f0-9]{12}', volume) is not None)
    for module in (delivery, provider_readback, status, active, identity, owner_job, topology, portable_docker):
        module.VOLUME = volume
    from scripts.devcontainer import combined_native_setup_launch as launch

    launch.VOLUME = volume
    job.main()


if __name__ == '__main__':
    if sys.argv[1:] == ['custody']:
        custody_service()
    elif sys.argv[1:] == ['custody-dns-policy-fixture']:
        custody_service(dns_policy_fixture=True)
    elif len(sys.argv) == 3 and sys.argv[1] == 'stock-native':
        stock_native_fixture(sys.argv[2])
    else:
        raise SystemExit(2)
