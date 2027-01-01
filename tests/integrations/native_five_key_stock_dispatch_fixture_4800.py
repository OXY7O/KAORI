"""Real isolated stock outer operator -> private root child -> TLS quorum.

Only fixture keys, users, state volume and network. Actual Docker peer
credentials and scoped source/permit/locks are checked. No X300 or live host
authority, no fixture credential is printed.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import combined_native_setup_host_job as stock_host
from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_five_key_dispatch as managed
from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_five_key_private_wire as public_wire
from scripts.devcontainer import native_five_key_review as batch
from scripts.devcontainer.combined_linux_native_sources import LocalSourceBinding
from scripts.devcontainer.combined_vmware_network_source import VMwareMember, VMwareSource
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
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


def main():
    repo = Path.cwd().resolve()
    nonce = secrets.token_hex(8)
    project = 'kaori-dev-fresh-vscode-' + nonce
    volume = 'kaori-native-mount-fixture-' + nonce
    authority_volume = project + '-issuer-authority'
    network = project + '_default'
    image = docker('image', 'inspect', '--format', '{{.Id}}', WORKSPACE)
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

            def derive():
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
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python3',
                    OPERATOR,
                    '-B',
                    '-c',
                    command,
                    project,
                    volume,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            frames = stock_host._Frames(process, time.monotonic() + 420)
            begin = dict(
                schema='kaori.automation.native_five_key_stock_begin.v1',
                scope=decision['scope'],
                offer_fingerprint=ref,
                permit=permit_wire.hex(),
                expires_at=expires.isoformat(),
            )
            frames.send({'five_key_install': begin})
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
            fixture_host = SimpleNamespace(pin=pin, permit=permit, directory=directory, runtime=lambda: workspace)
            context = None
            packet = None
            channel = None
            server = None
            future = None
            result_ref = None
            count = 0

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

            with ExitStack() as stack, ThreadPoolExecutor(max_workers=1) as pool:
                stack.enter_context(patch.object(issuer, 'read_controller_permit', lambda *a, **k: permit))
                stack.enter_context(patch.object(issuer, 'controller_activation_ready', lambda *a, **k: True))
                while True:
                    row = frames.receive()
                    if future is not None:
                        future.result(timeout=20)
                        future = None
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
                    if op == 'five-key-packet':
                        context = arg
                        packet = current_dispatch()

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
                            )
                        )
                        response = packet.hex()
                    elif op == 'five-key-input-ready':
                        socket_nonce = secrets.token_hex(16)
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

                            def qualify(actual, offered):
                                need(
                                    actual.uid == 1000
                                    and actual.pid == peer['pid']
                                    and offered == request
                                    and offer._hex(peer['nonce'])
                                    and peer['socket_identity'] == list(native._socket_identity(server.path))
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
                            future = pool.submit(
                                server.serve,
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
                process.stdin.close()
                need(process.wait(timeout=30) == 0)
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
