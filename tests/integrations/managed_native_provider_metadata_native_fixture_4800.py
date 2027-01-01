"""Disposable full native metadata preparation -> real native role -> owner registration.

Actual stock operator state/locks, real RSA and Ed25519 host journal, actual
isolated TLS OpenBao with separate role, mounted workload, public cohort job,
and controller registration. The clock reference is observed on the disposable guest; the fixture target
assets and approval actors are not live authority. No target host/worker access
or live controller activation occurs.
"""

from __future__ import annotations

import base64
import json
import os
import re
import runpy
import secrets
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider
from tests.integrations.combined_native_setup_host_mount_fixture_4800 import (
    FILE,
    OPERATOR,
    ROOT,
    WORKSPACE,
    docker,
    need,
    run,
    scope,
)
from tests.integrations.combined_native_source_clock_enrollment_fixture_4800 import ASSETS, actual_binding

LABEL = 'org.kaori.fixture.managed-metadata-registration'


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def source_generation(
    registration,
    transport,
    native_job,
    service,
    registered,
    volume,
    project,
    checkout,
    repo,
    tool,
    operator_image,
    common,
    clock,
    invoke,
    provider,
    transit_mount,
    keys,
    read_binding,
    network_authority,
    custody,
    custody_proc,
):
    """Join the real registered metadata role to the same immutable source generation."""
    request = registered.request
    s = request['scope']
    catalog_ref = request['catalog_fingerprint']
    purpose = 'independent_clock_reference'
    mount_script = """import json,sys
from scripts.devcontainer import combined_native_source_identity as identity, combined_native_source_owner_job as job, combined_native_source_active_selection as active
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
p=json.load(sys.stdin)
volume=p['volume']; assert volume.startswith('kaori-native-mount-fixture-')
identity.VOLUME=job.VOLUME=active.VOLUME=volume
s=NativeWitnessScope(**p['scope']); c=p['catalog_fingerprint']
print(json.dumps(dict(source_writer=identity.source_identity_writer_mount(s,p['purpose'],c),source_readers=identity.source_identity_mounts(s,c),active_reader=active.active_source_selection_mount(s,'reader'),initial_writer=job.initial_enrollment_job_mount(s,c,'writer'),initial_reader=job.initial_enrollment_job_mount(s,c,'reader'))))
"""
    mounts = json.loads(
        invoke(
            [
                'run',
                '--rm',
                '-i',
                '--network',
                'none',
                *common,
                '--user',
                '1000:1000',
                '--mount',
                f'type=bind,source={checkout},target={ROOT},readonly',
                '--workdir',
                str(ROOT),
                '--entrypoint',
                'python',
                tool,
                '-B',
                '-c',
                mount_script,
            ],
            canonical(dict(volume=volume, scope=s, catalog_fingerprint=catalog_ref, purpose=purpose)),
        )
    )
    # Use the actual stock operator function and private readback protocol;
    # explicitly remap the test volume constants before it sees the packet.
    # Do not launch against the canonical installation volume.
    generation_script = """import sys
from scripts.devcontainer import combined_native_setup_host_job as h, combined_native_setup_host_mounts as m, combined_native_setup_launch as l, portable_docker as d, combined_native_setup_operator as o
volume,project,custody_json=sys.argv[1:]
import json
from scripts.devcontainer import combined_native_review_mailbox as mailbox, portable_worker_custody_setup as w
from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody, TechnicalCustodyPreflight
assert volume.startswith('kaori-native-mount-fixture-')
custody=json.loads(custody_json)
prior=PriorCustody(tuple(custody['prior_workloads']),tuple(custody['prior_roots']))
completed=CompletedTechnicalCustody(custody['origin'],bytes.fromhex(custody['intake']),bytes.fromhex(custody['proof']),prior,tuple(tuple(row) for row in custody['pins']))
baseline=TechnicalCustodyPreflight('qualified',prior,completed)
h.read_technical_custody_preflight=lambda *args:baseline
h.recheck_qualified_technical_custody=lambda *args:baseline
original_request=o.run_owner_request
def fixture_request(request,**kwargs):
    # Real isolated native custody reads are held in the parent fixture role process.
    kwargs['stock_metadata']=False
    return original_request(request,**kwargs)
o.run_owner_request=fixture_request
assert volume.startswith('kaori-native-mount-fixture-')
h.VOLUME=m.VOLUME=l.VOLUME=d.VOLUME=mailbox.VOLUME=w.VOLUME=volume
original=h.native_setup_phase_command
child_code = "import sys; from scripts.devcontainer import combined_native_setup_job as j, combined_native_setup_launch as l, combined_native_source_identity as i, combined_native_source_owner_job as o, combined_native_source_active_selection as a; v=sys.argv[1]; assert v.startswith('kaori-native-mount-fixture-'); l.VOLUME=i.VOLUME=o.VOLUME=a.VOLUME=v; from scripts.devcontainer import combined_native_installation_delivery as d, combined_native_provider_readback as r, combined_native_setup_status_delivery as s, combined_native_witness_installer as t; from scripts.devcontainer import portable_docker as pd; d.VOLUME=r.VOLUME=s.VOLUME=t.VOLUME=pd.VOLUME=v; j.main()"
def phase_command(request, *, checkout, nonce):
    command=original(request,checkout=checkout,nonce=nonce)
    assert command[-2:]==['-m','scripts.devcontainer.combined_native_setup_job']
    return command[:-2]+['-c',child_code,volume]
h.native_setup_phase_command=phase_command
import time
original_phase=h.launch_native_setup_phase
def timed_phase(request,**kwargs):
    start=time.monotonic()
    print('REGISTERED_STOCK_PHASE_START='+request['phase'],file=sys.stderr,flush=True)
    try:
        result=original_phase(request,**kwargs)
        print('REGISTERED_STOCK_PHASE='+request['phase']+'; elapsed_ms='+str(int((time.monotonic()-start)*1000)), file=sys.stderr,flush=True)
        return result
    except Exception as exc:
        print('REGISTERED_STOCK_PHASE_REFUSED='+request['phase']+'; '+type(exc).__name__,file=sys.stderr,flush=True)
        raise
h.launch_native_setup_phase=timed_phase
o.main(project)
"""

    def stock_generation(req, *, ports, clock, prepare_generation=False, read_deployment=None):
        need(
            (prepare_generation is True and req == request)
            or (
                prepare_generation is False
                and req == dict(request, phase=req['phase'])
                and req['phase'] in ('prepare-enrollment', 'read-enrollment')
            )
            or (
                prepare_generation is False
                and req['phase'] == 'publish-source-identity'
                and {k: v for k, v in req.items() if k not in ('source_purpose', 'source_receipt_wire')}
                == dict(request, phase='publish-source-identity')
                and req['source_purpose'] in registered_purposes
                and req['source_receipt_wire'] == receipts[req['source_purpose']].hex()
            )
            or (
                not prepare_generation
                and (
                    req == request
                    or (
                        req['phase'] == 'publish-package'
                        and {
                            k: v
                            for k, v in req.items()
                            if k not in ('phase', 'intent_fingerprint', 'package_fingerprint', 'package_wire')
                        }
                        == {
                            k: v
                            for k, v in request.items()
                            if k not in ('phase', 'intent_fingerprint', 'package_fingerprint', 'package_wire')
                        }
                    )
                )
            )
        )
        command = [
            'run',
            '--rm',
            '-i',
            '--network',
            'none',
            *common,
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,noexec,size=32m,mode=1777',
            '--user',
            '1000:1000',
            '--group-add',
            str(Path('/var/run/docker.sock').stat().st_gid),
            '--mount',
            'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
            '--mount',
            f'type=bind,source={checkout},target={ROOT},readonly',
            '--mount',
            f'type=volume,source={volume},target=/home/vscode/.kaori-dev/fresh,volume-nocopy',
            '-e',
            'GIT_OPTIONAL_LOCKS=0',
            '-e',
            'KAORI_PORTABLE_PROJECT=' + project,
            '-e',
            'KAORI_PORTABLE_SOURCE=' + str(checkout),
            '--workdir',
            str(ROOT),
            '--entrypoint',
            'python3',
            operator_image,
            '-B',
            '-c',
            generation_script,
            volume,
            project,
            canonical(custody).decode('ascii'),
        ]
        with tempfile.TemporaryFile() as error:
            proc = subprocess.Popen(['docker', *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error)
            last_op = 'initial'
            counts = {}
            try:
                frames = native_job._Frames(proc, time.monotonic() + 600)
                packet = (
                    dict(request=req, prepare_generation=True)
                    if prepare_generation
                    else (dict(request=req, publish_review=True) if read_deployment else req)
                )
                deployment = read_deployment() if read_deployment else None
                frames.send(packet)
                while True:
                    try:
                        row = frames.receive()
                    except ValueError:
                        if not proc.stdin.closed:
                            proc.stdin.close()
                        proc.wait(timeout=10)
                        error.seek(0)
                        raw = error.read().decode('utf-8', 'replace')
                        for line in raw.splitlines():
                            if re.fullmatch(r'REGISTERED_STOCK_PHASE=[a-z-]+; elapsed_ms=[0-9]+', line):
                                print(line, flush=True)
                        hints = [line.strip() for line in raw.splitlines() if line.lstrip().startswith('File ')]
                        print(
                            'REGISTERED_GENERATION_OPERATOR_REFUSAL='
                            + ('; '.join(hints[-5:]) if hints else 'no stack frame'),
                            flush=True,
                        )
                        for category in (
                            'ModuleNotFoundError',
                            'permission denied',
                            'no such file',
                            'invalid mount',
                            'not found',
                            'not a directory',
                        ):
                            if category.lower() in raw.lower():
                                print('REGISTERED_GENERATION_REFUSAL_CATEGORY=' + category, flush=True)
                        raise
                    if set(row) == {'result'}:
                        result = (
                            transport.qualify_source_generation_result(req, row['result'])
                            if prepare_generation
                            else (
                                row['result']
                                if read_deployment
                                else transport.qualify_owner_operation_result(req, row['result'])
                            )
                        )
                        break
                    op, arg = transport.qualify_owner_read(row, allow_deployment=read_deployment is not None)
                    last_op = op
                    counts[op] = counts.get(op, 0) + 1
                    need(
                        (
                            op in ('scope', 'owner', 'catalog_fingerprint', 'catalog_approval', 'current_context')
                            and arg is None
                        )
                        or (not prepare_generation and op == 'pin' and arg.startswith('provider:'))
                        or (not prepare_generation and req['phase'] in ('prepare-package', 'publish-package'))
                    )
                    frames.send(
                        {
                            'value': transport.owner_readback(
                                req,
                                ports,
                                row,
                                clock=clock,
                                read_deployment=read_deployment,
                                expected_deployment=deployment,
                            )
                        }
                    )
                proc.stdin.close()
                need(proc.wait(timeout=20) == 0)
                print(
                    'REGISTERED_PARENT_READ_COUNTS=' + req['phase'] + '; ' + json.dumps(counts, sort_keys=True),
                    flush=True,
                )
                return result
            except Exception as exc:
                import traceback

                print(
                    'REGISTERED_PARENT_REFUSAL='
                    + req['phase']
                    + '; op='
                    + last_op
                    + '; '
                    + type(exc).__name__
                    + ':'
                    + ','.join(f.name + ':' + str(f.lineno) for f in traceback.extract_tb(exc.__traceback__)),
                    flush=True,
                )
                print('REGISTERED_PARENT_READ_COUNTS=' + json.dumps(counts, sort_keys=True), flush=True)
                raise
            finally:
                if proc.poll() is None:
                    if not proc.stdin.closed:
                        proc.stdin.close()
                    proc.wait(timeout=30)
                proc.stdout.close()
                error.seek(0)
                for line in error.read().decode('utf-8', 'replace').splitlines():
                    if re.fullmatch(
                        r'REGISTERED_STOCK_PHASE(?:_START|_REFUSED)?=[a-z-]+(?:; (?:elapsed_ms=[0-9]+|[A-Za-z]+))?',
                        line,
                    ):
                        print(line, flush=True)

    transport.invoke_native_setup_operator = stock_generation
    script = """import json,sys
from datetime import UTC,datetime,timedelta
from scripts.devcontainer import combined_native_source_identity as identity, combined_native_source_owner_job as owner_job, combined_native_source_active_selection as active
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope,NativePublicPin
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
from app.common.credential_version_proof import canonical_statement
p=json.loads(sys.stdin.readline())
volume=p['volume']; assert volume.startswith('kaori-native-mount-fixture-')
identity.VOLUME=owner_job.VOLUME=active.VOLUME=volume
s=NativeWitnessScope(**p['scope']); owner=bytes.fromhex(p['owner_pin']); catalog=bytes.fromhex(p['catalog'])
clock=lambda:datetime.now(UTC)
def rpc(op,arg=None):
    print(json.dumps(dict(op=op,argument=arg)),flush=True)
    return json.loads(sys.stdin.readline())['value']
def current_scope():
    assert rpc('scope')==p['scope']; return s
def current_owner():
    assert rpc('owner')==p['owner_pin']; return owner
def current_catalog():
    assert rpc('catalog')==p['catalog']; return catalog
base=dict(scope=s,read_scope=current_scope,read_owner_key=current_owner,read_catalog=current_catalog,
          read_expected_fingerprint=lambda:rpc('catalog_fingerprint'),clock=clock,excluded_keys=())
expectation=identity.bind_native_source_expectation_catalog(**base)
def read_pin(role):
    value=rpc('pin',role)
    return None if value is None else NativePublicPin(bytes.fromhex(value['public_key']),value['authority_ref'])
ports=dict(scope=s,read_scope=current_scope,read_expectation=expectation,read_native_pin=read_pin,clock=clock,excluded_keys=(owner,))
purpose=p['purpose']; mode=p['mode']
if mode=='issue':
    now=clock()
    options={}
    if purpose=='network_path_policy':
        from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
        def authority():
            a=rpc('network-authority'); return NetworkPolicyAuthority(bytes.fromhex(a['public_key']),a['authority_ref'],a['source_fingerprint'])
        options['read_network_authority']=authority
    wire=identity.issue_native_source_identity(purpose=purpose,assets=tuple(p['assets']),
       read_binding=lambda asset:LocalSourceBinding(**rpc('binding',asset)),
       sign=lambda statement:bytes.fromhex(rpc('sign',statement.hex())),
       issued_at=now,expires_at=min(now+timedelta(minutes=10),datetime.fromisoformat(p['expires_at'])),**ports,**options)
    value={'wire':wire.hex()}
elif mode=='read':
    read=identity.bind_native_provider_source_reader(**ports)
    value=all(read(q)==expectation(q).source for q in sorted(identity.PURPOSES))
else: raise ValueError('unexpected fixture phase')
print(json.dumps({'result':value}),flush=True)
"""
    wire = None
    signs = set()
    registered_purposes = tuple(
        sorted(p for p, row in registered.catalog['sources'].items() if row['state'] == 'registered')
    )
    with registration.NativeProviderMetadataReaders(service, registered, clock) as readers:

        def phase(mode, mounts=(), user='1000:1000'):
            nonlocal signs
            packet = dict(
                scope=s,
                volume=volume,
                owner_pin=service.pin.hex(),
                catalog=request['catalog_wire'],
                catalog_fingerprint=catalog_ref,
                mode=mode,
                purpose=purpose,
                assets=list(ASSETS),
                expires_at=request['expires_at'],
                wire=wire,
            )
            cmd = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--network',
                'none',
                *common,
                '--user',
                user,
                '--mount',
                f'type=bind,source={checkout},target={ROOT},readonly',
                '--workdir',
                str(ROOT),
            ]
            for mounted in mounts:
                need('source=' + volume + ',' in mounted)
                cmd += ['--mount', mounted]
            cmd += ['--entrypoint', 'python', tool, '-B', '-c', script]
            with tempfile.TemporaryFile() as error:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error, text=True)
                try:
                    proc.stdin.write(json.dumps(packet) + '\n')
                    proc.stdin.flush()
                    for line in proc.stdout:
                        row = json.loads(line)
                        if set(row) == {'result'}:
                            result = row['result']
                            break
                        need(set(row) == {'op', 'argument'})
                        readers.current()
                        op, arg = row['op'], row['argument']
                        if op == 'scope':
                            value = s
                        elif op == 'owner':
                            value = service.pin.hex()
                        elif op == 'catalog':
                            value = request['catalog_wire']
                        elif op == 'catalog_fingerprint' or op == 'catalog_approval':
                            value = catalog_ref
                        elif op == 'pin':
                            value = readers.read_pin(arg)
                        elif op == 'binding':
                            need(
                                mode == 'issue'
                                and arg in (('reference',) if purpose == 'independent_clock_reference' else ASSETS)
                            )
                            value = read_binding(purpose, arg)
                        elif op == 'network-authority':
                            need(mode == 'issue' and purpose == 'network_path_policy' and network_authority is not None)
                            value = network_authority
                        elif op == 'sign':
                            need(mode == 'issue' and purpose not in signs)
                            statement = bytes.fromhex(arg)
                            payload = json.loads(statement)
                            need(
                                payload['purpose'] == purpose
                                and payload['catalog_fingerprint'] == catalog_ref
                                and payload['scope'] == s
                                and payload['execution_authorized'] is False
                                and payload['mutation_authorized'] is False
                            )
                            from scripts.devcontainer import managed_native_source_signing as managed_signing
                            from scripts.devcontainer import native_provider_source_signer_job as signer_job

                            signer_job.ROOT = checkout
                            value = managed_signing.sign_registered_source_receipt(
                                service, registered, purpose, statement, readers=readers, clock=clock
                            ).hex()
                            signs.add(purpose)
                        else:
                            raise ValueError('unexpected fixture read')
                        proc.stdin.write(json.dumps({'value': value}) + '\n')
                        proc.stdin.flush()
                    else:
                        error.seek(0)

                        frames = [
                            line.strip()
                            for line in error.read().decode('utf-8', 'replace').splitlines()
                            if 'File "' in line
                        ]
                        print(
                            'REGISTERED_SOURCE_FIXTURE_REFUSAL='
                            + mode
                            + '; '
                            + ('; '.join(frames[-3:]) if frames else 'no child frame'),
                            flush=True,
                        )
                        need(False)
                    proc.stdin.close()
                    need(proc.wait(timeout=20) == 0)
                    return result
                finally:
                    if proc.poll() is None:
                        if not proc.stdin.closed:
                            proc.stdin.close()
                        proc.wait(timeout=30)
                    proc.stdout.close()

        receipts = {}
        for purpose in registered_purposes:
            wire = phase('issue')['wire']
            receipts[purpose] = bytes.fromhex(wire)
        need(signs == set(registered_purposes))
        print('NATIVE_REGISTERED_SOURCE_RECEIPTS=PASS; count=' + str(len(receipts)), flush=True)
    # The real independently signed source receipt already exists before
    # touching generation storage. One exact installer approval now covers
    # generation, publication and initial owner journal (all readbacks).
    approval = registration.source_batch_approval(registered, receipts, now=clock())
    from scripts.devcontainer.managed_issuer_installer import prepare_registered_native_owner_sources

    result = prepare_registered_native_owner_sources(service, receipts, read_approval=lambda: approval, clock=clock)
    need(result['state'] == 'enrollment_recorded' and result['registered_count'] == len(registered_purposes))
    print(
        'NATIVE_REGISTERED_SOURCE_BATCH=PASS; one exact approval, stock generation, source receipts, enrollment and readback; count='
        + str(len(receipts)),
        flush=True,
    )
    with registration.NativeProviderMetadataReaders(service, registered, clock) as readers:
        need(phase('read', mounts['source_readers']) is True)
    print(
        'NATIVE_REGISTERED_SOURCE_IDENTITY=PASS; actual disposable source bindings and separately signed receipts, metadata independent; count='
        + str(len(receipts)),
        flush=True,
    )
    if os.getenv('KAORI_QA_SOURCE_BATCH_ONLY') == '1':
        # This changed qualification is intentionally limited to the new
        # batch. No repetition of the already passed stock package vertical.
        return

    from scripts.devcontainer import combined_native_review_offer as offer
    from scripts.devcontainer import combined_native_setup_owner_service as owner_service
    from scripts.devcontainer import managed_native_owner_review_journal as journal

    # Fixture-only deployment actors; actual protected host signer and exact
    # registered provider metadata remain bound to this source generation.
    deployment = dict(
        deployment_ref='b' * 64,
        deployment_evidence_ref=service.permit.evidence_ref,
        source_owner_id=service.permit.source_owner_id,
        checker_id=service.permit.checker_id,
        cluster_id=service.permit.cluster_id,
        expires_at=service.permit.expires_at.isoformat(),
    )
    prior_roots = tuple(bytes.fromhex(k) for k in custody['prior_roots'])
    with registration.NativeProviderMetadataReaders(service, registered, clock) as readers:

        def current(value):
            readers.current()
            return value

        def native_pin(role):
            if role.startswith('provider:'):
                return readers.read_pin(role)
            custody_proc.stdin.write(role + '\n')
            custody_proc.stdin.flush()
            row = custody_proc.stdout.readline()
            need(bool(row) and len(row) <= 512)
            return json.loads(row)

        ports = native_job.ProtectedNativeSetupHostPorts(
            read_scope=lambda: current(s),
            read_owner_authorities=lambda: current((service.pin, prior_roots)),
            read_native_pin=native_pin,
            read_policy_generation=lambda: None,
            read_catalog_fingerprint=lambda: current(catalog_ref),
            read_catalog_approval=lambda: current(catalog_ref),
            read_intent_approval=lambda: None,
            read_package_fingerprint=lambda: None,
            read_renewal_approval=lambda: None,
            read_role_mounts=lambda: {},
        )

        def catalog_reader():
            return current(bytes.fromhex(request['catalog_wire']))

        journal.claim_owner_preparation(service.directory, request)
        review = owner_service.prepare_owner_package_review(
            request,
            ports=ports,
            read_catalog=catalog_reader,
            clock=clock,
            read_deployment=lambda: current(deployment),
        )
        need(review.registered_count == 1 and review.unavailable_count == 3 and review.offer_wire is not None)
        ref = journal.persist_owner_review(service.directory, review, now=clock())
        journal.link_owner_preparation(service.directory, request, review, now=clock())
        need(journal.read_owner_review(service.directory, ref, now=clock()) == review)
        print(
            'NATIVE_REGISTERED_OWNER_REVIEW=PASS; actual stock native review and public mailbox, fixture actors',
            flush=True,
        )
        data = offer.parse_review_offer(review.offer_wire, now=clock())
        approval = dict(
            schema='kaori.automation.native_source_owner_approval.v1',
            purpose=offer.PURPOSE,
            actor_id=data['source_owner_id'],
            state='approved',
            offer_fingerprint=ref,
            **{
                k: data[k]
                for k in (
                    'scope',
                    'catalog_fingerprint',
                    'deployment_ref',
                    'deployment_evidence_ref',
                    'expires_at',
                    'intent_fingerprint',
                )
            },
            **{k: False for k in offer.FLAGS},
        )
        journal.claim_owner_installation(service.directory, review, approval, now=clock())
        result = owner_service.install_owner_approved_package(
            review,
            ports=ports,
            read_catalog=catalog_reader,
            clock=clock,
            read_owner_approval=lambda fingerprint: current(approval) if fingerprint == ref else None,
        )
        need(
            result['state'] == 'setup_required' and result['registered_count'] == 1 and result['unavailable_count'] == 3
        )
        journal.record_owner_installation(service.directory, review, approval, result, now=clock())
        need(journal.read_owner_preparation(service.directory, request, now=clock())[0] == 'completed')
        print(
            'NATIVE_REGISTERED_OWNER_INSTALL=PASS; actual signed package, stock public mounts, active selection, status and durable completion',
            flush=True,
        )


