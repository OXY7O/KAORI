"""Narrow real TLS OpenBao DNS-policy signature fixture; no host/worker access.

Source-owner policy, target rows and approval actors are synthetic. The
technical native role, separate readonly workload identity, Transit signer,
custody readbacks, one-shot claim and public completion are actual.
The temporary claim directory is a fixture stand-in for the protected host.
"""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider
from tests.integrations.combined_native_setup_host_mount_fixture_4800 import WORKSPACE, scope
from tests.integrations.combined_prepared_group_native_4800 import LABEL
from tests.integrations.combined_prepared_roles_native_4800 import docker, require

MODULE = 'tests.integrations.native_preinstall_dns_policy_native_fixture_4800'


def role(stock_mode=False):
    from dataclasses import asdict
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256
    from types import SimpleNamespace

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    from app.infrastructure_automation.remote_combined_dns_policy import prepare_combined_dns_policy_review
    from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
    from app.infrastructure_automation.remote_technical_context import (
        TechnicalDnsRequirement,
        TechnicalInventoryMember,
        TechnicalReviewContext,
    )
    from app.infrastructure_automation.source import AutomationPilotDenied
    from scripts.devcontainer import combined_native_installation_package as package
    from scripts.devcontainer import native_preinstall_dns_policy_signer as signer
    from scripts.devcontainer.combined_native_installation_package import NativeProviderSource
    from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope
    from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody

    require(os.geteuid() == 1000)
    packet = json.loads(sys.stdin.readline())
    native_scope = NativeWitnessScope(**packet['scope'])
    raw = packet['custody']
    prior = PriorCustody(tuple(raw['prior_workloads']), tuple(raw['prior_roots']))
    completed = CompletedTechnicalCustody(
        raw['origin'],
        bytes.fromhex(raw['intake']),
        bytes.fromhex(raw['proof']),
        prior,
        tuple(tuple(row) for row in raw['pins']),
    )
    from scripts.devcontainer import combined_native_source_host_signer as catalog
    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer import native_dns_base_context as base_packet
    from scripts.devcontainer import native_dns_policy_input_offer as offer
    from scripts.devcontainer import native_dns_policy_stock_review as stock
    from scripts.devcontainer import native_dns_stock_adoption as adoption
    from scripts.devcontainer import native_dns_stock_approval as bridge
    from scripts.devcontainer import native_dns_stock_journal as stock_journal
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
    from scripts.devcontainer.native_dns_stock_publication import expected_guard

    sources = {
        purpose: NativeProviderSource(
            purpose,
            NativePublicPin(
                Ed25519PrivateKey.generate().public_key().public_bytes_raw(),
                registration.provider_reference(asdict(native_scope), purpose)
                if stock_mode
                else sha256(('fixture-pin:' + purpose).encode()).hexdigest(),
            ),
            sha256(('fixture-source:' + purpose).encode()).hexdigest(),
        )
        for purpose in PURPOSES
    }
    owner_key = Ed25519PrivateKey.generate()
    owner = owner_key.public_key().public_bytes_raw()
    excluded = tuple(sorted(bytes.fromhex(key) for key in prior.roots))

    def native_pin(role_name):
        if role_name.startswith('provider:'):
            return sources[role_name.split(':', 1)[1]].pin
        print(json.dumps({'read_role': role_name}, separators=(',', ':')), flush=True)
        response = json.loads(sys.stdin.readline())
        return NativePublicPin(bytes.fromhex(response['public_key']), response['authority_ref'])

    targets = tuple(
        RemoteFactsTarget(
            f'kaori-{i}', f'00000000-0000-4000-8000-00000000000{i}', 'control_plane' if i == 1 else 'worker'
        )
        for i in (1, 2, 3)
    )
    base = TechnicalReviewContext(
        connection_id=2,
        target_authority_ref='a' * 64,
        host_registry_fingerprint='6' * 64,
        host_access_fingerprint='7' * 64,
        inventory_store_binding='8' * 64,
        members=tuple(
            TechnicalInventoryMember(t.asset_id, t.role, f'172.20.10.{i}', 22) for i, t in enumerate(targets, 1)
        ),
        pod_cidr='10.233.64.0/18',
        service_cidr='10.233.0.0/18',
    )
    requirements = tuple(TechnicalDnsRequirement(t.asset_id, 'fixture.example.invalid', '192.0.2.10') for t in targets)

    def clock():
        return datetime.now(UTC)

    issued = clock()
    expires = issued + timedelta(minutes=15 if stock_mode else 10)
    context = (base, targets, expires)

    if stock_mode:
        # Synthetic independently signed source registration, on the actual
        # retired native technical-custody fixture. No real source authority.
        scope_row = asdict(native_scope)
        identity = native_scope.project[-16:] + '0' * 48
        fixture_home = Path('/tmp')
        signers = fixture_home / '.kaori-deployment-signers'
        signers.mkdir(mode=0o700)
        owner_dir = signers / identity
        owner_dir.mkdir(mode=0o700)
        (owner_dir / 'root.key').write_bytes(owner_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        (owner_dir / 'root.pub').write_text(owner.hex(), encoding='ascii')
        for name in ('root.key', 'root.pub'):
            (owner_dir / name).chmod(0o600)
        catalog._home = lambda: fixture_home
        catalog._portable_identity = lambda: (identity, native_scope.source)
        source_rows = {
            p: dict(
                state='registered',
                public_key=v.pin.public_key.hex(),
                authority_ref=v.pin.authority_ref,
                source_fingerprint=v.source_fingerprint,
            )
            for p, v in sources.items()
        }
        catalog_ports = dict(
            read_scope=lambda: scope_row,
            read_owner_key=lambda: owner,
            read_sources=lambda: source_rows,
            read_active_fingerprint=lambda: None,
            clock=clock,
            issued_at=issued,
            expires_at=expires,
        )
        cat_review = catalog.prepare_initial_source_catalog_review(**catalog_ports)
        cat_wire = catalog.issue_initial_source_catalog(
            cat_review, **catalog_ports, read_approval=lambda: cat_review.fingerprint
        )
        catalog_fp = sha256(cat_wire).hexdigest()
        permit = SimpleNamespace(
            project=native_scope.project,
            source_sha=native_scope.source,
            cluster_id=native_scope.cluster,
            workspace_image=native_scope.image,
            job_image=native_scope.image,
            connection_id=2,
            source_owner_id=17,
            checker_id=18,
            evidence_ref='7' * 64,
            deployment_ref='8' * 64,
            expires_at=expires,
        )
        service = SimpleNamespace(directory=owner_dir, pin=owner, permit=permit, runtime=lambda: 'fixture-scope')
        selection = dict(
            schema=registration.SCHEMA,
            scope=scope_row,
            permit_evidence_ref=permit.evidence_ref,
            catalog_fingerprint=catalog_fp,
            predecessor_fingerprint=None,
            issued_at=issued.isoformat(),
            expires_at=expires.isoformat(),
            readers={
                purpose: dict(
                    state='registered',
                    workload_public_sha256=sha256(('fixture-workload:' + purpose).encode()).hexdigest(),
                )
                for purpose in sources
            },
            policy_generation=None,
            **{k: False for k in registration.FLAGS},
        )
        registration.qualify_readers = lambda *args, **kw: (
            None
        )  # synthetic provider metadata only, real six technical roles below
        selected = registration.install_native_owner_registration(
            service, selection, read_approval=lambda: sha256(canonical(selection)).hexdigest(), clock=clock
        )
        deployment = dict(
            deployment_ref=permit.deployment_ref,
            deployment_evidence_ref='6' * 64,
            source_owner_id=17,
            checker_id=18,
            cluster_id=permit.cluster_id,
            expires_at=expires.isoformat(),
        )
        target_packet = base_packet.build_base_context(
            scope=scope_row, deployment=deployment, context=base, targets=targets, expires_at=expires, now=clock()
        )
        request = stock.prepare_offer_request(
            service, selected, target_packet, issued_at=issued, expires_at=expires, now=clock()
        )
        basis = stock.derive_offer_basis(
            request,
            stock.qualify_selection(request['selection'], scope=scope_row, now=clock()),
            completed,
            dns_metadata=dict(
                public_key=sources['dns_resolution'].pin.public_key.hex(),
                authority_ref=sources['dns_resolution'].pin.authority_ref,
            ),
        )
        input_wire = offer.build_input_offer_from_base_packet(
            basis=basis, packet=target_packet, issued_at=issued, expires_at=expires, now=clock()
        )
        decl = offer.prepare_declaration(
            input_wire,
            provider_policy_reference='explicit fixture source-owner DNS policy',
            rows=[asdict(r) for r in requirements],
            base_context=base,
            targets=targets,
            scope_expires_at=expires,
            now=clock(),
        )
        data = offer.parse_input_offer(input_wire, now=clock())
        decision = dict(
            schema='kaori.automation.native_dns_policy_dual_approval.v1',
            scope=scope_row,
            offer_fingerprint=sha256(input_wire).hexdigest(),
            declaration_fingerprint=decl.fingerprint,
            policy_review_fingerprint=decl.review.fingerprint,
            provider_policy_ref=decl.provider_policy_ref,
            registration_fingerprint=data['registration_fingerprint'],
            catalog_fingerprint=catalog_fp,
            owner_decision='1' * 64,
            checker_decision='2' * 64,
            source_owner_id=17,
            checker_id=18,
            expires_at=data['expires_at'],
            policy_sign_publish_adopt_authorized=True,
            **{k: False for k in offer.FLAGS},
        )
        approved = dict(offer_wire=input_wire.hex(), declaration_wire=decl.wire.hex(), approval=decision)
        policy_ref = decl.provider_policy_ref
        review = decl.review
    else:
        catalog_fp = '9' * 64
        policy_ref = 'b' * 64
        review = prepare_combined_dns_policy_review(
            read_context=lambda: context,
            read_provider_policy=lambda: (policy_ref, requirements),
            issued_at=issued,
            expires_at=expires,
            clock=clock,
        )

    def policy_reader():
        return policy_ref, requirements

    ports = dict(
        read_scope=lambda: native_scope,
        read_custody=lambda: completed,
        qualify_custody_origin=lambda origin, current: origin == current.source,
        read_owner_authorities=lambda: (owner, excluded),
        read_native_pin=native_pin,
        read_provider_source=sources.get,
        read_source_catalog_fingerprint=lambda: catalog_fp,
        read_context=lambda: context,
        read_provider_policy=policy_reader,
        clock=clock,
    )
    intent = signer.prepare_native_preinstall_dns_policy_intent(scope=native_scope, review=review, **ports)
    from scripts.devcontainer import native_preinstall_dns_policy_role_job as role_job

    packet = role_job.build_role_packet(intent, **ports)
    if stock_mode:
        stock_packet = bridge.build_stock_role_packet(
            request,
            approved,
            completed,
            dns_metadata=dict(
                public_key=intent.source_pin.public_key.hex(), authority_ref=intent.source_pin.authority_ref
            ),
            now=clock(),
        )
        require(stock_packet == packet)
        stock_claim = stock_journal.StockDnsSigningJournal(
            owner_dir, request, packet, read_approved=lambda: approved, clock=clock
        )

        def policy_decision():
            return bridge.require_stock_approval(request, approved, packet, now=clock())['policy_approval']

        def signing_decision():
            return bridge.require_stock_approval(request, approved, packet, now=clock())['signing_approval']

        read_claim = stock_claim.read_claim

        def claim_once(fingerprint):
            return stock_claim.claim_once() if fingerprint == intent.fingerprint else None
    else:
        owner_dir = Path('/tmp/dns-policy-owner')
        owner_dir.mkdir(mode=0o700)
        claim = signer.NativeDnsPolicySigningClaim(owner_dir, intent)

        def policy_decision():
            return review.fingerprint

        def signing_decision():
            return intent.fingerprint

        read_claim = claim.read_claim
        claim_once = claim.claim_once
    decisions = dict(read_policy_approval=policy_decision, read_signing_approval=signing_decision, **ports)
    args = dict(intent=intent, claim_once=claim_once, read_claim=read_claim, **decisions)
    guards = dict(read_claim=read_claim, **decisions)
    signer._require_current_intent(intent, claimed=False, **guards)
    claim_once(intent.fingerprint)
    signer._require_current_intent(intent, claimed=True, **guards)
    # Fixture host authority has no private native workload mount. The
    # parent launches the fixed role child and relays only bounded frames.
    print(json.dumps({'signer_packet': packet}, separators=(',', ':')), flush=True)
    currents = 0
    for _ in range(9):
        row = json.loads(sys.stdin.readline())
        if row == {'op': 'current'}:
            currents += 1
            signer._require_current_intent(intent, claimed=True, **guards)
            print(json.dumps({'current': role_job.current_reply(intent)}, separators=(',', ':')), flush=True)
        elif type(row) is dict and set(row) == {'signature'}:
            signature = bytes.fromhex(row['signature'])
            require(currents == 4 and len(signature) == 64)
            wire = signer.canonical(dict(payload=json.loads(review.statement), signature=signature.hex()))
            result = signer._qualify_signed(intent, wire, sha256(wire).hexdigest(), **guards)
            break
        else:
            raise ValueError('Unexpected DNS fixture role frame')
    else:
        raise ValueError('DNS fixture role readback exhausted')
    if stock_mode:
        completion = stock_claim.record_signature(signature)
        require(stock_claim.read_signed() == completion and completion['generation'] == result.generation)
    else:
        claim.record_signed(result, **decisions)
        require(claim.read_signed(**decisions) == result)
    require(
        result.generation == sha256(result.wire).hexdigest()
        and result.policy.context.dns_policy_ref == result.generation
    )
    try:
        if stock_mode:
            stock_claim.claim_once()
        else:
            signer.sign_preinstall_dns_policy(**args)
    except (AutomationPilotDenied, ValueError):
        pass
    else:
        raise ValueError('Disposable native signer unexpectedly replayed')
    package_ports = {
        k: ports[k]
        for k in (
            'read_scope',
            'read_custody',
            'qualify_custody_origin',
            'read_owner_authorities',
            'read_native_pin',
            'read_provider_source',
            'read_source_catalog_fingerprint',
            'clock',
        )
    }
    package_ports.update(read_custody_origin=lambda: completed.origin, read_policy_generation=lambda: result.generation)
    package_intent = package.prepare_installation_intent(
        scope=native_scope,
        issued_at=issued,
        expires_at=expires,
        deployment_root=owner,
        excluded_keys=excluded,
        **package_ports,
    )
    composed = package.compose_installation_package(
        package_intent,
        read_approval=lambda: package_intent.fingerprint,
        sign_installation=owner_key.sign,
        sign_registry=owner_key.sign,
        **package_ports,
    )
    require(
        len(composed.registry.registrations) == 4
        and composed.intent.policy_generation == result.generation
        and dict(composed.installation.pins)['dns-policy'] == intent.pin
        and result.generation in dict(composed.topology.roles)['policy-reader'][0]
        and (stock_claim.read_signed() == completion if stock_mode else claim.read_signed(**decisions) == result)
    )
    print(
        json.dumps(
            {
                'result': 'NATIVE_PREINSTALL_DNS_POLICY_TRANSIT=PASS; separate stock role job, readonly workload, signature, claim, completion and replay refusal',
                'public': {
                    'scope': asdict(intent.scope),
                    'review_statement': review.statement.hex(),
                    'review_fingerprint': review.fingerprint,
                    'pin': {'public_key': intent.pin.public_key.hex(), 'authority_ref': intent.pin.authority_ref},
                    'workload_public_sha256': intent.workload_public_sha256,
                    'custody_fingerprint': intent.custody_fingerprint,
                    'source_fingerprint': intent.source_fingerprint,
                    'catalog_fingerprint': intent.catalog_fingerprint,
                    'intent_fingerprint': intent.fingerprint,
                    'owner_public_key': intent.owner_public_key.hex(),
                    'source_pin': {
                        'public_key': intent.source_pin.public_key.hex(),
                        'authority_ref': intent.source_pin.authority_ref,
                    },
                    'wire': result.wire.hex(),
                    'generation': result.generation,
                    'package_tree_fingerprint': sha256(package.public_package_wire(composed)).hexdigest(),
                    'package_registered_count': len(composed.registry.registrations),
                    **({'stock_packet': packet, 'stock_completion': completion} if stock_mode else {}),
                },
            },
            separators=(',', ':'),
        ),
        flush=True,
    )

    if stock_mode:
        # Parent now runs actual networkless writer / readonly reader with
        # this durable fixture authority still alive. Every public role
        # current RPC independently re-reads exact stock claim/completion.
        guard = expected_guard(packet, completion)

        def read_approved():
            bridge.require_stock_approval(request, approved, packet, now=clock())
            return approved

        def current_guard():
            require(stock_claim.read_signed() == completion and stock_claim.read_claim() == intent.fingerprint)
            read_approved()
            return guard

        while True:
            row = json.loads(sys.stdin.readline())
            if row == {'op': 'current'}:
                print(json.dumps({'current': current_guard()}, separators=(',', ':')), flush=True)
            elif row == {'op': 'adopt'}:
                break
            else:
                raise ValueError('Unexpected stock public role frame')

        def read_published():
            print(json.dumps({'verify_public': completion['generation']}, separators=(',', ':')), flush=True)
            for _ in range(128):
                row = json.loads(sys.stdin.readline())
                if row == {'op': 'current'}:
                    print(json.dumps({'current': current_guard()}, separators=(',', ':')), flush=True)
                elif type(row) is dict and set(row) == {'readback'}:
                    return row['readback']
                else:
                    raise ValueError('Unexpected independent host reader fixture frame')
            raise ValueError('Independent host reader fixture exhausted')

        generation = adoption.install_stock_dns_adoption(
            service,
            selected,
            request,
            packet,
            completion,
            read_approved=read_approved,
            read_signed=stock_claim.read_signed,
            read_published=read_published,
            clock=clock,
        )
        actual = registration.read_registered_native_owner(service, now=clock())
        require(actual == selected and generation == completion['generation'])
        print(json.dumps({'adopted': generation}, separators=(',', ':')), flush=True)


def public_role(mode):
    """Actual named-volume writer/reader; fixture owner/source values are public."""
    from datetime import UTC, datetime
    from hashlib import sha256

    from app.infrastructure_automation.remote_combined_dns_policy import (
        CombinedDnsPolicyReview,
        qualify_combined_dns_policy,
        read_protected_combined_dns_policy,
    )
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
    from app.infrastructure_automation.remote_technical_context import TechnicalInventoryMember, TechnicalReviewContext
    from scripts.devcontainer import combined_native_witness_installer as installer
    from scripts.devcontainer import native_preinstall_dns_policy_signer as signer
    from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope

    packet = json.loads(sys.stdin.readline())
    public, volume = packet['public'], packet['volume']
    require(re.fullmatch(r'kaori-dns-policy-fixture-[a-f0-9]{16}', volume))
    installer.VOLUME = volume
    native_scope = NativeWitnessScope(**public['scope'])
    review = CombinedDnsPolicyReview(bytes.fromhex(public['review_statement']), public['review_fingerprint'])
    pin = NativePublicPin(bytes.fromhex(public['pin']['public_key']), public['pin']['authority_ref'])
    intent = signer.NativePreinstallDnsPolicyIntent(
        native_scope,
        review,
        pin,
        public['workload_public_sha256'],
        public['custody_fingerprint'],
        public['source_fingerprint'],
        public['catalog_fingerprint'],
        public['intent_fingerprint'],
        bytes.fromhex(public['owner_public_key']),
        NativePublicPin(bytes.fromhex(public['source_pin']['public_key']), public['source_pin']['authority_ref']),
    )
    targets = tuple(
        RemoteFactsTarget(
            f'kaori-{i}', f'00000000-0000-4000-8000-00000000000{i}', 'control_plane' if i == 1 else 'worker'
        )
        for i in (1, 2, 3)
    )
    base = TechnicalReviewContext(
        connection_id=2,
        target_authority_ref='a' * 64,
        host_registry_fingerprint='6' * 64,
        host_access_fingerprint='7' * 64,
        inventory_store_binding='8' * 64,
        members=tuple(
            TechnicalInventoryMember(t.asset_id, t.role, f'172.20.10.{i}', 22) for i, t in enumerate(targets, 1)
        ),
        pod_cidr='10.233.64.0/18',
        service_cidr='10.233.0.0/18',
    )
    wire, generation = bytes.fromhex(public['wire']), public['generation']
    expires = datetime.fromisoformat(json.loads(review.statement)['expires_at'])

    def clock():
        return datetime.now(UTC)

    verified = qualify_combined_dns_policy(
        wire,
        root_public_key=pin.public_key,
        expected_fingerprint=generation,
        base_context=base,
        targets=targets,
        scope_expires_at=expires,
        now=clock(),
    )
    require(sha256(wire).hexdigest() == generation and public['package_registered_count'] == 4)
    if mode == 'writer':
        require(os.geteuid() == 0)
        signed = signer.SignedPreinstallDnsPolicy(intent.fingerprint, wire, generation, verified)
        # Native signature and protected role completion are actual; the host
        # approval and public-only owner readback are synthetic fixture ports.
        args = dict(
            intent=intent,
            expected_generation=generation,
            read_current_intent=lambda: intent,
            read_signed=lambda: signed,
            read_context=lambda: (base, targets, expires),
            read_active_generation=lambda: None,
            clock=clock,
        )
        require(installer.publish_preinstall_native_dns_policy(**args) == 'published')
        require(installer.publish_preinstall_native_dns_policy(**args) == 'already-recorded')
        print(
            'NATIVE_PREINSTALL_DNS_POLICY_WRITER=PASS; actual private generation mount, immutable root and wire',
            flush=True,
        )
    else:
        require(os.geteuid() == 1000)
        result = read_protected_combined_dns_policy(
            base_context=base,
            targets=targets,
            scope_expires_at=expires,
            now=clock(),
            expected_root_public_key=pin.public_key,
            expected_policy_fingerprint=generation,
        )
        require(result == verified)
        print(
            'NATIVE_PREINSTALL_DNS_POLICY_READER=PASS; exact read-only generation and real native signature', flush=True
        )


def read_line(proc, timeout=90):
    ready, _, _ = select.select([proc.stdout], [], [], timeout)
    require(bool(ready))
    line = proc.stdout.readline()
    require(0 < len(line) <= 131072)
    return json.loads(line)


def send(proc, packet):
    proc.stdin.write(json.dumps(packet, sort_keys=True, separators=(',', ':')) + '\n')
    proc.stdin.flush()


def remove_exact(name, project, image):
    listed = docker('ps', '-aq', '--no-trunc', '--filter', 'name=^/' + name + '$')
    if not listed:
        return
    require(re.fullmatch(r'[a-f0-9]{64}', listed) is not None)
    row = json.loads(docker('inspect', '--type', 'container', listed))[0]
    require(
        row['Id'] == listed
        and row['Name'] == '/' + name
        and row['Image'] == image
        and row['Config']['Labels'][LABEL] == project
    )
    require(docker('rm', '-f', listed) == listed)


def host(stock_mode=False):
    repo = Path.cwd().resolve()
    image = docker('image', 'inspect', '--format', '{{.Id}}', WORKSPACE)
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None)
    source = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    nonce = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + nonce
    network = project + '_default'
    provider = DisposableNativeProvider(project, network)
    custody_name = 'kaori-dns-custody-fixture-' + nonce
    role_name = 'kaori-dns-policy-fixture-' + nonce
    signer_name = 'kaori-dns-signature-fixture-' + nonce
    volume = 'kaori-dns-policy-fixture-' + nonce
    volume_created = False
    with tempfile.TemporaryDirectory(prefix='kaori-dns-policy-native-fixture-') as tmp:
        key_dir = Path(tmp) / 'key'
        key_dir.mkdir(mode=0o700)
        parent = None
        child = None
        native_child = None
        network_id = None
        try:
            network_id = docker('network', 'create', '--internal', '--label', LABEL + '=' + project, network)
            provider.start()
            native_scope = scope(project, source, image)
            native_scope['cluster'] = provider.cluster
            common = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--label',
                LABEL + '=' + project,
                '--network',
                network,
                '--read-only',
                '--log-driver',
                'none',
                '--cap-drop',
                'ALL',
                '--security-opt',
                'no-new-privileges:true',
                '--mount',
                f'type=bind,source={repo},target=/workspace/kaori,readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/run/kaori/operator-ca.crt,readonly',
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                '--tmpfs',
                '/tmp:rw,nosuid,nodev,size=32m',
                '--workdir',
                '/workspace/kaori',
                '--entrypoint',
                'python',
            ]
            with tempfile.TemporaryFile('w+t') as cust_err, tempfile.TemporaryFile('w+t') as role_err:
                parent = subprocess.Popen(
                    [
                        *common,
                        '--name',
                        custody_name,
                        '--user',
                        '1000:1000',
                        '--mount',
                        f'type=bind,source={key_dir},target=/fixture-dns',
                        image,
                        '-B',
                        '-m',
                        'tests.integrations.combined_native_managed_setup_fixture_4800',
                        'custody-dns-policy-fixture',
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=cust_err,
                    text=True,
                    bufsize=1,
                )
                try:
                    send(parent, dict(scope=native_scope, root=provider.root))
                    custody = read_line(parent, timeout=120)
                    require(set(custody) == {'origin', 'intake', 'proof', 'prior_workloads', 'prior_roots', 'pins'})
                    require(provider.bao(['token', 'lookup-self'], token=provider.root).returncode != 0)
                    provider.root = None
                    key_path = key_dir / 'technical-dns-policy.pem'
                    st = key_path.lstat()
                    require(st.st_uid == 1000 and st.st_mode & 0o777 == 0o600 and st.st_nlink == 1)
                    print(
                        'NATIVE_DNS_POLICY_EXISTING_CUSTODY=PASS; root retired, private workload mounted only in fixture role',
                        flush=True,
                    )
                    child = subprocess.Popen(
                        [
                            *common,
                            '--name',
                            role_name,
                            '--user',
                            '1000:1000',
                            image,
                            '-B',
                            '-m',
                            MODULE,
                            'stock-role' if stock_mode else 'role',
                        ],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=role_err,
                        text=True,
                        bufsize=1,
                    )
                    send(child, dict(scope=native_scope, custody=custody))

                    def proxy_role(row):
                        require(
                            set(row) == {'read_role'}
                            and row['read_role']
                            in {
                                'appointment',
                                'dns-policy',
                                'witness:dns_resolution',
                                'witness:network_path_policy',
                                'witness:privileged_identity',
                                'witness:independent_clock_reference',
                            }
                        )
                        parent.stdin.write(row['read_role'] + '\n')
                        parent.stdin.flush()
                        send(child, read_line(parent))

                    for _ in range(8192):
                        row = read_line(child)
                        if set(row) == {'signer_packet'}:
                            require(native_child is None)
                            native_child = subprocess.Popen(
                                [
                                    *common,
                                    '--name',
                                    signer_name,
                                    '--user',
                                    '1000:1000',
                                    '--mount',
                                    f'type=bind,source={key_path},target=/run/kaori/worker-authority-custody/technical-dns-policy.pem,readonly',
                                    '--mount',
                                    f'type=bind,source={key_dir}/intake.json,target=/run/kaori/technical-witness-input/intake.json,readonly',
                                    '--mount',
                                    f'type=bind,source={key_dir}/public-pins.json,target=/run/kaori/technical-witness-input/public-pins.json,readonly',
                                    image,
                                    '-B',
                                    '-m',
                                    'scripts.devcontainer.native_preinstall_dns_policy_role_job',
                                ],
                                stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=role_err,
                                text=True,
                                bufsize=1,
                            )
                            send(native_child, {'packet': row['signer_packet']})
                            for _n in range(9):
                                frame = read_line(native_child)
                                if frame == {'op': 'current'}:
                                    send(child, frame)
                                    for _r in range(8192):
                                        reply = read_line(child)
                                        if set(reply) == {'current'}:
                                            send(native_child, {'value': reply['current']})
                                            break
                                        proxy_role(reply)
                                    else:
                                        raise ValueError('Fixture host authority readback exhausted')
                                elif set(frame) == {'signature'}:
                                    native_child.stdin.close()
                                    require(native_child.wait(timeout=30) == 0)
                                    send(child, frame)
                                    break
                                else:
                                    raise ValueError('Unexpected native signer fixture frame')
                            else:
                                raise ValueError('Fixture role guard exhausted')
                            continue
                        if set(row) == {'result', 'public'}:
                            require(row['result'].startswith('NATIVE_PREINSTALL_DNS_POLICY_TRANSIT=PASS;'))
                            print(row['result'], flush=True)
                            public = row['public']
                            require(
                                re.fullmatch(r'[a-f0-9]{64}', public['generation'])
                                and public['package_registered_count'] == 4
                            )
                            break
                        proxy_role(row)
                    else:
                        raise ValueError('Disposable role readback exhausted')
                    if not stock_mode:
                        child.stdin.close()
                        require(child.wait(timeout=30) == 0)
                    parent.stdin.write('STOP\n')
                    parent.stdin.flush()
                    parent.stdin.close()
                    require(parent.wait(timeout=30) == 0)
                    require(docker('volume', 'create', '--label', LABEL + '=' + project, volume) == volume)
                    volume_created = True
                    subpath = project + '/combined-independent-witness/policy/' + public['generation']
                    docker(
                        'run',
                        '--rm',
                        '--pull',
                        'never',
                        '--network',
                        'none',
                        '--user',
                        '0:0',
                        '--cap-drop',
                        'ALL',
                        '--security-opt',
                        'no-new-privileges:true',
                        '--mount',
                        f'type=volume,source={volume},target=/fixture,volume-nocopy',
                        '--entrypoint',
                        'sh',
                        image,
                        '-ec',
                        'umask 022; mkdir -p "$1"',
                        'fixture',
                        '/fixture/' + subpath,
                    )
                    if stock_mode:

                        def public_job(mode):
                            uid, path, readonly = (
                                ('0:0', '/run/kaori/combined-provider-dns-policy-writer', '')
                                if mode == 'writer'
                                else ('1000:1000', '/run/kaori/combined-provider-dns-policy', ',readonly')
                            )
                            public_name = 'kaori-dns-public-fixture-' + uuid4().hex[:16]
                            with tempfile.TemporaryFile('w+t') as err:
                                proc = subprocess.Popen(
                                    [
                                        'docker',
                                        'run',
                                        '--rm',
                                        '--name',
                                        public_name,
                                        '--label',
                                        LABEL + '=' + project,
                                        '-i',
                                        '--pull',
                                        'never',
                                        '--network',
                                        'none',
                                        '--user',
                                        uid,
                                        '--cap-drop',
                                        'ALL',
                                        '--security-opt',
                                        'no-new-privileges:true',
                                        '--read-only',
                                        '--mount',
                                        f'type=bind,source={repo},target=/workspace/kaori,readonly',
                                        '--mount',
                                        f'type=volume,source={volume},target={path},volume-subpath={subpath},volume-nocopy{readonly}',
                                        '--workdir',
                                        '/workspace/kaori',
                                        '--entrypoint',
                                        'python',
                                        image,
                                        '-B',
                                        '-m',
                                        MODULE,
                                        'stock-' + mode,
                                    ],
                                    stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,
                                    stderr=err,
                                    text=True,
                                    bufsize=1,
                                )
                                try:
                                    send(
                                        proc,
                                        dict(
                                            packet=public['stock_packet'],
                                            completion=public['stock_completion'],
                                            volume=volume,
                                        ),
                                    )
                                    for _ in range(256):
                                        frame = read_line(proc, timeout=120)
                                        if frame == {'op': 'current'}:
                                            send(child, frame)
                                            reply = read_line(child)
                                            require(set(reply) == {'current'})
                                            send(proc, {'value': reply['current']})
                                        elif set(frame) == {'result'}:
                                            proc.stdin.close()
                                            require(
                                                proc.wait(timeout=30) == 0
                                                and frame['result']['generation'] == public['generation']
                                            )
                                            require(not docker('ps', '-aq', '--filter', 'name=^/' + public_name + '$'))
                                            return frame['result']
                                        else:
                                            raise ValueError('Unexpected stock public fixture reader frame')
                                    raise ValueError('Stock public fixture frames exhausted')
                                finally:
                                    if proc.poll() is None:
                                        proc.terminate()
                                        proc.wait(timeout=20)
                                    remove_exact(public_name, project, image)

                        published = public_job('writer')
                        require(published['state'] == 'published')
                        verified = public_job('reader')
                        require(verified['state'] == 'verified')
                        print(
                            'NATIVE_STOCK_DNS_WRITER_READER=PASS; actual public generation and readonly typed readback',
                            flush=True,
                        )
                        send(child, {'op': 'adopt'})
                        for _ in range(16):
                            frame = read_line(child, timeout=120)
                            if set(frame) == {'verify_public'}:
                                require(frame['verify_public'] == public['generation'])
                                send(child, {'readback': public_job('reader')})
                            elif set(frame) == {'adopted'}:
                                require(frame['adopted'] == public['generation'])
                                break
                            else:
                                raise ValueError('Unexpected stock adoption fixture frame')
                        else:
                            raise ValueError('Stock adoption fixture readback exhausted')
                        child.stdin.close()
                        require(child.wait(timeout=30) == 0)
                        print(
                            'NATIVE_STOCK_DNS_ADOPTION=PASS; real owner signature, independent readonly readback, original registration preserved',
                            flush=True,
                        )
                    else:
                        packet = (
                            json.dumps({'public': public, 'volume': volume}, separators=(',', ':')).encode() + b'\n'
                        )
                        for mode, uid, path, readonly in (
                            ('writer', '0:0', '/run/kaori/combined-provider-dns-policy-writer', ''),
                            ('reader', '1000:1000', '/run/kaori/combined-provider-dns-policy', ',readonly'),
                        ):
                            result = subprocess.run(
                                [
                                    'docker',
                                    'run',
                                    '--rm',
                                    '-i',
                                    '--pull',
                                    'never',
                                    '--network',
                                    'none',
                                    '--user',
                                    uid,
                                    '--cap-drop',
                                    'ALL',
                                    '--security-opt',
                                    'no-new-privileges:true',
                                    '--read-only',
                                    '--mount',
                                    f'type=bind,source={repo},target=/workspace/kaori,readonly',
                                    '--mount',
                                    f'type=volume,source={volume},target={path},volume-subpath={subpath},volume-nocopy{readonly}',
                                    '--workdir',
                                    '/workspace/kaori',
                                    '--entrypoint',
                                    'python',
                                    image,
                                    '-B',
                                    '-m',
                                    MODULE,
                                    mode,
                                ],
                                input=packet,
                                capture_output=True,
                                timeout=90,
                            )
                            require(
                                result.returncode == 0 and result.stdout.startswith(b'NATIVE_PREINSTALL_DNS_POLICY_')
                            )
                            print(result.stdout.decode('ascii').strip(), flush=True)
                    print(
                        'NATIVE_PREINSTALL_DNS_ALL_FOUR_PACKAGE=PASS; synthetic source-owner inputs, real native policy generation and custody',
                        flush=True,
                    )
                    audit = subprocess.run(
                        ['docker', 'exec', provider.cid, 'cat', '/openbao/audit/audit.jsonl'],
                        capture_output=True,
                        timeout=30,
                    )
                    require(audit.returncode == 0)
                    rows = [json.loads(line) for line in audit.stdout.splitlines()]
                    expected = f'kaori-technical-witness-{nonce}/sign/provider-dns-policy'
                    signs = [r for r in rows if '/sign/' in r.get('request', {}).get('path', '')]
                    require(len(signs) == 2 and {r.get('type') for r in signs} == {'request', 'response'})
                    require(all(r['request']['path'] == expected and not r.get('error') for r in signs))
                    print(
                        'NATIVE_DNS_POLICY_EXACT_TRANSIT_AUDIT=PASS; one signature, no other role signature', flush=True
                    )
                except BaseException:
                    # Report only traceback frame locations, never raw native stdout or stderr.
                    for stream in (cust_err, role_err):
                        stream.seek(0)
                        frames = [
                            line.strip() for line in stream.read().splitlines() if line.strip().startswith('File "')
                        ]
                        if frames:
                            print('FIXTURE_REFUSED_AT=' + ';'.join(frames[-5:]), flush=True)
                    raise
                finally:
                    for proc, name in ((native_child, signer_name), (child, role_name), (parent, custody_name)):
                        if proc is not None:
                            if proc.poll() is None:
                                remove_exact(name, project, image)
                                proc.wait(timeout=30)
                            proc.stdout.close()
                            if not proc.stdin.closed:
                                proc.stdin.close()
        finally:
            remove_exact(signer_name, project, image)
            remove_exact(role_name, project, image)
            remove_exact(custody_name, project, image)
            provider.close()
            if network_id:
                row = json.loads(docker('network', 'inspect', network_id))[0]
                require(
                    row['Id'] == network_id
                    and row['Labels'][LABEL] == project
                    and row['Internal']
                    and not row['Containers']
                )
                docker('network', 'rm', network_id)
            if volume_created:
                row = json.loads(docker('volume', 'inspect', volume))[0]
                require(
                    row['Name'] == volume
                    and row['Labels'][LABEL] == project
                    and not docker('ps', '-aq', '--filter', 'volume=' + volume)
                )
                require(docker('volume', 'rm', volume) == volume)
            require(not docker('ps', '-aq', '--filter', 'label=' + LABEL + '=' + project))
            print('NATIVE_DNS_POLICY_FIXTURE_CLEANUP=PASS', flush=True)


def stock_public_role(mode):
    from datetime import UTC, datetime

    from scripts.devcontainer import combined_native_witness_installer as installer
    from scripts.devcontainer.native_dns_stock_public_role import run_public_role

    initial = json.loads(sys.stdin.readline())
    volume = initial['volume']
    require(re.fullmatch(r'kaori-dns-policy-fixture-[a-f0-9]{16}', volume))
    installer.VOLUME = volume

    def current():
        print(json.dumps({'op': 'current'}, separators=(',', ':')), flush=True)
        reply = json.loads(sys.stdin.readline())
        require(set(reply) == {'value'})
        return reply['value']

    result = run_public_role(
        mode, initial['packet'], initial['completion'], read_current=current, clock=lambda: datetime.now(UTC)
    )
    print(json.dumps({'result': result}, separators=(',', ':')), flush=True)


if __name__ == '__main__':
    if sys.argv[1:] in (['role'], ['stock-role']):
        role(stock_mode=sys.argv[1] == 'stock-role')
    elif len(sys.argv) == 2 and sys.argv[1] in ('writer', 'reader'):
        public_role(sys.argv[1])
    elif len(sys.argv) == 2 and sys.argv[1] in ('stock-writer', 'stock-reader'):
        stock_public_role(sys.argv[1].removeprefix('stock-'))
    elif sys.argv[1:] in (['host'], ['stock-host']):
        host(stock_mode=sys.argv[1] == 'stock-host')
    else:
        raise SystemExit(2)
