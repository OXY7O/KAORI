"""Disposable real TLS PostgreSQL owner read, no current request or live material.

The native reviewer signs only an exact synthetic missing-request challenge.
The native owner uses its production protected DB startup envelope, verify-full
TLS, exact accepted readonly Operations source, real security transaction and
audit query. The server records TLS, advisory lock, SELECT and ROLLBACK; no
request, approval, host access, provider read, or write is created.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from tests.integrations.combined_prepared_group_native_4800 import LABEL
from tests.integrations.combined_prepared_roles_native_4800 import (
    checked,
    docker,
    isolated_contract,
    parse_mount,
    require,
)

MODULE = 'tests.integrations.combined_owner_tls_native_4800'
PG = 'sha256:ce81150802644ddfac1db4da9e63be6f2a3818aa6ee98a7a28838aeea65dc37a'
SOURCE = '2acdce2bafd68ea8a63e806fa21909251a412aa8'


def init():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from app.security.runtime_connection_contract import DATABASE_SCHEMA
    from scripts.worker_custody_recovery import canonical

    q = json.load(sys.stdin)
    require(os.geteuid() == 0 and re.fullmatch(r'[a-f0-9]{32}', q['db_password']) is not None)
    b, _, _ = isolated_contract(q, 'owner')
    root = Path('/fixture-state') / b.project
    tls = Path('/fixture-tls')
    require(root.is_dir() and not list(tls.iterdir()))
    start = datetime.now(UTC) - timedelta(minutes=1)
    end = start + timedelta(hours=1)
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Disposable KAORI QA CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'db')]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('db')]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    (tls / 'db.crt').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (tls / 'db.key').write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    (tls / 'pg_hba.conf').write_text('local all postgres trust\nhostssl kaori kaori_runtime 0.0.0.0/0 scram-sha-256\n')
    for f in tls.iterdir():
        os.chown(f, 999, 999)
        f.chmod(0o600 if f.name == 'db.key' else 0o644)
    ca_file = root / 'ca/ca.crt'
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    uri = (
        'postgresql://kaori_runtime:'
        + q['db_password']
        + '@db:5432/kaori?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt'
    )
    (root / 'startup/postgresql-runtime.json').write_bytes(
        canonical({'version': 1, 'material': {'schema': DATABASE_SCHEMA, 'DATABASE_URL': uri}})
    )
    src, dst = Path('/fixture-source'), Path('/fixture-target')
    require(not list(dst.iterdir()))
    shutil.copytree(src, dst, dirs_exist_ok=True)
    for path in (dst, *dst.rglob('*')):
        require(not path.is_symlink())
        os.chown(path, 1000, 1000)
    print('FIXTURE_TLS_SOURCE_SEEDED')


# Explicitly synthetic upstream inventory witness. Actual
# maker/checker roles, request/ACK audit writes, source validation, role proof, DB transaction,
# double projection read and owner consume/re-read are not substituted.
_WITNESS = """
import json
from datetime import datetime
from dataclasses import replace
from app.infrastructure_automation import remote_combined_technical_request as requests
from app.infrastructure_automation import remote_combined_technical_controller as ctl
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot, combined_target_authority_ref
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_technical_context import TechnicalInventoryMember, TechnicalReviewContext
from scripts.devcontainer.worker_authority_observation import selected_ee_release
def install_witness(raw):
    row=json.loads(raw)
    assert set(row) in ({'actor','checker','connection','expires_at'},{'actor','checker','connection','expires_at','material'})
    assert (row['actor'],row['checker'],row['connection'])==(1,2,2)
    until=datetime.fromisoformat(row['expires_at'])
    targets=tuple(RemoteFactsTarget(f'kaori-{i}',f'00000000-0000-4000-8000-00000000000{i}','control_plane' if i==1 else 'worker') for i in (1,2,3))
    members=row.get('material',{}).get('members',[])
    endpoints={m['assignment']:(m['address'],m['port']) for m in members if 'address' in m and 'port' in m}
    assert not endpoints or (set(endpoints)=={1,2,3} and all(port==2222 for _,port in endpoints.values()))
    def target(*,actor_id,connection_id,now,source,dns_policy_ref=None,dns_requirements=()):
        if (actor_id,connection_id)!=(1,2) or now>=until or dns_policy_ref is not None or dns_requirements:
            return None
        ctx=TechnicalReviewContext(connection_id=2,target_authority_ref='a'*64,host_registry_fingerprint='6'*64,
            host_access_fingerprint='7'*64,inventory_store_binding='8'*64,
            members=tuple(TechnicalInventoryMember(t.asset_id,t.role,*endpoints.get(i,(f'172.20.10.{i}',22))) for i,t in enumerate(targets,1)),
            pod_cidr='10.233.64.0/18',service_cidr='10.233.0.0/18')
        ee=selected_ee_release().manifest_digest
        ctx=replace(ctx,target_authority_ref=combined_target_authority_ref(actor_id=1,connection_id=2,
            source_review_fingerprint=source.fingerprint,inventory_source_revision='a'*40,inventory_store_binding=ctx.inventory_store_binding,
            host_registry_fingerprint=ctx.host_registry_fingerprint,access_prerequisite_fingerprint=ctx.host_access_fingerprint,
            targets=targets,execution_environment_digest=ee))
        return CombinedTechnicalContextSnapshot(ctx,targets,ctx.fingerprint(targets),source.revision,'a'*40,ee,until)
    requests.read_combined_technical_context=target
    ctl.read_combined_technical_context=target
    return target
