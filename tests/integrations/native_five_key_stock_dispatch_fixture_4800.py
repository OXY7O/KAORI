"""Real isolated stock outer operator -> private root child -> TLS quorum.

Only fixture keys, users, state volume and network. Actual Docker peer
credentials and scoped source/permit/locks are checked. No X300 or live host
authority, no fixture credential is printed.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts.devcontainer import combined_native_setup_host_job as stock_host
from scripts.devcontainer import fresh_credential_launcher as launcher
from scripts.devcontainer import fresh_installer_https as browser_https
from scripts.devcontainer import fresh_installer_input_bridge as bridge
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_installer_trust as browser_trust
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_five_key_dispatch as managed
from scripts.devcontainer import native_five_key_daemon_exec_transport as daemon_input
from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_private_wire as public_wire
from scripts.devcontainer import native_five_key_review as batch
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
from scripts.devcontainer.combined_vmware_network_source import VMwareMember, VMwareSource
from scripts.devcontainer.fresh_native_custody_installer_ui import InstallerUI
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_existing_development_custody import (
    ExistingDevelopmentCustodyGate,
    qualify_client_identity,
)
from scripts.devcontainer.native_five_key_credential_sequence import qualify_request
from scripts.devcontainer.native_five_key_private_job import credential_ready
from scripts.devcontainer.native_public_review_primitives import NativeWitnessScope
from tests.integrations.combined_native_openbao_fixture_4800 import DisposableNativeProvider
from tests.integrations.combined_native_setup_host_mount_fixture_4800 import (
    FILE,
    OPERATOR,
    ROOT,
    STATE,
    WORKSPACE,
    docker,
    need,
    run,
    scope,
)
from tests.integrations.native_vmware_authority_key_native_fixture_4800 import CHILD

LABEL = 'org.kaori.fixture.five-key-stock-dispatch'


def clock():
    return datetime.now(UTC)


def fixture_checkout(repo, target):
    target.mkdir()
    names = subprocess.check_output(['git', 'ls-files', '-z', 'app', 'scripts'], cwd=repo).split(b'\0')
    names += subprocess.check_output(
        ['git', 'ls-files', '--others', '--exclude-standard', '-z', 'app', 'scripts'], cwd=repo
    ).split(b'\0')
    for item in {n for n in names if n}:
        path = Path(os.fsdecode(item))
        src = repo / path
        need(src.is_file() and not src.is_symlink())
        dest = target / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        dest.chmod(0o755 if src.stat().st_mode & 0o111 else 0o644)
    shutil.copyfile(repo / FILE, target / 'fixture.py')
    run('git', 'init', '-q', cwd=target)
    if os.environ.get('KAORI_FIXTURE_HISTORICAL_STOCK') == '1':
        run('git', '-c', 'user.name=Disposable Fixture', '-c', 'user.email=fixture@example.invalid',
            'commit', '--allow-empty', '-qm', 'historical stock source', cwd=target)
    run('git', 'add', '.', cwd=target)
    run(
        'git',
        '-c',
        'user.name=Disposable Fixture',
        '-c',
        'user.email=fixture@example.invalid',
        'commit',
        '-qm',
        'stock five-key fixture',
        cwd=target,
    )
    return run('git', 'rev-parse', 'HEAD', cwd=target)


def signed_permit(owner, s, image, provider_image, now):
    body = dict(
        schema=issuer._SCHEMA,
        purpose='publish-issuer-evidence',
        project=s.project,
        source_sha=s.source,
        workspace_image=image,
        job_image=image,
        provider_image=provider_image,
        cluster_id=s.cluster,
        connection_id=s.connection_id,
        issuer_instance_id=1,
        key_version=1,
        deployment_ref='a' * 64,
        key_sha256='b' * 64,
        source_owner_id=12,
        checker_id=13,
        authority_volume=s.project + '-issuer-authority',
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(hours=1)).isoformat(),
    )
    return canonical(dict(payload=body, signature=owner.sign(canonical(body)).hex()))


class FixtureCustodyBrowser:
    """Real local TLS/HTTP form using only discarded test credentials and key."""

    def __init__(self, stack, temp, context, selection_ref, *, timed=False):
        key = generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'disposable existing custody')])
        now = clock()
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, None, None), critical=True)
            .sign(key, hashes.SHA256())
        )
        pem = cert.public_bytes(serialization.Encoding.PEM)
        client_cert, client_key = temp / 'fixture-client.crt', temp / 'fixture-client.key'
        client_cert.write_bytes(pem)
        client_key.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        client_key.chmod(0o600)
        identity = qualify_client_identity(pem, 'f' * 64, now=now)
        self.gate = ExistingDevelopmentCustodyGate(
            context, identity, legacy_selection_ref=selection_ref, read_identity=lambda: identity, clock=clock, timed_operation=timed
        )
        # The approved App actors are fixture inputs, exactly as in the prior
        # stock fixture; actual stock locks and private socket remain real.
        self.gate.bind_live(lambda: need(clock() < datetime.fromisoformat(context['expires_at'])))
        tls = browser_https.create_local_certificate(temp / 'fixture-browser-server')
        self.public = stack.enter_context(InstallerUI())
        self.public.begin_existing_development(self.gate)
        self.secure = stack.enter_context(browser_https.ProtectedInstallerUI(tls, tls.fingerprint, self.public.origin))
        self.tls = tls
        self.initial_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.initial_ctx.load_verify_locations(cafile=str(tls.certificate))
        self.client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.client_ctx.load_verify_locations(cafile=str(tls.certificate))
        self.client_ctx.load_cert_chain(str(client_cert), str(client_key))
        self.cookie = None

    def post(self, conn, path, fields, origin, cookie=None):
        headers = {'Origin': origin, 'Content-Type': 'application/x-www-form-urlencoded'}
        if cookie is not None:
            headers['Cookie'] = cookie
        conn.request('POST', path, urlencode(fields), headers)
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()

    def input(self, value=None, *, trust_step=False):
        until = time.monotonic() + 15
        while self.public.phase != 'protected-input' and time.monotonic() < until:
            time.sleep(0.02)
        need(self.public.phase == 'protected-input')
        u = urlsplit(self.public.url)
        with closing(HTTPConnection(u.hostname, u.port, timeout=8)) as conn:
            if self.cookie is None:
                conn.request('GET', u.path)
                response = conn.getresponse()
                need(response.status == 303)
                self.cookie = response.getheader('Set-Cookie').split(';')[0]
                response.read()
            conn.request('GET', '/', headers={'Cookie': self.cookie})
            response = conn.getresponse()
            need(response.status == 200)
            body = response.read()
            need(b'type="password"' not in body)
            match = re.search(rb'name="claim" value="([A-Za-z0-9_-]+)"', body)
            need(match is not None)
        u = urlsplit(self.secure.origin)
        with closing(
            HTTPSConnection(u.hostname, u.port, context=self.initial_ctx if trust_step else self.client_ctx, timeout=8)
        ) as conn:
            status, headers, _ = self.post(conn, '/pair', {'claim': match.group(1).decode()}, self.public.origin)
            need(status == 303)
            cookie = headers['Set-Cookie'].split(';')[0]
            fields = {'csrf': self.secure.csrf, 'prompt': self.secure.prompt_nonce}
            if trust_step:
                fields['action'] = 'verify'
                path = '/trust-ack'
            else:
                conn.request('GET', '/', headers={'Cookie': cookie})
                response = conn.getresponse()
                need(response.status == 200 and b'Existing Development' in response.read())
                fields['value'] = value
                path = '/submit'
            need(self.post(conn, path, fields, self.secure.origin, cookie)[0] == 303)

    def trust(self, pool):
        now = clock()
        future = pool.submit(self.input, trust_step=True)
        launcher.serve_browser_trust(
            self.public,
            self.secure,
            browser_trust.WindowsTLSReadback(self.secure.origin, self.tls.fingerprint, 'Root', now),
            self.gate.session_nonce,
            deadline=time.monotonic() + 20,
            live=self.gate.require_live,
        )
        future.result(timeout=5)
        self.secure.bind_existing_development_gate(self.gate)


def main():
    repo = Path.cwd().resolve()
    nonce = secrets.token_hex(8)
    project = 'kaori-dev-fresh-vscode-' + nonce
    volume = 'kaori-native-mount-fixture-' + nonce
    authority_volume = project + '-issuer-authority'
    network = project + '_default'
    workspace_image = os.environ.get('KAORI_FIXTURE_WORKSPACE_IMAGE', WORKSPACE)
    operator_image = os.environ.get('KAORI_FIXTURE_OPERATOR_IMAGE', OPERATOR)
    for selected, default in ((workspace_image, WORKSPACE), (operator_image, OPERATOR)):
        need(selected == default or re.fullmatch(r'sha256:[a-f0-9]{64}', selected) is not None)
    image = docker('image', 'inspect', '--format', '{{.Id}}', workspace_image)
    wsl_distro = os.environ.get('WSL_DISTRO_NAME', '')
    mode = daemon_input.transport_mode(wsl_distro)
    docker_context = docker('context', 'show')
    created = []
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
    provider = DisposableNativeProvider(project, network, quorum=True)
    workspace = None
    process = None
    folder = None
    try:
        with tempfile.TemporaryDirectory(prefix='kaori-five-key-stock-fixture-') as temp:
            temp = Path(temp)
            checkout = temp / 'checkout'
            source = fixture_checkout(repo, checkout)
            provider.start()
            s = NativeWitnessScope(**dict(scope(project, source, image), cluster=provider.cluster))
            owner = Ed25519PrivateKey.generate()
            pin = owner.public_key().public_bytes_raw()
            now = clock()
            expires = now + timedelta(minutes=12)
            permit_wire = signed_permit(owner, s, image, provider.image, now)
            permit = issuer.verify_install_permit(permit_wire, pin, project=project, source=source, now=now)
            for v in (volume, authority_volume):
                need(docker('volume', 'create', '--label', LABEL + '=' + nonce, v) == v)
                created.append(v)
            common = ['--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true', '--log-driver', 'none']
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
                image,
                '-B',
                FILE,
                'seed',
                project,
                volume,
                source,
                image,
                s.cluster,
            )
            docker(
                'run',
                '--rm',
                '--network',
                'none',
                *common,
                '--user',
                '0:0',
                '--mount',
                f'type=volume,source={authority_volume},target=/authority,volume-nocopy',
                '--entrypoint',
                'sh',
                image,
                '-ec',
                'chmod 755 /authority; printf "%s\\n" "$1" > /authority/root.pub; chmod 444 /authority/root.pub',
                'fixture',
                pin.hex(),
            )
            workspace = docker(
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
                '--read-only',
                '--user',
                '1000:1000',
                '--mount',
                f'type=bind,source={checkout},target={ROOT},readonly',
                '--mount',
                f'type=volume,source={authority_volume},target=/run/kaori/issuer-authority,readonly,volume-nocopy',
                '--entrypoint',
                'sh',
                image,
                '-ec',
                'sleep 900',
            )
            members = tuple(
                VMwareMember(asset_id=str(UUID(int=i + 1)), address=f'192.168.174.{i + 10}', nic_sha256=f'{i + 1:064x}')
                for i in range(3)
            )
            source_observed = VMwareSource('a' * 64, 'b' * 64, 'c' * 64, members)
            assets = tuple(m.asset_id for m in members)
            deployment = dict(
                deployment_ref=permit.deployment_ref,
                deployment_evidence_ref='b' * 64,
                source_owner_id=12,
                checker_id=13,
                cluster_id=s.cluster,
                expires_at=expires.isoformat(),
            )

            def binding(purpose, asset):
                return LocalSourceBinding(
                    purpose,
                    asset,
                    sha256(asset.encode()).hexdigest(),
                    'd' * 64,
                    resolver_fingerprint='e' * 64 if purpose == 'dns_resolution' else None,
                    principal='fixture' if purpose == 'privileged_identity' else None,
                    uid=1000 if purpose == 'privileged_identity' else None,
                    network_namespace_ref=sha256(('ns' + asset).encode()).hexdigest()
                    if purpose == 'network_path_policy'
                    else None,
                )

            use_browser = os.environ.get('KAORI_FIXTURE_EXISTING_CUSTODY_UI') == '1'
            timed = use_browser and os.environ.get('KAORI_FIXTURE_SPLIT_WINDOW') == '1'
            historical = os.environ.get('KAORI_FIXTURE_HISTORICAL_STOCK') == '1'
            historical_wire = None
            if historical:
                need(timed)
                old_source = run('git', 'rev-parse', 'HEAD^', cwd=checkout)
                old_scope = dict(scope(project, old_source, image), cluster=s.cluster)
                historical_common = dict(scope=old_scope, offer_fingerprint='1'*64, lifecycle_ref='2'*64,
                              packet_fingerprint='3'*64, **{f:False for f in offer.FLAGS})
                claim = canonical(dict(historical_common, schema='kaori.automation.native_five_key_stock_claim.v1',
                                       socket_nonce='4'*32))
                old_lease = canonical(dict(historical_common, schema='kaori.automation.native_five_key_stock_lease.v1',
                                           project=project, owner_pin=pin.hex(), permit_ref='5'*64,
                                           expires_at=(clock()-timedelta(seconds=1)).isoformat()))
                historical_wire = canonical(dict(project=project, claim=claim.hex(), lease=old_lease.hex(),
                                                 pin=pin.hex()))
                seed = (
                    "import json,pathlib,sys,os;v=json.load(sys.stdin);p=pathlib.Path('/fixture')/v['project'];"
                    "s=p/'native-five-key-stock';j=p/'native-five-key-journal';"
                    "s.mkdir(mode=0o700);j.mkdir(mode=0o700);"
                    "[(f.write_bytes(b),f.chmod(0o600)) for f,b in ((s/'claim.json',bytes.fromhex(v['claim'])),"
                    "(s/'lease.json',bytes.fromhex(v['lease'])),(j/'root.pub',v['pin'].encode()+b'\\n'))]"
                )
                seeded = subprocess.run(
                    ['docker','run','--rm','-i','--network','none',*common,
                     '--user','1000:1000','--mount',f'type=volume,source={volume},target=/fixture,volume-nocopy',
                     '--entrypoint','python3',operator_image,'-B','-c',seed],
                    input=historical_wire,capture_output=True,timeout=60)
                need(seeded.returncode==0)
                print('DISPOSABLE_OLD_UNSTARTED_STOCK_SEEDED=PASS',flush=True)
            approval_deadline = None
            legacy_binding = (
                dict(
                    mode=offer.LEGACY_MODE,
                    operator_subject_ref='f' * 64,
                    permit_ref=permit.evidence_ref,
                    subject_approval_ref='e' * 64,
                )
                if use_browser
                else None
            )

            derive_count = 0
            runtime_count = 0

            def derive():
                nonlocal derive_count
                derive_count += 1
                return batch.prepare_current_five_key_offer(
                    scope=s,
                    read_scope=lambda: s,
                    read_source=lambda: source_observed,
                    read_deployment=lambda: deployment,
                    read_deployment_owner=lambda: pin,
                    read_assets=lambda: assets,
                    read_binding=binding,
                    clock=clock,
                    issued_at=now,
                    expires_at=expires,
                    legacy_binding=legacy_binding,
                    approval_expires_at=approval_deadline,
                )

            prepared = derive()
            ref = sha256(prepared.offer_wire).hexdigest()
            decision = dict(
                scope=scope(project, source, image) | {'cluster': s.cluster},
                offer_fingerprint=ref,
                intent_fingerprint=prepared.intent.fingerprint,
                independent_owner_ref=prepared.intent.authority_plan.independent_owner_ref,
                owner_decision='7' * 64,
                checker_decision='8' * 64,
                **{f: False for f in offer.FLAGS},
            )
            packet0 = dict(
                scope=decision['scope'],
                owner=pin.hex(),
                independent='2' * 64,
                members=[dict(asset_id=m.asset_id, address=m.address, nic_sha256=m.nic_sha256) for m in members],
                issued=now.isoformat(),
                expires=expires.isoformat(),
            )
            password = secrets.token_hex(24)
            enroll = subprocess.run(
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
                    '--workdir',
                    str(ROOT),
                    '-e',
                    'APP_ENV=development',
                    '-e',
                    'KAORI_LOCAL_RECOVERY_TARGET=' + project,
                    '-e',
                    'INTEGRATION_OPENBAO_ALLOWED_ORIGINS=https://secret-store:8200',
                    '-e',
                    'INTEGRATION_OPENBAO_CA_BUNDLE=/run/kaori/operator-ca.crt',
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    '-c',
                    CHILD,
                ],
                input=canonical(dict(packet0, mode='enroll-recovery-create', root=provider.root, password=password)),
                capture_output=True,
                timeout=120,
            )
            if enroll.returncode:
                lines = enroll.stderr.decode('utf-8', 'replace').splitlines()
                hint = lines[-1] if lines else 'no diagnostic'
                print(
                    'FIXTURE_ENROLL_REFUSED='
                    + hint.replace(provider.root, '[fixture]').replace(password, '[fixture]')[:180],
                    flush=True,
                )
                raise ValueError('Fixture enrollment refused')
            need(json.loads(enroll.stdout) == {'state': 'enrolled'})
            # Fixture-only override for the disposable state volume. No host
            # lifecycle checks, native reads or private job functions mocked.
            command = """import sys