def main():
    from scripts.devcontainer import combined_native_setup_host_job as native_job
    from scripts.devcontainer import combined_native_setup_owner_transport as transport
    from scripts.devcontainer import combined_native_source_host_signer as signer
    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer import managed_native_provider_metadata_preparation as preparation
    from scripts.devcontainer import portable_worker_custody_setup as worker_setup
    from scripts.devcontainer.native_provider_metadata_cohort_public import (
        admin_approval_payload,
        qualify_enrollment_receipt,
    )

    repo = Path.cwd().resolve()
    nonce = secrets.token_hex(8)
    project = 'kaori-dev-fresh-vscode-' + nonce
    volume = 'kaori-native-mount-fixture-' + nonce
    network = project + '_default'
    identity = nonce + '0' * 48
    tool = docker('image', 'inspect', '--format', '{{.Id}}', WORKSPACE)
    operator_image = docker('image', 'inspect', '--format', '{{.Id}}', OPERATOR)
    provider = DisposableNativeProvider(project, network)
    child = None
    source_children = {}
    all_sources = os.getenv('KAORI_QA_ALL_SOURCE_BATCH') == '1'
    bootstrap_only = os.getenv('KAORI_QA_PROVIDER_KEY_BOOTSTRAP_ONLY') == '1'
    need(not all_sources or os.getenv('KAORI_QA_SOURCE_BATCH_ONLY') == '1')
    need(not bootstrap_only or all_sources)
    custody_proc = None
    custody_name = None
    volume_created = network_id = None
    common = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--read-only', '--log-driver', 'none']
    with tempfile.TemporaryDirectory(prefix='kaori-native-metadata-registration-') as temp:
        home = Path(temp)
        checkout = home / 'checkout'
        checkout.mkdir()
        for name in ('app', 'scripts'):
            shutil.copytree(repo / name, checkout / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        (checkout / '.devcontainer').mkdir()
        shutil.copyfile(repo / '.devcontainer/portable-operator.sh', checkout / '.devcontainer/portable-operator.sh')
        (checkout / 'kaori').write_text('disposable exact source only\n')
        run('git', 'init', '-q', cwd=checkout)
        run('git', 'add', '.', cwd=checkout)
        run(
            'git',
            '-c',
            'user.name=Disposable Fixture',
            '-c',
            'user.email=fixture@example.invalid',
            'commit',
            '-qm',
            'fixture',
            cwd=checkout,
        )
        source = run('git', 'rev-parse', 'HEAD', cwd=checkout)
        need(not run('git', 'status', '--porcelain', '--untracked-files=all', cwd=checkout))
        try:
            need(docker('volume', 'create', '--label', LABEL + '=' + nonce, volume) == volume)
            volume_created = True
            network_id = docker(
                'network',
                'create',
                '--internal',
                '--label',
                LABEL + '=' + nonce,
                '--label',
                'com.docker.compose.project=' + project,
                network,
            )
            provider.start()
            print(
                docker(
                    'run',
                    '--rm',
                    '--network',
                    'none',
                    *common,
                    '--cap-add',
                    'CHOWN',
                    '--user',
                    '0:0',
                    '--mount',
                    f'type=bind,source={repo},target={ROOT},readonly',
                    '--mount',
                    f'type=volume,source={volume},target=/fixture,volume-nocopy',
                    '--mount',
                    f'type=bind,source={provider.ca},target=/fixture-ca.crt,readonly',
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python',
                    tool,
                    '-B',
                    FILE,
                    'seed',
                    project,
                    volume,
                    source,
                    tool,
                    provider.cluster,
                )
            )
            child = docker(
                'run',
                '-d',
                '--label',
                LABEL + '=' + nonce,
                '--label',
                'com.docker.compose.project=' + project,
                '--label',
                'com.docker.compose.service=workspace',
                '--network',
                network,
                *common,
                '--user',
                '1000:1000',
                '--mount',
                f'type=bind,source={checkout},target={ROOT},readonly',
                '--entrypoint',
                'sh',
                tool,
                '-ec',
                'sleep 1200',
            )
            need(re.fullmatch(r'[a-f0-9]{64}', child))
            s = dict(scope(project, source, tool), cluster=provider.cluster)
            purpose = 'independent_clock_reference'
            mount = 'kaori-native-provider-' + nonce

            def bao(args, payload=b''):
                result = provider.bao(args, token=provider.root, payload=payload)
                need(result.returncode == 0)
                return result.stdout

            selected_purposes = sorted(registration.PURPOSES) if all_sources else [purpose]
            keys = {p: registration.PURPOSES[p] + '-source' for p in selected_purposes}
            if not all_sources:
                bao(['secrets', 'enable', '-path=' + mount, 'transit'])
                for k in sorted(set(keys.values()) | {'dns-source'}):
                    bao(
                        [
                            'write',
                            '-format=json',
                            mount + '/keys/' + k,
                            'type=ed25519',
                            'exportable=false',
                            'allow_plaintext_backup=false',
                        ]
                    )
            network_authority = None
            if all_sources:
                # Three real isolated Linux containers, no network route to
                # X300 or outside. Machine IDs are unique fixture identities;
                # inspect actual resolver, UID and network namespace each time.
                for asset in ASSETS:
                    cid = docker(
                        'run',
                        '-d',
                        '--label',
                        LABEL + '=' + nonce,
                        '--network',
                        'none',
                        '--cap-drop',
                        'ALL',
                        '--cap-add',
                        'SETUID',
                        '--cap-add',
                        'SETGID',
                        '--security-opt',
                        'no-new-privileges:true',
                        '--user',
                        '0:0',
                        '--mount',
                        f'type=bind,source={checkout},target={ROOT},readonly',
                        '--workdir',
                        str(ROOT),
                        '--entrypoint',
                        'sh',
                        tool,
                        '-ec',
                        'sleep 1200',
                    )
                    need(re.fullmatch(r'[a-f0-9]{64}', cid))
                    source_children[asset] = cid
                    docker(
                        'exec',
                        cid,
                        'python',
                        '-B',
                        '-c',
                        "from pathlib import Path; import secrets; p=Path('/etc/machine-id'); assert not p.is_symlink(); p.write_text(secrets.token_hex(16)+chr(10)); p.chmod(0o644)",
                    )
                # This is a fixture network owner's independent public identity
                # only. No prospective external path Allow proof is issued.
                net_key = Ed25519PrivateKey.generate()
                network_authority = dict(
                    public_key=net_key.public_key().public_bytes_raw().hex(),
                    authority_ref=sha256(('fixture-network-owner:' + nonce).encode()).hexdigest(),
                    source_fingerprint=sha256(('fixture-network-identity:' + nonce).encode()).hexdigest(),
                )
                del net_key

            def read_source_binding(p, asset):
                if p == 'independent_clock_reference':
                    need(asset == 'reference')
                    return actual_binding()
                need(all_sources and asset in source_children)
                cid = source_children[asset]
                script = """import sys,json,pwd
from dataclasses import asdict
from scripts.devcontainer import combined_linux_native_sources as n
purpose,asset=sys.argv[1:]
kw={}
if purpose=='dns_resolution':
    kw['resolver_fingerprint']=n.resolver_policy_fingerprint()
elif purpose=='network_path_policy':
    kw['network_namespace_ref']=n._network_namespace_fingerprint()
elif purpose=='privileged_identity':
    account=pwd.getpwnam('vscode'); assert account.pw_uid==1000
    kw.update(principal=account.pw_name,uid=account.pw_uid)
else: raise ValueError
b=n.LocalSourceBinding(purpose,asset,n._machine_fingerprint(),n._implementation_fingerprint(),**kw)
n.qualify_local_binding(b,purpose)
if purpose=='privileged_identity': assert n.observe_privilege_policy(b,b.principal,b.uid).state=='eligible'
print(json.dumps(asdict(b),sort_keys=True,separators=(',',':')))
"""
                return json.loads(docker('exec', cid, 'python', '-B', '-c', script, p, asset))

            owner = Ed25519PrivateKey.generate()
            host_pin = owner.public_key().public_bytes_raw()
            if all_sources:
                bootstrap_now = datetime.now(UTC)

                def source_snapshot():
                    return {
                        p: {
                            asset: read_source_binding(p, asset)
                            for asset in (('reference',) if p == 'independent_clock_reference' else ASSETS)
                        }
                        for p in selected_purposes
                    }

                public_bindings = source_snapshot()
                public_packet = dict(
                    scope=s,
                    assets=ASSETS,
                    owner=host_pin.hex(),
                    authority=network_authority,
                    bindings=public_bindings,
                    issued=bootstrap_now.isoformat(),
                    expires=(bootstrap_now + timedelta(minutes=10)).isoformat(),
                )
                bootstrap_script = """import sys,json
from datetime import UTC,datetime
from scripts.devcontainer import native_provider_key_bootstrap as keys
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.combined_native_witness_producer import NativeWitnessScope
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport,KV2TransportPolicy
p=json.load(sys.stdin)
scope=NativeWitnessScope(**p['scope']); owner=bytes.fromhex(p['owner'])
a=p['authority']; authority=NetworkPolicyAuthority(bytes.fromhex(a['public_key']),a['authority_ref'],a['source_fingerprint'])
clock=lambda:datetime.now(UTC)
def plan():
    return keys.prepare_provider_key_batch(scope=scope,assets=p['assets'],read_scope=lambda:scope,read_assets=lambda:p['assets'],read_owner_key=lambda:owner,read_binding=lambda purpose,asset:LocalSourceBinding(**p['bindings'][purpose][asset]),read_network_authority=lambda:authority,clock=clock,issued_at=datetime.fromisoformat(p['issued']),expires_at=datetime.fromisoformat(p['expires']))
candidate=plan()
if p.get('prepare') is True:
    print(json.dumps(keys.provider_key_approval_payload(candidate)))
    sys.exit(0)
assert candidate.fingerprint==p['fingerprint']
transport=KV2HTTPTransport(endpoint='https://secret-store:8200',policy=KV2TransportPolicy(provider_label='OpenBao',allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
args=dict(transport=transport,root=p['root'],plan=candidate,read_current_plan=plan,read_owner_pin=lambda:owner,read_approval_wire=lambda:bytes.fromhex(p['wire']),clock=clock)
rows=keys.provision_approved_provider_key_batch(**args)
try:
    keys.provision_approved_provider_key_batch(**args)
except ValueError:
    pass
else:
    raise ValueError('existing native cohort replay accepted')
print(json.dumps(rows))
"""
                plan_run = subprocess.run(
                    [
                        'docker',
                        'run',
                        '--rm',
                        '-i',
                        '--network',
                        'none',
                        *common,
                        '--user',
                        '1000:1000',
                        '--mount',
                        f'type=bind,source={checkout},target={ROOT},readonly',
                        '--workdir',
                        str(ROOT),
                        '--entrypoint',
                        'python',
                        tool,
                        '-B',
                        '-c',
                        bootstrap_script,
                    ],
                    input=canonical(dict(public_packet, prepare=True)),
                    capture_output=True,
                    timeout=60,
                )
                need(plan_run.returncode == 0)
                approval_body = json.loads(plan_run.stdout)
                need(source_snapshot() == public_bindings)
                approval_wire = canonical(
                    dict(payload=approval_body, signature=owner.sign(canonical(approval_body)).hex())
                )
                boot_run = subprocess.run(
                    [
                        'docker',
                        'run',
                        '--rm',
                        '-i',
                        '--network',
                        network,
                        *common,
                        '--user',
                        '1000:1000',
                        '--mount',
                        f'type=bind,source={checkout},target={ROOT},readonly',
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
                        '--workdir',
                        str(ROOT),
                        '--entrypoint',
                        'python',
                        tool,
                        '-B',
                        '-c',
                        bootstrap_script,
                    ],
                    input=canonical(
                        dict(
                            public_packet,
                            fingerprint=approval_body['plan_fingerprint'],
                            wire=approval_wire.hex(),
                            root=provider.root,
                        )
                    ),
                    capture_output=True,
                    timeout=120,
                )
                need(boot_run.returncode == 0)
                bootstrap_rows = json.loads(boot_run.stdout)
                need(source_snapshot() == public_bindings)
                need(set(bootstrap_rows) == set(registration.PURPOSES))
                print(
                    'NATIVE_PROVIDER_KEY_BOOTSTRAP=PASS; four actual non-exportable keys; exact approval; replay refused',
                    flush=True,
                )
            sources = {p: {'state': 'unavailable'} for p in registration.PURPOSES}
            for p in selected_purposes:
                observed = json.loads(bao(['read', '-format=json', mount + '/keys/' + keys[p]]))['data']
                source_pin = base64.b64decode(observed['keys']['1']['public_key'], validate=True).hex()
                identities = {
                    asset: read_source_binding(p, asset)
                    for asset in (('reference',) if p == 'independent_clock_reference' else ASSETS)
                }
                if p != 'independent_clock_reference':
                    need(len({row['machine_fingerprint'] for row in identities.values()}) == 3)
                manifest = dict(
                    schema='kaori.linux-native-provider-source.v1',
                    purpose=p,
                    assets=list(ASSETS),
                    native_identities=identities,
                )
                if p == 'network_path_policy':
                    manifest['network_authority'] = network_authority
                sources[p] = dict(
                    state='registered',
                    public_key=source_pin,
                    authority_ref=registration.provider_reference(s, p),
                    source_fingerprint=sha256(canonical(manifest)).hexdigest(),
                )
            pin = sources[purpose]['public_key']
            print('NATIVE_METADATA_ACTUAL_SOURCE_BINDINGS=PASS; count=' + str(len(selected_purposes)), flush=True)
            if all_sources:
                need(sources == bootstrap_rows)
                if bootstrap_only:
                    need(provider.bao(['token', 'revoke', '-self'], token=provider.root).returncode == 0)
                    need(provider.bao(['token', 'lookup-self'], token=provider.root).returncode != 0)
                    provider.root = None
                    print(
                        'NATIVE_PROVIDER_KEY_BOOTSTRAP_READBACK=PASS; four public catalog pins; root retired',
                        flush=True,
                    )
                    return
            directory = home / '.kaori-deployment-signers' / identity
            directory.mkdir(parents=True, mode=0o700)
            directory.parent.chmod(0o700)
            (directory / 'root.key').write_bytes(
                owner.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
            )
            (directory / 'root.pub').write_text(host_pin.hex())
            for file in (directory / 'root.key', directory / 'root.pub'):
                file.chmod(0o600)
            del owner
            signer._home = lambda: home
            signer._portable_identity = lambda: (identity, source)
            now = datetime.now(UTC)

            def clock():
                return datetime.now(UTC)

            source_ports = dict(
                read_scope=lambda: s,
                read_owner_key=lambda: host_pin,
                read_sources=lambda: sources,
                read_active_fingerprint=lambda: None,
                clock=clock,
                issued_at=now,
                expires_at=now + timedelta(minutes=15),
            )
            review = signer.prepare_initial_source_catalog_review(**source_ports)
            wire = signer.issue_initial_source_catalog(review, **source_ports, read_approval=lambda: review.fingerprint)
            print('NATIVE_METADATA_CATALOG=PASS; actual host journal and signed isolated source selection', flush=True)
            permit = SimpleNamespace(
                project=project,
                source_sha=source,
                cluster_id=provider.cluster,
                workspace_image=tool,
                job_image=tool,
                connection_id=s['connection_id'],
                source_owner_id=17,
                checker_id=18,
                evidence_ref='a' * 64,
                expires_at=now + timedelta(hours=1),
            )

            def runtime():
                need(
                    run('git', 'rev-parse', 'HEAD', cwd=checkout) == source
                    and not run('git', 'status', '--porcelain', '--untracked-files=all', cwd=checkout)
                )
                need(docker('inspect', '--format', '{{.Image}}', child) == tool)
                need(
                    docker(
                        'network', 'inspect', '--format', '{{ index .Labels "com.docker.compose.project" }}', network
                    )
                    == project
                )

            def invoke(args, data=b'', timeout=20):
                result = subprocess.run(
                    ['docker', '--context', 'default', *args], input=data, capture_output=True, timeout=timeout
                )
                need(result.returncode == 0)
                return result.stdout

            service = SimpleNamespace(
                directory=directory, pin=host_pin, permit=permit, runtime=runtime, invoke=invoke, context='default'
            )
            preparation.ROOT = registration.ROOT = checkout
            worker_setup.VOLUME = volume
            portable = runpy.run_path(str(repo / '.devcontainer/initialize-portable.py'))
            factory = portable['operator_args']
            factory.__globals__['ROOT'] = checkout
            factory.__globals__['STATE_VOLUME'] = volume

            def stock(request, *, ports, clock, metadata_purpose, metadata_read_only, workload_kind='metadata'):
                command = factory('/var/run/docker.sock', identity, operator_image, 'native-source-owner-setup')
                index = command.index(operator_image)
                command[index:index] = ['--entrypoint', 'bash', '--label', LABEL + '=' + nonce, '--log-driver', 'none']
                index = command.index(operator_image)
                command.insert(index + 1, '/workspace/kaori/.devcontainer/portable-operator.sh')
                name = 'kaori-portable-operator-' + nonce
                with tempfile.TemporaryFile() as err:
                    proc = subprocess.Popen(
                        ['docker', *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err
                    )
                    try:
                        frames = native_job._Frames(proc, time.monotonic() + 90)
                        frames.send(
                            {
                                'request': request,
                                'metadata_purpose': metadata_purpose,
                                'metadata_read_only': metadata_read_only,
                                **({'workload_kind': 'signer'} if workload_kind == 'signer' else {}),
                            }
                        )
                        result = None
                        while True:
                            row = frames.receive()
                            if set(row) == {'result'}:
                                result = transport.qualify_metadata_workload_result(row['result'])
                                break
                            op, arg = transport.qualify_owner_read(row)
                            need(
                                op in ('scope', 'owner', 'catalog_fingerprint', 'catalog_approval', 'current_context')
                                and arg is None
                            )
                            frames.send({'value': transport.owner_readback(request, ports, row, clock=clock)})
                        proc.stdin.close()
                        need(proc.wait(timeout=20) == 0 and result is not None)
                        err.seek(0)
                        need('PORTABLE_CHECKOUT_BIND=PASS' in err.read().decode('utf-8', 'replace'))
                        return result
                    finally:
                        if proc.poll() is None:
                            if not proc.stdin.closed:
                                proc.stdin.close()
                            try:
                                proc.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                need(
                                    docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', name)
                                    == nonce
                                )
                                docker('rm', '-f', name)
                                proc.wait(timeout=10)
                        if not proc.stdin.closed:
                            proc.stdin.close()
                        proc.stdout.close()

            transport.invoke_native_setup_operator = stock
            selection = dict(
                schema=preparation.SCHEMA,
                scope=s,
                permit_evidence_ref=permit.evidence_ref,
                catalog_fingerprint=sha256(wire).hexdigest(),
                predecessor_fingerprint=None,
                issued_at=now.isoformat(),
                expires_at=(now + timedelta(minutes=12)).isoformat(),
                policy_generation=None,
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )
            approval = sha256(canonical(selection)).hexdigest()
            prepared = preparation.prepare_managed_provider_metadata(
                service, selection, read_approval=lambda: approval, clock=clock
            )
            need(prepared.presentation['registered_count'] == len(selected_purposes))
            print(
                'NATIVE_METADATA_PREPARATION=PASS; actual stock workload and isolated public cohort plan job',
                flush=True,
            )
            # Disposable fixture's already-held private admin lifecycle. The
            # packet is delivered through a pipe; no token in args/output.
            admin_payload = admin_approval_payload(prepared.packet, prepared.presentation, now=clock())
            admin_approval = sha256(canonical(admin_payload)).hexdigest()
            admin_wire = preparation.claim_metadata_admin_enrollment(
                service,
                prepared,
                read_preparation_approval=lambda: approval,
                read_admin_approval=lambda: admin_approval,
                clock=clock,
            )
            provision_script = """import sys,json
from datetime import UTC,datetime
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport,KV2TransportPolicy
from pathlib import Path
from scripts.devcontainer.native_provider_metadata_cohort import provision_approved_metadata_cohort
p=json.load(sys.stdin)
transport=KV2HTTPTransport(endpoint='https://secret-store:8200',policy=KV2TransportPolicy(provider_label='OpenBao',allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
print(json.dumps(provision_approved_metadata_cohort(p['packet'],transport=transport,root=p['root'],read_owner_pin=lambda:bytes.fromhex(Path('/fixture-owner.pub').read_text().strip()),read_approval_wire=lambda:bytes.fromhex(p['approval_wire']),clock=lambda:datetime.now(UTC))))
"""
            args = [
                'run',
                '--rm',
                '-i',
                '--pull',
                'never',
                '--network',
                network,
                *common,
                '--user',
                '1000:1000',
                '--mount',
                f'type=bind,source={checkout},target={ROOT},readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/run/kaori/operator-ca.crt,readonly',
                '--mount',
                f'type=bind,source={directory / "root.pub"},target=/fixture-owner.pub,readonly',
                '--tmpfs',
                '/tmp:rw,noexec,nosuid,nodev,size=32m',
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                '--workdir',
                str(ROOT),
                '--entrypoint',
                'python',
                tool,
                '-B',
                '-c',
                provision_script,
            ]
            # Stock signer private identities use independent canonical purpose leaves.
            from scripts.devcontainer import native_provider_source_signer_public as source_signer

            signer_preparation = preparation.signer_preparation_fingerprint(prepared)
            prepared_signers = preparation.prepare_managed_source_signers(
                service,
                prepared,
                read_preparation_approval=lambda: approval,
                read_signer_preparation_approval=lambda: signer_preparation,
                clock=clock,
            )
            signer_plan = source_signer.derive_signer_public(prepared_signers.packet, now=clock())
            signer_admin = sha256(
                canonical(source_signer.signer_admin_payload(prepared_signers.packet, signer_plan, now=clock()))
            ).hexdigest()
            signer_wire = preparation.claim_signer_admin_enrollment(
                service,
                prepared,
                prepared_signers,
                read_preparation_approval=lambda: approval,
                read_signer_preparation_approval=lambda: signer_preparation,
                read_admin_approval=lambda: signer_admin,
                clock=clock,
            )
            signer_script = """import json,sys
from datetime import UTC,datetime
from pathlib import Path
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport,KV2TransportPolicy
from scripts.devcontainer.native_provider_source_signer import provision_approved_signer_cohort
p=json.load(sys.stdin)
transport=KV2HTTPTransport(endpoint='https://secret-store:8200',policy=KV2TransportPolicy(provider_label='OpenBao',allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE'))
kw=dict(transport=transport,root=p['root'],read_current_packet=lambda:p['packet'],read_owner_pin=lambda:bytes.fromhex(Path('/fixture-owner.pub').read_text().strip()),read_approval_wire=lambda:bytes.fromhex(p['approval_wire']),clock=lambda:datetime.now(UTC))
result=provision_approved_signer_cohort(p['packet'],**kw)
try:
    provision_approved_signer_cohort(p['packet'],**kw)
except ValueError:
    pass
else:
    raise ValueError('source signer role replay accepted')
print(json.dumps(result))
"""
            signer_args = args[:-1]
            idx = signer_args.index('--entrypoint')
            signer_args[idx:idx] = ['-e', 'APP_ENV=development', '-e', 'KAORI_LOCAL_RECOVERY_TARGET=' + project]
            signer_args += [signer_script]
            signer_receipt = json.loads(
                invoke(
                    signer_args,
                    canonical(
                        dict(packet=prepared_signers.packet, root=provider.root, approval_wire=signer_wire.hex())
                    ),
                    180,
                )
            )
            need(
                signer_receipt['cohort_fingerprint'] == signer_plan['cohort_fingerprint']
                and signer_receipt['roles'] == signer_plan['roles']
                and signer_receipt['execution_authorized'] is False
            )
            print(
                'NATIVE_PROVIDER_SIGNER_COHORT=PASS; stock purpose identities and exact native JWT roles; replay refused',
                flush=True,
            )
            root = provider.root
            receipt = json.loads(
                invoke(
                    args,
                    canonical(dict(packet=prepared.packet, root=root, approval_wire=admin_wire.hex())),
                    90,
                )
            )
            qualify_enrollment_receipt(prepared.presentation, receipt)
            custody_name = 'kaori-registered-source-custody-' + nonce
            custody_args = [
                'docker',
                'run',
                '--rm',
                '-i',
                '--name',
                custody_name,
                '--label',
                LABEL + '=' + nonce,
                '--network',
                network,
                *common,
                '--user',
                '0:0',
                '--mount',
                f'type=bind,source={repo},target={ROOT},readonly',
                '--mount',
                f'type=bind,source={provider.ca},target=/fixture-tls/server.crt,readonly',
                '-e',
                'APP_ENV=development',
                '-e',
                'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                '-e',
                'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                '-e',
                'INTEGRATION_OPENBAO_CA_BUNDLE=/fixture-tls/server.crt',
                '--workdir',
                str(ROOT),
                '--entrypoint',
                'python',
                tool,
                '-B',
                '-m',
                'tests.integrations.combined_native_managed_setup_fixture_4800',
                'custody',
            ]
            custody_error = tempfile.TemporaryFile(mode='w+t')
            custody_proc = subprocess.Popen(
                custody_args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=custody_error, text=True
            )
            custody_proc.stdin.write(json.dumps(dict(scope=s, root=root)) + '\n')
            custody_proc.stdin.flush()
            raw_custody = custody_proc.stdout.readline()
            need(bool(raw_custody) and len(raw_custody) <= 65536)
            custody = json.loads(raw_custody)
            need(len(custody['pins']) == 6 and len(custody['prior_roots']) == 4)
            need(provider.bao(['token', 'lookup-self'], token=root).returncode != 0)
            provider.root = None
            del root
            print(
                'NATIVE_REGISTERED_TECHNICAL_CUSTODY=PASS; actual isolated 4 prior and 6 technical roles, root retired',
                flush=True,
            )
            print(
                'NATIVE_METADATA_COHORT_ENROLLED=PASS; exact native admin cohort, root retired, no source signer access',
                flush=True,
            )
            # Fixture-only bounded diagnostics: actual role mounts/native read,
            # never print exception arguments, tokens or private material.
            row = prepared.presentation['roles'][purpose]
            metadata_packet = dict(
                project=project,
                purpose=purpose,
                cluster_id=provider.cluster,
                expected_public_sha256=row['workload_public_sha256'],
                public_key=pin,
                authority_ref=row['authority_ref'],
            )
            probe = worker_setup._job(project, str(checkout), network=network)
            probe.extend(
                [
                    '--interactive',
                    '--mount',
                    worker_setup._mount(
                        project,
                        'combined-independent-witness/provider-metadata/' + purpose + '/identity.pem',
                        '/run/kaori/native-provider-metadata/identity.pem',
                    ),
                    '--mount',
                    worker_setup._mount(project, 'public-ca.crt', '/run/kaori/operator-ca.crt'),
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                    tool,
                    '-B',
                    '-c',
                    """import json,sys,traceback
from app.integrations.secrets_management.secrets_pki.providers.openbao.native_provider_metadata_identity import read_provider_metadata
try:
    print(json.dumps(read_provider_metadata(**json.load(sys.stdin))))
except Exception as exc:
    print("METADATA_FIXTURE_DIAGNOSTIC=" + type(exc).__name__ + ":" + ",".join(f.name+":"+str(f.lineno) for f in traceback.extract_tb(exc.__traceback__)),file=sys.stderr)
    raise SystemExit(1)
""",
                ]
            )
            checked = subprocess.run(
                ['docker', '--context', 'default', *probe],
                input=canonical(metadata_packet),
                capture_output=True,
                timeout=60,
            )
            if checked.returncode:
                # Only fixed diagnostic stack names/line numbers or the native
                # Docker daemon's mount-error category; no raw provider response.
                lines = [
                    line
                    for line in checked.stderr.decode('utf-8', 'replace').splitlines()
                    if line.startswith('METADATA_FIXTURE_DIAGNOSTIC=')
                ]
                print(
                    'NATIVE_METADATA_ROLE_PROBE_REFUSED=' + (';'.join(lines) if lines else 'docker child/mount error'),
                    flush=True,
                )
                if not lines:
                    msg = checked.stderr.decode('utf-8', 'replace')
                    for category in (
                        'not a directory',
                        'no such file',
                        'invalid mount',
                        'permission denied',
                        'read-only',
                        'executable file not found',
                    ):
                        if category in msg.lower():
                            print('METADATA_DOCKER_CATEGORY=' + category, flush=True)
                need(False)
            need(json.loads(checked.stdout) == dict(public_key=pin, authority_ref=row['authority_ref']))
            print('NATIVE_METADATA_CANONICAL_ROLE_MOUNT=PASS', flush=True)
            reg_approval = sha256(canonical(prepared.registration_payload)).hexdigest()
            original_qualify = registration.qualify_readers

            def qualify_diagnostic(*args, **kwargs):
                import traceback

                try:
                    return original_qualify(*args, **kwargs)
                except Exception as exc:
                    print(
                        'NATIVE_METADATA_REGISTRATION_DIAGNOSTIC='
                        + type(exc).__name__
                        + ':'
                        + ','.join(f.name + ':' + str(f.lineno) for f in traceback.extract_tb(exc.__traceback__)),
                        flush=True,
                    )
                    raise

            registration.qualify_readers = qualify_diagnostic
            registered = preparation.register_enrolled_provider_metadata(
                service,
                prepared,
                receipt,
                read_preparation_approval=lambda: approval,
                read_registration_approval=lambda: reg_approval,
                clock=clock,
            )
            need(registered.request == prepared.packet['request'])
            need(registration.read_registered_native_owner(service, now=clock()) == registered)
            need(registration.run_registered_native_owner_cycle(service, clock=clock) == 'disabled')
            print(
                'NATIVE_METADATA_OWNER_REGISTRATION=PASS; actual native metadata readback, signed registration, controller disabled',
                flush=True,
            )
            source_generation(
                registration,
                transport,
                native_job,
                service,
                registered,
                volume,
                project,
                checkout,
                repo,
                tool,
                operator_image,
                common,
                clock,
                invoke,
                provider,
                mount,
                keys,
                read_source_binding,
                network_authority,
                custody,
                custody_proc,
            )
            audit = run('docker', 'exec', provider.cid, 'wc', '-c', '/openbao/audit/audit.jsonl')
            need(re.fullmatch(r'[0-9]+ /openbao/audit/audit.jsonl', audit))
            print('NATIVE_REGISTERED_SOURCE_AUDIT_BYTES=' + audit.split()[0], flush=True)
            print('NATIVE_PROVIDER_SIGNER_WORKLOADS=PASS; no fixture root-issued signing tokens', flush=True)
            need(registration.run_registered_native_owner_cycle(service, clock=clock) == 'disabled')
        finally:
            if custody_proc is not None:
                if custody_proc.poll() is None:
                    custody_proc.stdin.write('STOP\n')
                    custody_proc.stdin.flush()
                    custody_proc.stdin.close()
                    try:
                        custody_proc.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        need(
                            docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', custody_name)
                            == nonce
                        )
                        docker('rm', '-f', custody_name)
                        custody_proc.wait(timeout=10)
                custody_proc.stdout.close()
                custody_error.close()
            for cid in source_children.values():
                need(docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', cid) == nonce)
                need(docker('rm', '-f', cid) == cid)
            provider.close()
            if child:
                need(docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', child) == nonce)
                need(docker('rm', '-f', child) == child)
            if network_id:
                need(
                    docker('network', 'inspect', '--format', '{{ index .Labels "' + LABEL + '" }}', network_id) == nonce
                )
                need(docker('network', 'rm', network_id) == network_id)
            if volume_created:
                need(docker('volume', 'inspect', '--format', '{{ index .Labels "' + LABEL + '" }}', volume) == nonce)
                need(docker('volume', 'rm', volume) == volume)
            print('NATIVE_METADATA_NATIVE_REGISTRATION_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    main()