"""


def _install_witness(raw):
    namespace = {}
    exec(_WITNESS, namespace)
    return namespace['install_witness'](raw)


def seed_positive():
    from app.extensions.db import db
    from app.infrastructure_automation import remote_combined_technical_request as requests
    from app.infrastructure_automation.credential_scope_target import CREDENTIAL_USE_PERMISSION
    from app.infrastructure_automation.remote_combined_technical_source import (
        review_combined_technical_source_candidate,
    )
    from app.models.integration import IntegrationInstance
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.user import User
    from scripts.devcontainer.worker_ledger_transport import create_locked_ledger_app

    q = json.load(sys.stdin)
    require(q['positive'] is True and os.geteuid() == 1000)
    fixture_target = _install_witness(q['witness'])
    app = create_locked_ledger_app(1)
    with app.app_context():
        db.create_all()
        session = db.session()
        with session.begin():
            maker_keys = {
                'integrations.manage',
                'inventory.view',
                'jobs.execute',
                'secrets_pki.view',
                CREDENTIAL_USE_PERMISSION,
            }
            checker_keys = {'integrations.manage', 'inventory.view', 'secrets_pki.view', 'roles.manage', 'users.manage'}
            maker = Role(id=1, name='qa-maker-role', display_name='QA Maker')
            checker = Role(id=2, name='qa-checker-role', display_name='QA Checker')
            session.add_all((maker, checker))
            permissions = {
                key: Permission(key=key, module=key.split('.')[0], action=key.split('.')[1])
                for key in sorted(maker_keys | checker_keys)
            }
            session.add_all(permissions.values())
            session.flush()
            session.add_all(RolePermission(role=maker, permission=permissions[key]) for key in maker_keys)
            session.add_all(RolePermission(role=checker, permission=permissions[key]) for key in checker_keys)
            session.add_all(
                (
                    User(id=1, username='qa-maker', email='maker@example.invalid', role_id=maker.id),
                    User(
                        id=2,
                        username='qa-checker',
                        email='checker@example.invalid',
                        role_id=checker.id,
                        is_super_admin=True,
                        auth_source='database',
                    ),
                    IntegrationInstance(
                        id=2,
                        integration_type='configuration_automation',
                        provider_key='ansible',
                        adapter_key='ansible',
                        name='qa-disposable',
                        enabled=False,
                    ),
                )
            )
        witness = json.loads(q['witness'])
        if 'material' in witness:
            from tests.integrations.combined_native_material_fixture_4800 import seed_six_policies

            seed_six_policies(
                witness['material'],
                actor=1,
                checker=2,
                connection=2,
                now=datetime.now(UTC),
                until=datetime.fromisoformat(witness['expires_at']),
            )
        source = review_combined_technical_source_candidate('/run/kaori/remote-combined-technical-source')
        now = datetime.now(UTC)
        with session.begin():
            target = fixture_target(actor_id=1, connection_id=2, now=now, source=source)
            require(target is not None and requests._scope(source, target, actor_id=1)['connection_id'] == 2)
            require(requests._transaction())
            require(requests._eligible_maker(1) and not requests._eligible_maker(2))
            require(requests._eligible_checker(2) and not requests._eligible_checker(1))
            require(requests.stage_combined_request(source=source, actor_id=2, connection_id=2, now=now) is None)
            requested = requests.stage_combined_request(source=source, actor_id=1, connection_id=2, now=now)
            require(requested is not None)
        with session.begin():
            require(
                requests.stage_combined_acknowledgement(
                    source=source,
                    actor_id=1,
                    checker_id=1,
                    connection_id=2,
                    expected_request_fingerprint=requested.request_fingerprint,
                    now=datetime.now(UTC),
                )
                is None
            )
            acknowledged = requests.stage_combined_acknowledgement(
                source=source,
                actor_id=1,
                checker_id=2,
                connection_id=2,
                expected_request_fingerprint=requested.request_fingerprint,
                now=datetime.now(UTC),
            )
            require(acknowledged is not None)
    print(json.dumps({'request_fp': requested.request_fingerprint, 'ack': acknowledged.acknowledgement_fingerprint}))


def positive_owner_group(
    b, reservation, request_fp, witness, label, *, native_readback=False, split_receipt_only=False
):
    from types import MethodType

    from scripts.devcontainer.worker_combined_technical_docker_readback import NativeRoleReadback
    from scripts.devcontainer.worker_combined_technical_prepared_group import PreparedCombinedRoleGroup
    from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role, prepared_role_args

    role = PreparedCombinedRoleGroup(
        b,
        reservation,
        request_fp,
        readback_factory=NativeRoleReadback if native_readback else None,
        split_receipt=split_receipt_only,
        docker=lambda *a: docker(a[0], '--label', label, *a[1:]) if a[0] == 'create' else docker(*a),
    )
    wrapper = (
        _WITNESS
        + '\nimport sys\nfrom scripts.devcontainer.worker_combined_technical_owner_session import main\ninstall_witness(sys.argv.pop())\nmain()\n'
    )

    if 'material' in json.loads(witness):
        import inspect

        from tests.integrations.combined_native_material_fixture_4800 import install_material_witness

        wrapper = (
            _WITNESS
            + '\n'
            + inspect.getsource(install_material_witness)
            + '\nimport sys\nfrom scripts.devcontainer.worker_combined_technical_owner_session import main\nraw=sys.argv.pop()\ntarget=install_witness(raw)\ninstall_material_witness(raw,target)\nmain()\n'
        )

    def role_args(self, name):
        args = prepared_role_args(
            self.bound, self.reservation, self.request_fingerprint, name, split_receipt=self.split_receipt
        )
        if name == 'owner':
            pos = args.index(self.bound.image)
            require(
                args[pos + 1 : pos + 4] == ['-B', '-m', 'scripts.devcontainer.worker_combined_technical_owner_session']
            )
            return [*args[: pos + 2], '-c', wrapper, *args[pos + 4 :], witness]
        return args

    def qualified(self, name, row, phase):
        return _qualify_fixed_role(
            self.bound.image, self._role_args(name), self.ids[name], self.image_env, row, phase=phase
        )

    role._role_args = MethodType(role_args, role)
    role._qualified = MethodType(qualified, role)
    return role


def controller():
    from dataclasses import replace

    from scripts.devcontainer.worker_authority_principals import parse_appointment, verify_role_proof
    from scripts.devcontainer.worker_combined_technical_prepared_group import PreparedCombinedRoleGroup
    from scripts.devcontainer.worker_combined_technical_request_transport import (
        _result,
        read_request_packet,
        request_read_ref,
        request_wire,
    )
    from scripts.devcontainer.worker_ledger_transport import decode_read_proof

    q = json.load(sys.stdin)
    b, reservation, _ = isolated_contract(q, 'owner')
    p = parse_appointment(bytes.fromhex(q['appointment']))
    require(p.project == b.project and p.cluster == b.cluster and p.connection_id == b.connection_id)
    b = replace(b, appointment=bytes.fromhex(q['appointment']))
    delay = q.get('stress_bound_ms', 0)
    checks = 0
    if delay:
        from hashlib import sha256

        require(
            type(delay) is int
            and 0 < delay <= 100
            and (q.get('parent_start') is True or q.get('split_start_only') is True)
        )
        source = Path('/workspace/kaori/.devcontainer/automation-worker-release.json')
        expected = sha256(source.read_bytes()).digest()

        def bound_current():
            nonlocal checks
            checks += 1
            require(sha256(source.read_bytes()).digest() == expected)
            # Model additional uncached deployment-binding latency, not a
            # claim that actual installed workspace/Debug checks are qualified.
            time.sleep(delay / 1000)

        b = replace(b, require_current=bound_current)
    label = LABEL + '=' + b.project
    role = (
        positive_owner_group(
            b,
            reservation,
            q['request_fp'],
            q['witness'],
            label,
            native_readback=q.get('worker_start') is True,
            split_receipt_only=q.get('split_receipt_only') is True or q.get('split_start_only') is True,
        )
        if q.get('positive') is True
        else PreparedCombinedRoleGroup(
            b,
            reservation,
            q['request_fp'],
            docker=lambda *a: docker(a[0], '--label', label, *a[1:]) if a[0] == 'create' else docker(*a),
        )
    )
    publisher = None
    native_decisions = public_release = None
    worker = observer = None
    if q.get('actual_signing') is True:
        from tests.integrations.combined_native_publication_commit_4800 import fixture_native_decisions

        native_decisions, public_release = fixture_native_decisions(b, reservation, q['request_fp'], label)
    if q.get('publication_commit') is True:
        from tests.integrations.combined_native_publication_commit_4800 import fixture_publication_group

        publisher = fixture_publication_group(b, reservation, q['request_fp'], label)
    try:
        deadline = datetime.now(UTC) + timedelta(seconds=90)
        role.create(deadline)
        role.start(deadline)
        if native_decisions is not None:
            native_decisions.create(deadline)
            native_decisions.start(deadline)
            require(native_decisions.binding_current())
        if publisher is not None:
            publisher.create(deadline)
            publisher.start(deadline)
            require(publisher.binding_current())
        if q.get('worker_start') is True:
            from tests.integrations.combined_native_worker_start_4800 import prepare_worker

            worker, observer = prepare_worker(q, b, reservation, role, label)
        scope = {'request_fingerprint': q['request_fp']}
        if q.get('positive') is True:
            start = time.monotonic()
            projection = role.bind_request(scope, datetime.now(UTC) + timedelta(seconds=60))
            require(projection is not None and projection.decision.acknowledgement_fingerprint == q['ack'])
            print('ACTUAL_NATIVE_TLS_POSITIVE_PROJECTION=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)
            if publisher is not None:
                from tests.integrations.combined_native_publication_commit_4800 import publish_from_current_projection

                value = publish_from_current_projection(
                    b,
                    p,
                    reservation,
                    projection,
                    role,
                    publisher,
                    native_decisions=native_decisions,
                    prepare_only=q.get('parent_start') is True,
                )
                if worker is not None:
                    from tests.integrations.combined_native_worker_start_4800 import (
                        open_and_start,
                        open_split_fresh_start,
                        open_split_receipt_only,
                        qualify_parent_start,
                    )

                    if q.get('split_start_only') is True and q.get('parent_start') is not True:
                        open_split_fresh_start(
                            value, worker, observer, role, p, full_collect=q.get('full_collect') is True
                        )
                    elif q.get('split_receipt_only') is True:
                        open_split_receipt_only(value, worker, observer, role, p)
                    elif q.get('parent_start') is True:
                        qualify_parent_start(
                            *value,
                            worker,
                            observer,
                            role,
                            projection,
                            publisher,
                            material_stage=q.get('material_stage') is True,
                            full_collect=q.get('full_collect') is True,
                            stress_bound=bool(delay),
                        )
                    else:
                        open_and_start(value, worker, observer, role, p, projection, publisher)
            return
        nonce = uuid4().hex * 2
        raw = request_wire(scope)
        proof = decode_read_proof(role.exchange('combined-request-prove', raw, 15, nonce), expected_nonce=nonce)
        require(
            proof is not None
            and verify_role_proof(
                p,
                proof.statement,
                proof.signature,
                role='reviewer',
                operation='read-combined-request',
                content_ref=request_read_ref(p, scope),
                nonce=nonce,
                now=datetime.now(UTC),
            )
        )
        start = time.monotonic()
        result = role.exchange('combined-request-read', read_request_packet(raw, proof), 30, nonce)
        require(result == _result(nonce, None))
        print('ACTUAL_NATIVE_TLS_MISSING_REQUEST=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)
    finally:
        worker_clean = True
        if worker is not None:
            from tests.integrations.combined_native_worker_start_4800 import close_worker

            try:
                close_worker(worker, observer)
            except Exception:
                worker_clean = False
        publisher_clean = publisher is None or publisher.close(datetime.now(UTC) + timedelta(seconds=45))
        decision_clean = native_decisions is None or native_decisions.close(datetime.now(UTC) + timedelta(seconds=45))
        release_clean = public_release is None or public_release.close()
        owner_clean = role.close(datetime.now(UTC) + timedelta(seconds=45))
        if delay:
            print(f'ACTUAL_NATIVE_FIXTURE_BOUND_STRESS=delay_ms:{delay}; checks:{checks}', flush=True)
        require(worker_clean and publisher_clean and owner_clean and decision_clean and release_clean)
        print('ACTUAL_NATIVE_TLS_ROLE_CLEANUP=PASS', flush=True)


def host(
    image,
    controller_image,
    source,
    *,
    positive=False,
    publication_commit=False,
    actual_signing=False,
    worker_start=False,
    parent_start=False,
    material_stage=False,
    full_collect=False,
    stress_bound_ms=0,
    split_receipt_only=False,
    split_start_only=False,
):
    require(all(re.fullmatch(r'sha256:[a-f0-9]{64}', x) for x in (image, controller_image)))
    root = Path(__file__).resolve().parents[2]
    source = Path(source).resolve(strict=True)
    require(
        str(root).startswith('/tmp/kaori-combined-app-') and str(source).startswith('/tmp/kaori-combined-accepted-')
    )
    require(subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip() == SOURCE)
    require(not subprocess.check_output(['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=all']))
    key = uuid4().hex[:16]
    project = 'kaori-dev-fresh-vscode-' + key
    volume = 'kaori-qa-prepared-' + key
    tls, data = project + '-qa-db-tls', project + '-qa-db-data'
    oracle = project + '-qa-oracle'
    label = LABEL + '=' + project
    packet = {
        'project': project,
        'volume': volume,
        'image': image,
        'checkout': str(root),
        'cluster': str(uuid4()),
        'task_id': str(uuid4()),
        'nonce': uuid4().hex * 2,
        'request_fp': uuid4().hex * 2,
        'include_decisions': actual_signing,
        'actual_signing': actual_signing,
        'worker_start': worker_start,
        'parent_start': parent_start,
        'material_stage': material_stage,
        'full_collect': full_collect,
        'stress_bound_ms': stress_bound_ms,
        'split_receipt_only': split_receipt_only,
        'split_start_only': split_start_only,
        'include_publication': publication_commit,
        'publication_commit': publication_commit,
        'db_password': uuid4().hex,
        'positive': positive,
    }

    def payload():
        return json.dumps(packet).encode()

    common = [
        'docker',
        'run',
        '--rm',
        '--pull',
        'never',
        '--network',
        'none',
        '--read-only',
        '--log-driver',
        'none',
        '--mount',
        f'type=bind,source={root},target=/workspace/kaori,readonly',
        '--workdir',
        '/workspace/kaori',
        '--entrypoint',
        'python',
        '-i',
    ]
    commands = json.loads(
        checked(
            [*common, image, '-B', '-m', 'tests.integrations.combined_prepared_roles_native_4800', 'derive'],
            data=payload(),
        )
    )
    volumes = {tls, data}
    if publication_commit:
        require(positive)
        volumes.add(oracle)
    for argv in commands.values():
        for i, arg in enumerate(argv):
            if arg == '--mount':
                m = parse_mount(argv[i + 1])
                if m['type'] == 'volume':
                    require(m['source'] == volume or m['source'].startswith(project + '-'))
                    volumes.add(m['source'])
    require(volume in volumes and project + '-remote-combined-technical-source' in volumes)
    if worker_start:
        require(actual_signing and publication_commit and positive)
        volumes.add(project + '-issuer-authority')
    made = []
    network = None
    dbid = None
    native_provider = None
    fixture_hosts = []
    try:
        require(not (volumes & set(docker('volume', 'ls', '--format', '{{.Name}}').splitlines())))
        for name in sorted(volumes):
            labels = ['--label', label]
            if worker_start:
                if name == project + '-remote-combined-technical-source':
                    labels += [
                        '--label',
                        'org.kaori.remote-combined-technical-source.project=' + project,
                        '--label',
                        'org.kaori.remote-combined-technical-source.revision=' + SOURCE,
                    ]
                elif name == project + '-issuer-authority':
                    labels += ['--label', 'org.kaori.issuer-authority.project=' + project]
                elif name == project + '-automation-worker-authority':
                    labels += [
                        '--label',
                        'org.kaori.automation-worker-authority.project=' + project,
                        '--label',
                        'org.kaori.automation-worker-authority.purpose=independent-review',
                    ]
            require(docker('volume', 'create', *labels, name) == name)
            made.append(name)
        if actual_signing:
            from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider

            require(publication_commit and positive)
            network = docker(
                'network',
                'create',
                '--internal',
                '--label',
                label,
                '--label',
                'com.docker.compose.project=' + project,
                project + '_default',
            )
            require(re.fullmatch(r'[a-f0-9]{64}', network) is not None)
            native_provider = DisposableNativeProvider(project, project + '_default')
            native_provider.start()
            packet['cluster'] = native_provider.cluster
            if worker_start:
                row = json.loads(docker('inspect', '--type', 'container', native_provider.cid))[0]
                attached = row['NetworkSettings']['Networks'][project + '_default']
                require(attached['NetworkID'] == network and row['Id'] == native_provider.cid)
                packet.update(
                    network_id=network,
                    provider_id=native_provider.cid,
                    provider_address=attached['IPAddress'],
                    gate_image='sha256:6d05459403a1f1e3c153f2ef42cbc3e0473ebfb4f921f24577d36203d3a14a16',
                )
        if material_stage:
            require((parent_start or split_start_only) and actual_signing and native_provider is not None)
            issuer_seed = [
                *common,
                '--user',
                '0:0',
                '--mount',
                f'type=volume,source={project}-issuer-authority,target=/fixture-issuer,volume-nocopy',
                image,
                '-B',
                '-m',
                'tests.integrations.combined_native_material_fixture_4800',
                'seed',
            ]
            material_witness = json.loads(
                checked(issuer_seed, data=json.dumps({'cluster': packet['cluster']}).encode(), timeout=30)
            )
            require(
                set(material_witness) == {'scope', 'selector', 'path', 'issuer_evidence_ref', 'members'}
                and len(material_witness['members']) == 3
            )
            packet['material_witness'] = material_witness
        seed = [
            *common,
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={project}-automation-worker-authority,target=/fixture-authority,volume-nocopy',
            image,
            '-B',
            '-m',
            'tests.integrations.combined_prepared_group_native_4800',
            'seed',
        ]
        if publication_commit:
            seed[seed.index(image) : seed.index(image)] = [
                '--mount',
                f'type=volume,source={oracle},target=/fixture-oracle,volume-nocopy',
            ]
        if actual_signing:
            # Root token is passed only to the exact isolated enrollment
            # helper, never stored in packet, output, env or argv.
            seed[seed.index('--network') + 1] = project + '_default'
            seed[seed.index(image) : seed.index(image)] = [
                '--mount',
                f'type=bind,source={native_provider.ca},target=/fixture-ca.crt,readonly',
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-ca.crt',
            ]
            if full_collect:
                require(material_stage and (parent_start or split_start_only))
                seed[seed.index(image) : seed.index(image)] = [
                    '--mount',
                    f'type=volume,source={project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
                ]
            seeded = subprocess.run(
                seed,
                input=json.dumps({**packet, 'fixture_bao_root': native_provider.root}).encode(),
                capture_output=True,
                timeout=120,
            )
            if seeded.returncode:
                for line in seeded.stderr.decode().splitlines():
                    if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                        print(line, flush=True)
            require(seeded.returncode == 0)
            generated = json.loads(seeded.stdout)
            print('DISPOSABLE_V4_NATIVE_CUSTODY_PROVISION=PASS; public pins only', flush=True)
        else:
            generated = json.loads(checked(seed, data=payload(), timeout=60))
        require(
            set(generated)
            == ({'appointment', 'broker_pin', 'collection'} if full_collect else {'appointment', 'broker_pin'})
        )
        packet.update(generated)
        if full_collect:
            from tests.integrations.combined_native_ssh_fixture_host_4800 import start_disposable_ssh_hosts

            require(set(generated['collection']) == {'selector', 'ssh_public'})
            packet['material_witness']['selector'] = generated['collection']['selector']
            start_disposable_ssh_hosts(
                project,
                network,
                generated['collection']['ssh_public'],
                packet['material_witness']['members'],
                fixture_hosts,
            )
            print('DISPOSABLE_V4_NATIVE_BROKER_AND_THREE_HOSTS_READY=PASS', flush=True)
        init_args = [
            *common,
            '--user',
            '0:0',
            '--mount',
            f'type=volume,source={volume},target=/fixture-state,volume-nocopy',
            '--mount',
            f'type=volume,source={tls},target=/fixture-tls,volume-nocopy',
            '--mount',
            f'type=bind,source={source},target=/fixture-source,readonly',
            '--mount',
            f'type=volume,source={project}-remote-combined-technical-source,target=/fixture-target,volume-nocopy',
            image,
            '-B',
            '-m',
            MODULE,
            'init',
        ]
        require(checked(init_args, data=payload(), timeout=60).strip() == b'FIXTURE_TLS_SOURCE_SEEDED')
        if network is None:
            network = docker(
                'network',
                'create',
                '--internal',
                '--label',
                label,
                '--label',
                'com.docker.compose.project=' + project,
                project + '_default',
            )
            require(re.fullmatch(r'[a-f0-9]{64}', network) is not None)
        dbid = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--name',
            project + '-qa-db',
            '--label',
            label,
            '--network',
            project + '_default',
            '--network-alias',
            'db',
            '--mount',
            f'type=volume,source={tls},target=/fixture-tls,readonly,volume-nocopy',
            '--mount',
            f'type=volume,source={data},target=/var/lib/postgresql/data,volume-nocopy',
            '-e',
            'POSTGRES_USER=postgres',
            '-e',
            'POSTGRES_PASSWORD=' + uuid4().hex,
            '-e',
            'POSTGRES_DB=kaori',
            PG,
            '-c',
            'ssl=on',
            '-c',
            'ssl_cert_file=/fixture-tls/db.crt',
            '-c',
            'ssl_key_file=/fixture-tls/db.key',
            '-c',
            'hba_file=/fixture-tls/pg_hba.conf',
            '-c',
            'log_connections=on',
            '-c',
            'log_statement=all',
            '-c',
            'log_line_prefix=%p|%u|%d| ',
        )
        require(re.fullmatch(r'[a-f0-9]{64}', dbid) is not None)
        for _ in range(60):
            status = subprocess.run(
                ['docker', 'exec', dbid, 'pg_isready', '-U', 'postgres', '-d', 'kaori'], capture_output=True
            )
            if status.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise ValueError('Disposable database not ready')
        # Wait for real main server ready (the init server may briefly report ready).
        for _ in range(60):
            logs = subprocess.run(['docker', 'logs', dbid], capture_output=True)
            if (
                b'PostgreSQL init process complete' in logs.stdout + logs.stderr
                and subprocess.run(
                    ['docker', 'exec', dbid, 'pg_isready', '-U', 'postgres', '-d', 'kaori'], capture_output=True
                ).returncode
                == 0
            ):
                break
            time.sleep(0.5)
        else:
            raise ValueError('Disposable main database not ready')
        ddl = (
            "CREATE ROLE kaori_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '"
            + packet['db_password']
            + "'; "
            + (
                'GRANT CREATE ON SCHEMA public TO kaori_runtime;'
                if positive
                else (
                    'CREATE TABLE audit_events (id integer PRIMARY KEY,actor_user_id integer,target_type varchar(80) NOT NULL,'
                    'target_id varchar(120),action varchar(120) NOT NULL,summary varchar(255) NOT NULL,metadata_json json,'
                    'ip_address varchar(100),user_agent varchar(255),created_at timestamptz NOT NULL); '
                    'GRANT SELECT ON audit_events TO kaori_runtime;'
                )
            )
        )
        checked(
            ['docker', 'exec', '-i', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-v', 'ON_ERROR_STOP=1'],
            data=ddl.encode(),
        )
        if positive:
            packet['witness'] = json.dumps(
                {
                    'actor': 1,
                    'checker': 2,
                    'connection': 2,
                    'expires_at': (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                    **({'material': packet['material_witness']} if material_stage else {}),
                },
                separators=(',', ':'),
            )
            # Replace the mutually exclusive no-network option; never attach
            # the fixture schema helper to any other network.
            setup_common = common.copy()
            setup_common[setup_common.index('--network') + 1] = project + '_default'
            setup = [
                *setup_common,
                '--user',
                '1000:1000',
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
                '--mount',
                f'type=volume,source={volume},target=/run/kaori/setup-db/postgresql-runtime.json,volume-subpath={project}/startup/postgresql-runtime.json,volume-nocopy,readonly',
                '--mount',
                f'type=volume,source={volume},target=/run/kaori/postgres-ca.crt,volume-subpath={project}/ca/ca.crt,volume-nocopy,readonly',
                '--mount',
                f'type=volume,source={project}-remote-combined-technical-source,target=/run/kaori/remote-combined-technical-source,volume-nocopy,readonly',
                image,
                '-B',
                '-m',
                MODULE,
                'seed-positive',
            ]
            result = subprocess.run(setup, input=payload(), capture_output=True, timeout=90)
            if result.returncode:
                for line in result.stderr.decode().splitlines():
                    if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                        print(line, flush=True)
            require(result.returncode == 0)
            prepared = json.loads(result.stdout)
            require(
                set(prepared) == {'request_fp', 'ack'}
                and all(re.fullmatch(r'[a-f0-9]{64}', x) for x in prepared.values())
            )
            packet.update(prepared)
            checked(
                ['docker', 'exec', '-i', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-v', 'ON_ERROR_STOP=1'],
                data=b'REVOKE CREATE ON SCHEMA public FROM kaori_runtime;',
            )
        # Bound query and write assertions to the native role phase, not fixture seeding.
        before = subprocess.run(['docker', 'logs', dbid], capture_output=True, check=True)
        command = [
            *common,
            '--user',
            '0:0',
            '--mount',
            'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=64m',
            controller_image,
            '-B',
            '-m',
            MODULE,
            'controller',
        ]
        if publication_commit:
            command[command.index(controller_image) : command.index(controller_image)] = [
                '--mount',
                f'type=volume,source={oracle},target=/fixture-oracle,volume-nocopy,readonly',
                '--mount',
                f'type=volume,source={project}-automation-worker-authority,target=/run/kaori/automation-worker-authority,volume-nocopy,readonly',
                '--mount',
                f'type=volume,source={volume},target=/run/kaori/runtime-authority-input/intake.json,volume-subpath={project}/runtime-authority-provision/intake.json,volume-nocopy,readonly',
                '--mount',
                f'type=volume,source={volume},target=/run/kaori/runtime-authority-input/public-pins.json,volume-subpath={project}/runtime-authority-provision/output/public-pins.json,volume-nocopy,readonly',
            ]
        if worker_start:
            command[command.index(controller_image) : command.index(controller_image)] = [
                '--mount',
                f'type=volume,source={volume},target=/run/kaori/combined-broker-public/public.pem,volume-subpath={project}/ssh-material-broker/public.pem,volume-nocopy,readonly',
                '--mount',
                f'type=volume,source={volume},target=/run/kaori/combined-broker-public/public-pin,volume-subpath={project}/ssh-material-broker/public-pin,volume-nocopy,readonly',
            ]
        if material_stage:
            command[command.index(controller_image) : command.index(controller_image)] = [
                '--mount',
                f'type=volume,source={project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            ]
        result = subprocess.run(command, input=payload(), capture_output=True, timeout=260 if worker_start else 180)
        for line in result.stdout.decode().splitlines():
            if (
                re.fullmatch(r'ACTUAL_NATIVE_FIXTURE_BOUND_STRESS=delay_ms:[0-9]+; checks:[0-9]+', line)
                or re.fullmatch(r'ACTUAL_NATIVE_FIXTURE_PARENT_OUTCOME=[a-z_]+; stage=[a-z-]+', line)
                or re.fullmatch(
                    r'ACTUAL_NATIVE_FIXTURE_COLLECTION_TIMING=proofs:[0-9]+; proof_seconds:[0-9.]+; owner_seconds:[0-9.]+; client_seconds:[0-9.]+; activation_seconds:[0-9.]+',
                    line,
                )
                or re.fullmatch(
                    r'ACTUAL_NATIVE_FIXTURE_PARENT_TIMING=[a-z_]+; status=(?:ok|refused|error); seconds=[0-9.]+; remaining=-?[0-9.]+',
                    line,
                )
                or re.fullmatch(r'ACTUAL_NATIVE_FIXTURE_FRESH_OWNER_OUTCOME=[a-z-]+', line)
                or re.fullmatch(r'ACTUAL_NATIVE_FIXTURE_FRESH_FULL_RESULT=PASS; remaining_seconds=-?[0-9.]+', line)
                or re.fullmatch(r'ACTUAL_NATIVE_(?:TLS|FIXTURE)_[A-Z_]+=PASS(?:; seconds=[0-9.]+)?', line)
                or re.fullmatch(
                    r'ACTUAL_NATIVE_FIXTURE_KEY_(?:OFFER_AGE=[0-9.]+|STAGE=[a-z_-]+; status=(?:ok|refused|error); seconds=[0-9.]+; offer_age=[0-9.]+)',
                    line,
                )
            ):
                print(line, flush=True)
        if result.returncode:
            for line in result.stderr.decode().splitlines():
                if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                    print(line, flush=True)
        expected = (
            b'ACTUAL_NATIVE_TLS_POSITIVE_PROJECTION=PASS' if positive else b'ACTUAL_NATIVE_TLS_MISSING_REQUEST=PASS'
        )
        if actual_signing and b'ACTUAL_NATIVE_FIXTURE_PURPOSE_SIGNING=PASS' in result.stdout:
            native_provider.verify_exact_signatures(
                result_key=b'ACTUAL_NATIVE_FIXTURE_RESULT_KEY_CUSTODY=PASS' in result.stdout
            )
        require(result.returncode == 0 and expected in result.stdout)
        if publication_commit:
            require(
                b'ACTUAL_NATIVE_FIXTURE_PARENT_SEQUENCE=PASS' in result.stdout
                if parent_start
                else b'ACTUAL_NATIVE_FIXTURE_PUBLICATION_COMMITTED=PASS' in result.stdout
            )
        raw = subprocess.run(['docker', 'logs', dbid], capture_output=True, check=True)
        log = (raw.stdout[len(before.stdout) :] + raw.stderr[len(before.stderr) :]).decode(errors='replace')
        runtime = '\n'.join(line for line in log.splitlines() if '|kaori_runtime|kaori|' in line)
        require(
            'SSL enabled' in runtime
            and 'SHOW transaction_isolation' in runtime
            and 'pg_advisory_xact_lock' in runtime
            and 'FROM audit_events' in log
            and 'ROLLBACK' in runtime
        )
        if publication_commit:
            # Only one inert job and its one consume audit row; existing
            # request and ACK were seeded before the native phase.
            count = docker(
                'exec', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-Atc', 'SELECT count(*) FROM audit_events'
            )
            if material_stage:
                require(int(count) >= 6)
                if split_start_only:
                    require(
                        docker(
                            'exec',
                            dbid,
                            'psql',
                            '-U',
                            'postgres',
                            '-d',
                            'kaori',
                            '-Atc',
                            "SELECT count(*) FROM audit_events WHERE target_type='automation_combined_fresh_worker_confirmed'",
                        )
                        == '1'
                    )
                for target in (
                    'automation_combined_technical_replacement',
                    'automation_combined_technical_material_use',
                ):
                    require(
                        docker(
                            'exec',
                            dbid,
                            'psql',
                            '-U',
                            'postgres',
                            '-d',
                            'kaori',
                            '-Atc',
                            f"SELECT count(*) FROM audit_events WHERE target_type='{target}'",
                        )
                        == '1'
                    )
                for state in ('revoked', 'active'):
                    require(
                        docker(
                            'exec',
                            dbid,
                            'psql',
                            '-U',
                            'postgres',
                            '-d',
                            'kaori',
                            '-Atc',
                            f"SELECT count(*) FROM access_scope_policy_revisions WHERE revision_number=2 AND lifecycle_status='{state}'",
                        )
                        == '3'
                    )
                print('ACTUAL_NATIVE_TLS_SIX_REVISIONS_AND_MATERIAL_MARKER=PASS', flush=True)
            elif stress_bound_ms and not split_start_only:
                # The write may have committed just before the worker refused
                # its confirmation. Read back durable state independently.
                require(count in ('3', '4'))
                blocked = docker(
                    'exec',
                    dbid,
                    'psql',
                    '-U',
                    'postgres',
                    '-d',
                    'kaori',
                    '-Atc',
                    "SELECT count(*) FROM audit_events WHERE target_type IN ('automation_combined_technical_replacement','automation_combined_technical_material_use')",
                )
                require(blocked == '0')
            elif split_start_only:
                require(count == '5')
                require(
                    docker(
                        'exec',
                        dbid,
                        'psql',
                        '-U',
                        'postgres',
                        '-d',
                        'kaori',
                        '-Atc',
                        "SELECT count(*) FROM audit_events WHERE target_type='automation_combined_fresh_start_reservation'",
                    )
                    == '1'
                )
                require(
                    docker(
                        'exec',
                        dbid,
                        'psql',
                        '-U',
                        'postgres',
                        '-d',
                        'kaori',
                        '-Atc',
                        "SELECT count(*) FROM audit_events WHERE target_type IN ('automation_combined_technical_replacement','automation_combined_technical_material_use')",
                    )
                    == '0'
                )
            else:
                require(count == ('4' if worker_start and not split_receipt_only else '3'))
            jobs = docker(
                'exec',
                dbid,
                'psql',
                '-U',
                'postgres',
                '-d',
                'kaori',
                '-Atc',
                (
                    "SELECT count(*) FROM job_executions WHERE status='partially_succeeded' AND attempt_count=1 AND started_at IS NOT NULL AND completed_at IS NOT NULL"
                    if full_collect
                    else "SELECT count(*) FROM job_executions WHERE status IN ('queued','running') AND completed_at IS NULL AND result_summary_json IS NULL"
                    if stress_bound_ms and not split_start_only
                    else "SELECT count(*) FROM job_executions WHERE status='running' AND attempt_count=1 AND celery_task_id IS NOT NULL AND started_at IS NOT NULL"
                    if worker_start and not split_receipt_only
                    else "SELECT count(*) FROM job_executions WHERE status='queued' AND celery_task_id IS NULL AND started_at IS NULL"
                ),
            )
            require(jobs == '1')
            actual = docker(
                'exec', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-Atc', 'SELECT count(*) FROM job_executions'
            )
            require(actual == '1')
            # Confirm exactly three immutable public files in the isolated
            # attempt directory; actual readonly role verified signatures.
            inspect = checked(
                [
                    *common,
                    '--user',
                    '0:0',
                    '--mount',
                    f'type=volume,source={volume},target=/fixture-state,volume-nocopy,readonly',
                    image,
                    '-B',
                    '-c',
                    "from pathlib import Path;import sys,stat,os; p=Path('/fixture-state')/sys.argv[1]/'worker-combined-technical/attempts'; assert set(x.name for x in p.iterdir())=={sys.argv[2]}; a=p/sys.argv[2]/'authority'; assert set(x.name for x in a.iterdir())=={'authority.json','measurement.json','intent.json'}; assert all(x.stat().st_uid==0 and stat.S_IMODE(x.stat().st_mode)==0o644 and not x.is_symlink() and os.statvfs(x).f_flag & os.ST_RDONLY for x in a.iterdir()); print('EXACT')",
                    project,
                    packet['nonce'],
                ]
            )
            require(inspect.strip() == b'EXACT')
            if worker_start:
                require(b'ACTUAL_NATIVE_FIXTURE_SIGNED_WORKER_REMOVAL=PASS' in result.stdout)
                if split_receipt_only:
                    require(b'ACTUAL_NATIVE_SPLIT_RECEIPT_ONLY=PASS' in result.stdout)
                    print('ACTUAL_NATIVE_TLS_SPLIT_RECEIPT_NO_START_OR_MATERIAL=PASS', flush=True)
                elif stress_bound_ms and not split_start_only:
                    print('ACTUAL_NATIVE_TLS_STRESS_NO_MATERIAL_OR_RESULT=PASS', flush=True)
                else:
                    require(b'ACTUAL_NATIVE_FIXTURE_WORKER_START_READBACK=PASS' in result.stdout)
                if full_collect:
                    summary = json.loads(
                        docker(
                            'exec',
                            dbid,
                            'psql',
                            '-U',
                            'postgres',
                            '-d',
                            'kaori',
                            '-Atc',
                            'SELECT result_summary_json::text FROM job_executions',
                        )
                    )
                    require(
                        summary['observed_hosts'] == 3
                        and all(
                            summary[key] is False
                            for key in (
                                'full_preflight_verified',
                                'execution_authorized',
                                'mutation_authorized',
                                'remote_cessation_verified',
                            )
                        )
                    )
                    native_provider.verify_exact_material_read(packet['material_witness']['path'])
                    print('ACTUAL_NATIVE_TLS_COMBINED_PARTIAL_RESULT_COMMITTED=PASS; hosts=3', flush=True)
                elif split_start_only:
                    print('ACTUAL_NATIVE_TLS_SPLIT_FRESH_START_NO_MATERIAL=PASS', flush=True)
                elif not stress_bound_ms and not split_receipt_only:
                    print('ACTUAL_NATIVE_TLS_SINGLE_STARTED_JOB_NO_MATERIAL=PASS', flush=True)
            else:
                print('ACTUAL_NATIVE_TLS_SINGLE_INERT_JOB_AND_PUBLIC_FILES=PASS', flush=True)
        else:
            require(not re.search(r'statement: (INSERT|UPDATE|DELETE|ALTER|CREATE|DROP|TRUNCATE)\b', runtime, re.I))
            require(
                docker(
                    'exec', dbid, 'psql', '-U', 'postgres', '-d', 'kaori', '-Atc', 'SELECT count(*) FROM audit_events'
                )
                == ('2' if positive else '0')
            )
            print('ACTUAL_NATIVE_TLS_VERIFY_FULL_LOCKED_READ_ROLLBACK=PASS; no mutation', flush=True)
    finally:
        if fixture_hosts:
            from tests.integrations.combined_native_ssh_fixture_host_4800 import cleanup_disposable_ssh_hosts

            cleanup_disposable_ssh_hosts(project, network, fixture_hosts)
        if dbid:
            row = json.loads(docker('inspect', '--type', 'container', dbid))[0]
            require(row['Id'] == dbid and row['Config']['Labels'][LABEL] == project and row['Image'] == PG)
            require(docker('rm', '-f', dbid) == dbid)
        if native_provider is not None:
            native_provider.close()
        require(not docker('ps', '-aq', '--no-trunc', '--filter', 'label=' + label))
        if actual_signing:
            from hashlib import sha256

            nonce = sha256(b'kaori.combined.public-release.v1\0' + packet['nonce'].encode('ascii')).hexdigest()
            require(project + '-result-identity-' + nonce not in docker('volume', 'ls', '-q').splitlines())
        if network:
            row = json.loads(docker('network', 'inspect', network))[0]
            require(row['Id'] == network and row['Labels'][LABEL] == project and not row['Containers'])
            docker('network', 'rm', network)
        for name in reversed(made):
            row = json.loads(docker('volume', 'inspect', name))[0]
            require(row['Labels'][LABEL] == project and not docker('ps', '-aq', '--filter', 'volume=' + name))
            require(docker('volume', 'rm', name) == name)
        print('ACTUAL_NATIVE_TLS_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    try:
        if (
            sys.argv[1]
            in (
                'host',
                'host-positive',
                'host-publication',
                'host-native-signing',
                'host-worker-start',
                'host-split-receipt',
                'host-split-fresh-start',
                'host-split-fresh-start-stress',
                'host-split-fresh-full',
                'host-split-fresh-full-stress',
                'host-split-canonical-full',
                'host-split-canonical-full-stress',
                'host-split-canonical-full-stress-35',
                'host-parent-start',
                'host-parent-material',
                'host-parent-full',
                'host-parent-start-stress',
            )
            and len(sys.argv) == 5
        ):
            host(
                *sys.argv[2:],
                positive=sys.argv[1] != 'host',
                publication_commit=sys.argv[1]
                in (
                    'host-publication',
                    'host-native-signing',
                    'host-worker-start',
                    'host-split-receipt',
                    'host-split-fresh-start',
                    'host-split-fresh-start-stress',
                    'host-split-fresh-full',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                    'host-parent-start',
                    'host-parent-material',
                    'host-parent-full',
                    'host-parent-start-stress',
                ),
                actual_signing=sys.argv[1]
                in (
                    'host-native-signing',
                    'host-worker-start',
                    'host-split-receipt',
                    'host-split-fresh-start',
                    'host-split-fresh-start-stress',
                    'host-split-fresh-full',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                    'host-parent-start',
                    'host-parent-material',
                    'host-parent-full',
                    'host-parent-start-stress',
                ),
                worker_start=sys.argv[1]
                in (
                    'host-worker-start',
                    'host-split-receipt',
                    'host-split-fresh-start',
                    'host-split-fresh-start-stress',
                    'host-split-fresh-full',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                    'host-parent-start',
                    'host-parent-material',
                    'host-parent-full',
                    'host-parent-start-stress',
                ),
                parent_start=sys.argv[1]
                in (
                    'host-parent-start',
                    'host-parent-material',
                    'host-parent-full',
                    'host-parent-start-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                ),
                material_stage=sys.argv[1]
                in (
                    'host-parent-material',
                    'host-parent-full',
                    'host-split-fresh-full',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                ),
                full_collect=sys.argv[1]
                in (
                    'host-parent-full',
                    'host-split-fresh-full',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                ),
                stress_bound_ms=35
                if sys.argv[1] == 'host-split-canonical-full-stress-35'
                else 25
                if sys.argv[1]
                in (
                    'host-parent-start-stress',
                    'host-split-fresh-start-stress',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                )
                else 0,
                split_receipt_only=sys.argv[1] == 'host-split-receipt',
                split_start_only=sys.argv[1]
                in (
                    'host-split-fresh-start',
                    'host-split-fresh-start-stress',
                    'host-split-fresh-full',
                    'host-split-fresh-full-stress',
                    'host-split-canonical-full',
                    'host-split-canonical-full-stress',
                    'host-split-canonical-full-stress-35',
                ),
            )
        elif sys.argv[1] == 'init':
            init()
        elif sys.argv[1] == 'controller':
            controller()
        elif sys.argv[1] == 'seed-positive':
            seed_positive()
        else:
            raise ValueError()
    except Exception as exc:
        import traceback

        print(
            'FIXTURE_REFUSED_AT='
            + ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(exc.__traceback__)),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