from scripts.devcontainer import native_five_key_stock_dispatch as dispatch
from scripts.devcontainer import combined_native_setup_operator as operator
def trace(frame,event,arg):
    if event=='exception' and frame.f_code.co_filename.endswith('native_five_key_stock_dispatch.py'):
        print('FIXTURE_STOCK_REFUSAL_LINE='+str(frame.f_lineno),file=sys.stderr,flush=True)
        if frame.f_code.co_name=='qualify_child_config':
            l=frame.f_locals
            expected,actual=l['expected'],{m['Target']:m for m in l['mounts']}
            for key in expected:
                if actual.get(key)!=expected[key]:
                    print('FIXTURE_CONFIG_MOUNT_MISMATCH='+str(list(expected).index(key)),file=sys.stderr,flush=True)
            cfg=l['cfg']
            for label,ok in [('ENTRY',cfg['Entrypoint']==['python']),('CMD',cfg['Cmd']==['-B','-m','scripts.devcontainer.native_five_key_private_job']),('DIR',cfg['WorkingDir']=='/workspace/kaori'),('ENV',dispatch._env_map(cfg['Env'])==l['expected_env'])]:
                print('FIXTURE_CONFIG_'+label+'='+str(ok),file=sys.stderr,flush=True)
    return trace
sys.settrace(trace)
dispatch.VOLUME=sys.argv[2]
operator.main(sys.argv[1])
"""
            process = subprocess.Popen(
                [
                    'docker',
                    'run',
                    '--rm',
                    '-i',
                    '--network',
                    'none',
                    *common,
                    '--read-only',
                    '--user',
                    '1000:1000',
                    '--group-add',
                    str(Path('/var/run/docker.sock').stat().st_gid),
                    '--tmpfs',
                    '/tmp:rw,noexec,nosuid,nodev,size=16m,uid=1000,gid=1000',
                    '--mount',
                    'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
                    '--mount',
                    f'type=bind,source={checkout},target={ROOT},readonly',
                    '--mount',
                    f'type=volume,source={volume},target={STATE},volume-nocopy',
                    '-e',
                    'GIT_OPTIONAL_LOCKS=0',
                    '-e',
                    'KAORI_PORTABLE_PROJECT=' + project,
                    '-e',
                    'KAORI_PORTABLE_SOURCE=' + str(checkout),
                    *(['-e', 'KAORI_PORTABLE_WSL_DISTRO=' + wsl_distro] if wsl_distro else []),
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python3',
                    operator_image,
                    '-B',
                    '-c',
                    command,
                    project,
                    volume,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            frames = stock_host._Frames(process, time.monotonic() + 420)
            if timed:
                # Real wall-clock expiry, not a fake clock or time-skipping production code.
                # Short review cutoff is explicitly part of this disposable offer only.
                from scripts.devcontainer import native_existing_custody_selection as legacy
                now = clock()
                approval_deadline = now + timedelta(seconds=20)
                expires = approval_deadline + timedelta(minutes=30)
                deployment['expires_at'] = expires.isoformat()
                prepared = derive()
                ref = sha256(prepared.offer_wire).hexdigest()
                checker_at = clock()
                actual_deadline = min(expires, checker_at + timedelta(minutes=30))
                decision.update(offer_fingerprint=ref, intent_fingerprint=prepared.intent.fingerprint,
                                independent_owner_ref=prepared.intent.authority_plan.independent_owner_ref,
                                checker_approved_at=checker_at.isoformat(),
                                operation_expires_at=actual_deadline.isoformat())
                selection_wire = legacy.signed_selection(prepared.offer_wire, permit_ref=permit.evidence_ref,
                                                         owner_pin=pin, subject_ref='f'*64,
                                                         now=clock(), sign=owner.sign)
                selection_ref = sha256(selection_wire).hexdigest()
            else:
                actual_deadline = expires
            begin = dict(
                schema='kaori.automation.native_five_key_stock_begin.v1',
                scope=decision['scope'],
                offer_fingerprint=ref,
                permit=permit_wire.hex(),
                expires_at=actual_deadline.isoformat(),
                **({'offer_expires_at': expires.isoformat()} if timed else {}),
            )
            directory = temp / 'host-signer'
            directory.mkdir(mode=0o700)
            (directory / 'root.pub').write_text(pin.hex() + '\n')
            (directory / 'root.pub').chmod(0o600)
            (directory / 'root.key').write_bytes(
                owner.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
                )
            )
            (directory / 'root.key').chmod(0o600)
            def fixture_runtime():
                nonlocal runtime_count
                runtime_count += 1
                return workspace

            fixture_host = SimpleNamespace(pin=pin, permit=permit, directory=directory, runtime=fixture_runtime)
            context = None
            packet = None
            channel = None
            server = None
            future = None
            result_ref = None
            count = 0
            browser = None
            browser_future = None

            def nested(op):
                frames.send({'stock-read': {'op': op, 'lifecycle_ref': context['lifecycle_ref']}})
                value = frames.receive()
                need(set(value) == {'stock-value'})
                return value['stock-value']

            def current_ref():
                value = nested('lifecycle')
                need(value == context['lifecycle_ref'])
                return value

            def current_dispatch():
                return protocol.build_dispatch_packet(derive(), decision, lifecycle_ref=current_ref(), now=clock())

            with ExitStack() as stack, ThreadPoolExecutor(max_workers=2) as pool:
                stack.enter_context(patch.object(issuer, 'read_controller_permit', lambda *a, **k: permit))
                stack.enter_context(patch.object(issuer, 'controller_activation_ready', lambda *a, **k: True))
                operation_lease = None
                if timed:
                    operation_lease = managed.reserve_timed_operation(
                        fixture_host, scope=s, offer_wire=prepared.offer_wire, decision=decision,
                        read_current_review=lambda actual: (prepared.offer_wire, decision) if actual == ref else None,
                        clock=clock)
                    operation_lease.start()
                    time.sleep(max(0, (approval_deadline-clock()).total_seconds()) + 1)
                    need(not offer.decision_open(offer.parse_key_offer(prepared.offer_wire, now=clock()), now=clock()))
                    print('DISPOSABLE_TIMED_APPROVAL_EXPIRED_LEASE_ACTIVE=PASS', flush=True)
                frames.send({'five_key_install': begin})
                while True:
                    row = frames.receive()
                    if future is not None:
                        future.result(timeout=20)
                        future = None
                    if browser_future is not None:
                        browser_future.result(timeout=20)
                        browser_future = None
                    if set(row) == {'result'}:
                        need(
                            row['result']
                            == dict(
                                state='private-recovery-retired',
                                result_fingerprint=result_ref,
                                **{f: False for f in offer.FLAGS},
                            )
                        )
                        break
                    need(set(row) == {'op', 'argument'})
                    op, arg = row['op'], row['argument']
                    # Fixed stage labels only; never emit public frames or credential values.
                    if op in ('five-key-packet', 'five-key-input-ready', 'five-key-native', 'five-key-retired-result'):
                        print('STOCK_FIXTURE_STAGE=' + op, flush=True)
                    if op == 'five-key-packet':
                        context = arg
                        packet = current_dispatch()
                        if use_browser:
                            from scripts.devcontainer import native_existing_custody_selection as legacy

                            if not timed:
                                selection_wire = legacy.signed_selection(
                                    prepared.offer_wire,
                                    permit_ref=permit.evidence_ref,
                                    owner_pin=pin,
                                    subject_ref='f' * 64,
                                    now=clock(),
                                    sign=owner.sign,
                                )
                                selection_ref = sha256(selection_wire).hexdigest()
                            browser = FixtureCustodyBrowser(stack, temp, context, selection_ref, timed=timed)
                            browser.trust(pool)
                            socket_nonce = secrets.token_hex(16)
                            if mode == 'unix-peer':
                                folder = Path('/run/user/1000') / ('kaori-five-key-input-' + socket_nonce)
                                folder.mkdir(mode=0o700)
                                server = stack.enter_context(native.NativeInputServer(folder))

                        def native_read():
                            v = nested('network-authority')
                            return None if v is None else public_wire.qualify_authority_row(v)

                        channel = stack.enter_context(
                            managed.open_managed_five_key_dispatch(
                                fixture_host,
                                packet=packet,
                                scope=s,
                                offer_fingerprint=ref,
                                lifecycle_ref=current_ref(),
                                read_current_dispatch=current_dispatch,
                                read_current_review=lambda actual: (
                                    (prepared.offer_wire, decision) if actual == ref else None
                                ),
                                read_native_authority=native_read,
                                read_lifecycle_ref=current_ref,
                                clock=clock,
                                read_existing_custody_audit=browser.gate.audit_metadata if use_browser else None,
                                expected_legacy_selection_ref=selection_ref if use_browser else None,
                                operation_lease=operation_lease,
                            )
                        )
                        response = packet.hex()
                    elif op == 'five-key-input-ready':
                        if not use_browser:
                            socket_nonce = secrets.token_hex(16)
                            if mode == 'unix-peer':
                                folder = Path('/run/user/1000') / ('kaori-five-key-input-' + socket_nonce)
                                folder.mkdir(mode=0o700)
                                server = stack.enter_context(native.NativeInputServer(folder))
                        response = socket_nonce
                    elif op == 'five-key-native':
                        if arg['op'] == 'credential-request':
                            count += 1
                            request = native._read_request(bytes.fromhex(arg['argument']))
                            qualify_request(
                                request,
                                scope=decision['scope'],
                                offer_fingerprint=ref,
                                lifecycle_ref=context['lifecycle_ref'],
                                sequence=count,
                            )
                            peer = nested('native-peer')

                            need(peer['transport'] == mode)
                            direct_peer = daemon_input.DirectDaemonPeer(
                                peer['container'], peer['image'], peer['nonce'], peer['lifecycle_ref']
                            ) if mode == 'daemon-exec' else None

                            def current_child():
                                actual = json.loads(docker('inspect', '--type', 'container', peer['container']))[0]
                                need(actual['Id'] == peer['container'] and actual['Image'] == peer['image']
                                     and actual['State']['Running'] is True and actual['State']['Pid'] == peer['pid']
                                     and actual['Config']['User'] == '1000:1000'
                                     and actual['Config']['Labels']['org.kaori.native-five-key-private'] == peer['nonce']
                                     and (peer['socket_identity'] is None if direct_peer is not None else
                                          peer['socket_identity'] == list(native._socket_identity(server.path))))

                            def qualify(actual, offered):
                                current_child()
                                need(offered == request and offer._hex(peer['nonce']))
                                if direct_peer is not None:
                                    need(actual == direct_peer)
                                else:
                                    need(actual.uid == 1000 and actual.pid == peer['pid'])

                            input_channel = server if direct_peer is None else daemon_input.DirectDaemonExecInput(
                                context=docker_context, peer=direct_peer, current=current_child,
                                deadline=time.monotonic() + 35,
                            )

                            def auth(r):
                                body = native.server_proof_payload(r, clock())
                                return canonical(
                                    dict(
                                        payload=body,
                                        signature=issuer.sign_with_existing_host_key(
                                            directory, canonical(body), pin
                                        ).hex(),
                                    )
                                )

                            value = (
                                provider.shares[request.ordinal - 1].hex()
                                if request.kind == 'custodian-share'
                                else password
                            )
                            if use_browser:
                                future = pool.submit(
                                    bridge.serve_existing_development_input,
                                    browser.public,
                                    browser.secure,
                                    input_channel,
                                    request,
                                    qualify=qualify,
                                    live=browser.gate.require_live,
                                    deadline=time.monotonic() + 35,
                                    authenticate=auth,
                                    existing_gate=browser.gate,
                                )
                                browser_future = pool.submit(browser.input, value)
                            else:
                                future = pool.submit(
                                    input_channel.serve,
                                    request,
                                    qualify,
                                    lambda _: bytearray(value.encode('ascii')),
                                    authenticate=auth,
                                )
                            response = credential_ready(request)
                        else:
                            response = channel.read_public_frame(arg)
                    elif op == 'five-key-retired-result':
                        decoded = protocol.qualify_dispatch_packet(
                            packet,
                            scope=s,
                            owner_pin=pin,
                            offer_fingerprint=ref,
                            lifecycle_ref=context['lifecycle_ref'],
                            now=clock(),
                        )
                        public_wire.qualify_retired_result(arg, decoded, now=clock())
                        result_ref = sha256(canonical(arg)).hexdigest()
                        response = result_ref
                    else:
                        raise ValueError('Unexpected fixture public frame')
                    frames.send({'value': response})
                need(count == 4 and bool(result_ref))
                if use_browser:
                    need(browser.gate.complete_all)
                    claim = directory / (
                        'native-five-key-host-' + sha256(canonical(decision['scope'])).hexdigest() + '.pending'
                    )
                    need(
                        json.loads(claim.read_bytes())['existing_development_custody']['independent_native_roster']
                        is False
                    )
                    print('DISPOSABLE_EXISTING_CUSTODY_FOUR_INPUTS_AND_AUDIT=PASS', flush=True)
                process.stdin.close()
                need(process.wait(timeout=30) == 0)
                if timed:
                    need(clock() >= approval_deadline and clock() < actual_deadline)
                    print('DISPOSABLE_TIMED_OPERATION_AFTER_APPROVAL_EXPIRY=PASS', flush=True)
                    print(f'DISPOSABLE_TIMED_OPERATION_SECONDS={(clock()-checker_at).total_seconds():.3f}; FULL_SOURCE_READS={derive_count}; RUNTIME_READS={runtime_count}', flush=True)
                    if historical:
                        verify = (
                            "import json,pathlib,sys,hashlib;v=json.load(sys.stdin);p=pathlib.Path('/fixture')/v['project'];"
                            "s=p/'native-five-key-stock';j=p/'native-five-key-journal';"
                            "assert (s/'claim.json').read_bytes()==bytes.fromhex(v['claim']);"
                            "assert (s/'lease.json').read_bytes()==bytes.fromhex(v['lease']);"
                            "assert set(x.name for x in j.iterdir())=={'root.pub'};"
                            "assert (j/'root.pub').read_bytes()==v['pin'].encode()+b'\\n';"
                            "assert (p/sys.argv[1]/'retired.json').is_file()"
                        )
                        new_stock='native-five-key-stock-'+sha256(canonical(decision['scope'])).hexdigest()
                        verified=subprocess.run(
                            ['docker','run','--rm','-i','--network','none',*common,
                             '--read-only','--user','1000:1000','--mount',
                             f'type=volume,source={volume},target=/fixture,readonly,volume-nocopy',
                             '--entrypoint','python3',operator_image,'-B','-c',verify,new_stock],
                            input=historical_wire,capture_output=True,timeout=60)
                        need(verified.returncode==0)
                        print('DISPOSABLE_OLD_JOURNAL_PRESERVED_NEW_SCOPE_RETIRED=PASS',flush=True)
            if use_browser:
                print(
                    'DISPOSABLE_EXISTING_DEVELOPMENT_UI=PASS; real HTTPS client binding, four native socket inputs, legacy audit, retired receipt'
                )
            print(
                'DISPOSABLE_STOCK_FIVE_KEY_FULL=PASS; real outer locks, exact private child, four signed socket inputs, actual TLS quorum, retired public receipt'
            )
    finally:
        if process is not None and process.poll() is None:
            try:
                process.stdin.close()
            except OSError:
                pass
            process.wait(timeout=360)
        if process is not None and process.stderr is not None:
            for line in process.stderr.read().splitlines():
                if re.fullmatch(rb'FIXTURE_STOCK_REFUSAL_LINE=[0-9]+|FIXTURE_CONFIG_MOUNT_MISMATCH=[0-9]+|FIXTURE_CONFIG_(?:ENTRY|CMD|DIR|ENV)=(?:True|False)', line):
                    print(line.decode('ascii'),flush=True)
            process.stderr.close()
        if folder is not None and folder.exists():
            folder.rmdir()
        if workspace is not None:
            need(docker('inspect', '--format', '{{index .Config.Labels "' + LABEL + '"}}', workspace) == nonce)
            need(docker('rm', '-f', workspace) == workspace)
        provider.close()
        for v in reversed(created):
            need(docker('volume', 'inspect', '--format', '{{index .Labels "' + LABEL + '"}}', v) == nonce)
            need(docker('volume', 'rm', v) == v)
        row = json.loads(docker('network', 'inspect', network))[0]
        need(row['Id'] == network_id and row['Labels'][LABEL] == nonce and not row.get('Containers'))
        need(docker('network', 'rm', network) == network)
        print('DISPOSABLE_STOCK_FIVE_KEY_CLEANUP=PASS')


if __name__ == '__main__':
    main()
