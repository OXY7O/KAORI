"""Stock native public mount adapter: real isolated portable operator and volume.

The fixture owns disposable Docker resources only. The packet approval is
synthetic (actual independently approved package phases are a separate
fixture). No provider, controller or worker is started or granted authority.
"""

from __future__ import annotations

import fcntl
import os
import re
import runpy
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

ROOT = Path('/workspace/kaori')
STATE = Path('/home/vscode/.kaori-dev/fresh')
FILE = 'tests/integrations/combined_native_setup_host_mount_fixture_4800.py'
WORKSPACE = 'kaori-dev-fresh-vscode-647d23ca3d9118a3-workspace:latest'
OPERATOR = 'kaori-dev-portable-operator:60c771bdc47853ba1a0e950d8f4d1073908a7549'
LABEL = 'org.kaori.fixture.native-setup-host-mount'
PROJECT_RE = r'kaori-dev-fresh-vscode-[a-f0-9]{16}'
VOLUME_RE = r'kaori-native-mount-fixture-[a-f0-9]{16}'


def need(condition):
    if not condition:
        raise RuntimeError('Disposable stock mount fixture refused')


def run(*args, cwd=None, timeout=60):
    return subprocess.check_output(args, cwd=cwd, text=True, timeout=timeout).strip()


def docker(*args, timeout=60):
    return run('docker', *args, timeout=timeout)


def scope(project, source, image):
    return dict(
        project=project,
        cluster='11111111-1111-4111-8111-111111111111',
        source=source,
        image=image,
        connection_id=2,
        source_review_fingerprint='d' * 64,
        ee_digest='sha256:' + 'e' * 64,
    )


def seed(project, volume, source, image, cluster=None):
    need(os.getuid() == 0 and re.fullmatch(PROJECT_RE, project) and re.fullmatch(VOLUME_RE, volume))
    s = scope(project, source, image)
    if cluster is not None:
        s['cluster'] = cluster
    state = Path('/fixture') / project
    state.mkdir(mode=0o700)
    base = state / 'combined-independent-witness'
    base.mkdir(mode=0o700)
    for path, data in (
        (state / 'installed-source', source + '\n'),
        (state / 'cluster-id', s['cluster'] + '\n'),
        (state / 'native-local-recovery-verified', source + ' ' + s['cluster'] + '\n'),
        (state / 'lifecycle.lock', ''),
        (state.parent / 'lifecycle.lock', ''),
    ):
        path.write_text(data, encoding='ascii')
        path.chmod(0o600)
        os.chown(path, 1000, 1000)
    if cluster is not None:
        ca = state / 'public-ca.crt'
        ca.write_bytes(Path('/fixture-ca.crt').read_bytes())
        ca.chmod(0o600)
        os.chown(ca, 1000, 1000)
    binding = state.parent / '.portable-bindings'
    binding.mkdir(mode=0o700)
    exact = binding / project
    exact.write_text(project.rsplit('-', 1)[1] + '0' * 48 + '\n', encoding='ascii')
    exact.chmod(0o600)
    os.chown(exact, 1000, 1000)
    os.chown(binding, 1000, 1000)
    os.chown(base, 1000, 1000)
    os.chown(state, 1000, 1000)
    state.parent.chmod(0o700)
    os.chown(state.parent, 1000, 1000)
    print('NATIVE_PUBLIC_MOUNT_FIXTURE_SCOPE=READY')


def operator(project, volume, source, image, checkout, mode=None):
    need(os.getuid() == 1000 and re.fullmatch(PROJECT_RE, project) and re.fullmatch(VOLUME_RE, volume))
    from scripts.devcontainer import combined_native_setup_host_job as host
    from scripts.devcontainer import combined_native_setup_host_mounts as m
    from scripts.devcontainer import combined_native_setup_launch as launch
    from scripts.devcontainer import portable_docker

    host.VOLUME = m.VOLUME = launch.VOLUME = portable_docker.VOLUME = volume
    state = STATE / project
    for fd, path in ((8, STATE / 'lifecycle.lock'), (9, state / 'lifecycle.lock')):
        handle = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
        if handle != fd:
            os.dup2(handle, fd)
            os.close(handle)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    s = scope(project, source, image)
    now = datetime.now(UTC)
    catalog, pack = b'fixture catalog public only', b'fixture package public only'
    request = dict(
        scope=s,
        phase='publish-package',
        catalog_fingerprint=sha256(catalog).hexdigest(),
        predecessor_fingerprint=None,
        catalog_wire=catalog.hex(),
        predecessor_wire=None,
        issued_at=(now - timedelta(seconds=2)).isoformat(),
        expires_at=(now + timedelta(minutes=10)).isoformat(),
        intent_fingerprint='1' * 64,
        package_fingerprint=sha256(pack).hexdigest(),
        package_wire=pack.hex(),
    )
    approval = {'intent': request['intent_fingerprint']}
    ports = host.ProtectedNativeSetupHostPorts(
        read_scope=lambda: s,
        read_owner_authorities=lambda: None,
        read_native_pin=lambda role: None,
        read_policy_generation=lambda: '2' * 64,
        read_catalog_fingerprint=lambda: request['catalog_fingerprint'],
        read_catalog_approval=lambda: request['catalog_fingerprint'],
        read_intent_approval=lambda: approval['intent'],
        read_package_fingerprint=lambda: request['package_fingerprint'],
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: {},
    )

    def require_refusal(action):
        try:
            action()
        except ValueError:
            return
        raise AssertionError('Fixture unexpectedly accepted')

    # Real host context: existing locks, exact clean Git HEAD, canonical
    # project network and exact workspace Docker image, no fixture override.
    need(host._require_host_context(s, checkout) == state)
    if mode == 'five-key-stock-lifecycle':
        import json

        from scripts.devcontainer.native_five_key_stock_lifecycle import StockFiveKeyLifecycle

        begin = json.loads(Path('/fixture-five-key-begin.json').read_bytes())
        active = StockFiveKeyLifecycle(begin, checkout=checkout, clock=lambda: datetime.now(UTC))
        context = active.presentation()
        need(
            context['project'] == project
            and context['scope'] == s
            and context['offer_fingerprint'] == begin['offer_fingerprint']
        )
        need(context['lifecycle_ref'] == active.current())
        need(context['execution_authorized'] is context['mutation_authorized'] is False)
        from scripts.devcontainer import native_five_key_stock_dispatch as dispatch

        dispatch.VOLUME = volume
        command = dispatch.private_job_command(active, socket_nonce='d' * 32)
        need(command[-3:] == [image, '-B', '-m', 'scripts.devcontainer.native_five_key_private_job'][-3:])
        need(command[command.index('--network') + 1] == project + '_default')
        need('--read-only' in command and '--interactive' in command and '--tty' not in command)
        need(not any('docker.sock' in arg or 'root.key' in arg or 'BAO_TOKEN' in arg for arg in command))
        need(any('native-five-key-journal,target=/run/kaori/five-key-journal' in arg for arg in command))
        need(any('/run/user/1000/kaori-five-key-input-' + 'd' * 32 in arg for arg in command))
        # Concurrent lock acquisition cannot pass while this exact operator holds it.
        separate = os.open(state / 'lifecycle.lock', os.O_RDWR | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(separate, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError('stock lifecycle lock not held')
        finally:
            os.close(separate)
        os.close(9)
        require_refusal(active.current)
        print(
            'STOCK_FIVE_KEY_LIFECYCLE=PASS; actual Docker workspace, verified public permit and both real locks; lost-lock refusal'
        )
        return
    if mode == 'full-artifact-mailbox':
        from scripts.devcontainer import combined_native_review_mailbox as mailbox
        from scripts.devcontainer import native_full_artifact_admission as artifact
        from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
        from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
        from scripts.devcontainer.native_dns_base_context import SCHEMA as BASE_SCHEMA
        from scripts.devcontainer.native_full_artifact_offer_transport import run_stock_offer
        from scripts.devcontainer.native_full_base_context import build_full_base
        from scripts.devcontainer.result_live_launcher import LiveResultDeployment

        mailbox.VOLUME = volume
        expiry = now + timedelta(minutes=5)
        directory = state / 'combined-independent-witness/owner-review-public'
        mailbox.prepare_five_key_review_mailbox(
            scope=s, checkout=checkout, read_scope=lambda: s, clock=lambda: datetime.now(UTC), expires_at=expiry
        )
        status = canonical(
            dict(
                schema='kaori.automation.combined_native_setup_status.v1',
                scope=s,
                intent_fingerprint='1' * 64,
                package_fingerprint='2' * 64,
                installation_fingerprint='3' * 64,
                registry_fingerprint='4' * 64,
                policy_generation='5' * 64,
                registered=sorted(artifact.PURPOSES),
                unavailable=[],
                issued_at=now.isoformat(),
                expires_at=expiry.isoformat(),
                **{flag: False for flag in artifact.FLAGS},
            )
        )
        mailbox._write_public(directory, s, status, 'status.json')
        targets = [
            dict(
                alias='kaori-' + str(n),
                asset_id=f'11111111-1111-4111-8111-{n:012d}',
                role='control_plane' if n == 1 else 'worker',
            )
            for n in (1, 2, 3)
        ]
        members = [
            dict(asset_id=t['asset_id'], role=t['role'], address=f'192.0.2.{idx + 1}', ssh_port=22)
            for idx, t in enumerate(targets)
        ]
        base = dict(
            schema=BASE_SCHEMA,
            scope=s,
            deployment=dict(
                deployment_ref='a' * 64,
                deployment_evidence_ref='b' * 64,
                source_owner_id=12,
                checker_id=13,
                cluster_id=s['cluster'],
                expires_at=expiry.isoformat(),
            ),
            context=dict(
                connection_id=s['connection_id'],
                target_authority_ref='c' * 64,
                host_registry_fingerprint='d' * 64,
                host_access_fingerprint='e' * 64,
                inventory_store_binding='f' * 64,
                members=members,
                pod_cidr='10.244.0.0/16',
                service_cidr='10.96.0.0/12',
                dns_policy_ref=None,
                dns_requirements=[],
            ),
            targets=targets,
            fingerprint='a' * 64,
            expires_at=expiry.isoformat(),
            **{flag: False for flag in artifact.FLAGS},
        )
        full = build_full_base(base, inventory_source_revision='d' * 40)
        plan = CombinedDeploymentPlan(
            LiveResultDeployment(
                project, s['connection_id'], source, 'sha256:' + '7' * 64, '8' * 64, 'sha256:' + '9' * 64
            )
        )
        raw = artifact.build_offer(
            plan=plan, setup_wire=status, base=full, issued_at=now, expires_at=expiry, now=datetime.now(UTC)
        )
        require_refusal(
            lambda: run_stock_offer(
                raw.hex(), checkout=checkout, read_owner=lambda *a: None, clock=lambda: datetime.now(UTC)
            )
        )
        need(not (directory / artifact.FILE).exists())
        result = run_stock_offer(
            raw.hex(), checkout=checkout, read_owner=lambda *a: raw.hex(), clock=lambda: datetime.now(UTC)
        )
        need(result['state'] == 'artifact_review_required' and not result['execution_authorized'])
        need(mailbox._read(directory, artifact.FILE) == raw)
        path = directory / artifact.FILE
        need(path.stat().st_uid == 0 and path.stat().st_mode & 0o777 == 0o444)
        print('FULL_ARTIFACT_PUBLIC_MAILBOX=PASS; real protected stock writer, synthetic artifact plan/status/base')
        return

    if mode == 'full-selection-directories':
        from dataclasses import replace

        from scripts.devcontainer.combined_result_deployment import CombinedDeploymentPlan
        from scripts.devcontainer.native_role_cleanup import require_setup_child_absent
        from scripts.devcontainer.result_live_launcher import LiveResultDeployment

        plan = CombinedDeploymentPlan(
            LiveResultDeployment(
                project, s['connection_id'], s['source'], 'sha256:' + '3' * 64, '4' * 64, 'sha256:' + '5' * 64
            )
        )
        full = dict(request, phase='prepare-full-selection', package_wire=None, deployment_fingerprint=plan.fingerprint)
        selection_ports = replace(ports, read_deployment=lambda: plan.encode())
        base = state / 'combined-independent-witness'
        leaf = base / 'full-selection' / full['intent_fingerprint']
        # This fixture exercises physical directory claims and real locks;
        # signed active package/child phase qualification is separately tested.
        denied = replace(selection_ports, read_deployment=lambda: None)
        require_refusal(
            lambda: m.prepare_approved_full_selection_stock(
                full, checkout=checkout, ports=denied, clock=lambda: datetime.now(UTC)
            )
        )
        need(not leaf.exists())
        gen = '2' * 64
        policy = 'policy/' + gen

        def public(relative, role, read_only):
            return m._mount(s, relative, m.READ_TARGETS[role] + ('' if read_only else '-writer'), readonly=read_only)

        roles = {
            'authority-writer': [public('authority', 'authority', False), public('evidence', 'evidence', True)],
            'evidence-writer': [public('evidence', 'evidence', False)],
            'result-owner': [
                public('authority', 'authority', True),
                public('evidence', 'evidence', True),
                public(policy, 'policy', True),
            ],
            'provider-reader': [
                m._mount(s, 'providers/' + p, '/run/kaori/combined-native-provider-observation/' + p, readonly=True)
                for p in sorted(launch.PURPOSES)
            ],
            'passive-worker': [],
            'policy-writer': [public(policy, 'policy', False)],
            'policy-reader': [public(policy, 'policy', True)],
        }
        roles['coordinator'] = roles['provider-reader'] + roles['result-owner']
        for p in launch.PURPOSES:
            roles['provider-writer:' + p] = [
                m._mount(s, 'providers/' + p, '/run/kaori/combined-native-provider-writer/' + p, readonly=False)
            ]
        # Seed independently qualified synthetic earlier public role topology
        # with the actual stock directory/mount operations. No key or data.
        initial = m.ProtectedNativePublicMounts(
            request, checkout=checkout, ports=ports, clock=lambda: datetime.now(UTC)
        )
        initial.install_public_role_mounts(roles)
        before = {relative: (base / relative).stat().st_ino for relative in m.public_role_leaves(s, roles)}
        calls = []
        original = host.launch_native_setup_phase

        def synthetic_child(request, *, checkout, ports):
            phase = request['phase']
            calls.append(phase)
            host.require_current_context(request, ports)
            if phase == 'read-package':
                return dict(
                    state='package_recorded',
                    registered_count=4,
                    unavailable_count=0,
                    roles=roles,
                    execution_authorized=False,
                    mutation_authorized=False,
                    full_preflight_verified=False,
                )
            host.require_full_deployment(request, ports)
            need(ports.read_role_mounts() == roles)
            return dict(
                state={
                    'prepare-full-selection': 'selection_prepared',
                    'publish-full-selection': 'published',
                    'read-full-selection': 'selection_recorded',
                }[phase],
                registered_count=4,
                unavailable_count=0,
                selection_fingerprint='6' * 64,
                execution_authorized=False,
                mutation_authorized=False,
                full_preflight_verified=False,
            )

        try:
            host.launch_native_setup_phase = synthetic_child
            actual = m.read_existing_full_role_mounts_stock(
                dict(full, phase='read-full-attachment', policy_generation=gen),
                checkout=checkout,
                ports=selection_ports,
                clock=lambda: datetime.now(UTC),
            )
            need(actual() == roles and all((base / relative).stat().st_ino == ino for relative, ino in before.items()))
            print('NATIVE_EXISTING_FULL_ROLE_MOUNTS=PASS; actual 4-provider fixed topology; no directory recreation')
            result = m.prepare_approved_full_selection_stock(
                full,
                checkout=checkout,
                ports=replace(selection_ports, read_role_mounts=actual),
                clock=lambda: datetime.now(UTC),
            )
        finally:
            host.launch_native_setup_phase = original
        info = leaf.stat()
        need(
            result['state'] == 'selection_recorded'
            and not result['full_preflight_verified']
            and info.st_uid == info.st_gid == 0
            and info.st_mode & 0o777 == 0o755
            and not list(leaf.iterdir())
            and calls == ['read-package', 'prepare-full-selection', 'publish-full-selection', 'read-full-selection']
        )
        print(
            'NATIVE_FULL_SELECTION_DIRECTORY=PASS; real root-owned narrow mount, exact protected host locks; synthetic phase results'
        )
        child_nonce = secrets.token_hex(16)
        child_name = 'kaori-native-source-setup-' + child_nonce
        child = docker(
            'run',
            '-d',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--label',
            host.LABEL + '=' + child_nonce,
            '--name',
            child_name,
            '--entrypoint',
            'sh',
            image,
            '-ec',
            'sleep 120',
        )
        need(re.fullmatch(r'[a-f0-9]{64}', child) is not None)
        require_refusal(lambda: require_setup_child_absent(nonce=child_nonce, image=image))
        require_setup_child_absent(nonce=child_nonce, image=image)
        print('NATIVE_SETUP_DAEMON_CESSATION=PASS; exact residual refused and removed')
        return
    if mode == 'source-generation':
        from dataclasses import replace

        generation = dict(
            request, phase='prepare-package', intent_fingerprint=None, package_fingerprint=None, package_wire=None
        )
        allowed = [None]
        generation_ports = replace(ports, read_catalog_approval=lambda: allowed[0])

        def prepare_generation():
            return m.prepare_source_generation_directories_stock(
                generation, checkout=checkout, ports=generation_ports, clock=lambda: datetime.now(UTC)
            )

        require_refusal(prepare_generation)
        need(not (state / 'combined-independent-witness/source-identity').exists())
        allowed[0] = generation['catalog_fingerprint']
        result = prepare_generation()
        leaves = m.source_generation_leaves(generation)
        need(result['leaf_count'] == len(leaves) == 6)
        before = {}
        for relative in leaves:
            path = state / 'combined-independent-witness' / relative
            info = path.stat()
            need(info.st_uid == 0 and info.st_mode & 0o777 == 0o755 and not list(path.iterdir()))
            before[relative] = (info.st_dev, info.st_ino)
        need(prepare_generation() == result)
        need(
            all(
                (path.stat().st_dev, path.stat().st_ino) == before[relative]
                for relative in leaves
                for path in [state / 'combined-independent-witness' / relative]
            )
        )
        print(
            'NATIVE_SOURCE_GENERATION_DIRECTORIES=PASS; six real isolated public leaves, no activation or receipts, exact reuse'
        )
        return
    # Existing Development recovery may have no combined witness directory yet.
    # The pre-key review creates only the canonical public mailbox, never keys.
    from scripts.devcontainer import combined_native_review_mailbox as prekey_mailbox

    prekey_mailbox.VOLUME = volume
    base = state / 'combined-independent-witness'
    base.rmdir()
    kwargs = dict(scope=s, checkout=checkout, read_scope=lambda: s, clock=lambda: datetime.now(UTC))
    require_refusal(lambda: prekey_mailbox.prepare_five_key_review_mailbox(**kwargs, expires_at=now))
    need(not os.path.lexists(base))
    require_refusal(
        lambda: prekey_mailbox.prepare_five_key_review_mailbox(
            **dict(kwargs, read_scope=lambda: dict(s, connection_id=3)), expires_at=now + timedelta(minutes=10)
        )
    )
    need(not os.path.lexists(base))
    base.symlink_to(state, target_is_directory=True)
    require_refusal(
        lambda: prekey_mailbox.prepare_five_key_review_mailbox(**kwargs, expires_at=now + timedelta(minutes=10))
    )
    need(base.is_symlink())
    base.unlink()
    prekey = prekey_mailbox.prepare_five_key_review_mailbox(**kwargs, expires_at=now + timedelta(minutes=10))
    need(prekey == {'state': 'mailbox_prepared', 'execution_authorized': False, 'mutation_authorized': False})
    public = base / 'owner-review-public'
    need(base.stat().st_uid == base.stat().st_gid == 1000 and base.stat().st_mode & 0o777 == 0o700)
    need(public.stat().st_uid == public.stat().st_gid == 0 and public.stat().st_mode & 0o777 == 0o755)
    need(list(base.iterdir()) == [public] and not list(public.iterdir()))
    before = (public.stat().st_dev, public.stat().st_ino)
    need(prekey_mailbox.prepare_five_key_review_mailbox(**kwargs, expires_at=now + timedelta(minutes=10)) == prekey)
    need((public.stat().st_dev, public.stat().st_ino) == before)
    print('NATIVE_PREKEY_MAILBOX_EMPTY_PARENT=PASS; exact current scope, no key/claim, existing root reused')
    adapter = m.ProtectedNativePublicMounts(request, checkout=checkout, ports=ports, clock=lambda: datetime.now(UTC))
    writer = launch.validate_native_setup_request(request)[-1]
    status = launch.validate_native_setup_request(dict(request, phase='publish-status', package_wire=None))[-1]
    approval['intent'] = None
    require_refusal(lambda: adapter.prepare_public_directories((writer, status)))
    need(not (state / 'combined-independent-witness/installation').exists())
    approval['intent'] = request['intent_fingerprint']
    adapter.prepare_public_directories((writer, status))
    print('NATIVE_PUBLIC_GENERATION_DIRECTORIES=PASS; narrow root claims, actual exact volume leaves')

    # Independent fixture expected topology; actual native package roles
    # remain separately verified in stock enrollment fixture.
    def mount(relative, target, ro=True):
        return (
            f'type=volume,source={volume},volume-subpath={project}/combined-independent-witness/{relative},volume-nocopy,target={target}'
            + (',readonly' if ro else '')
        )

    authority = '/run/kaori/combined-independent-witness-authority'
    evidence = '/run/kaori/combined-independent-witness-evidence'
    policy = '/run/kaori/combined-provider-dns-policy'
    purposes = ('dns_resolution', 'independent_clock_reference', 'network_path_policy', 'privileged_identity')
    pr = [mount('providers/' + p, '/run/kaori/combined-native-provider-observation/' + p) for p in purposes]
    result = [mount('authority', authority), mount('evidence', evidence), mount('policy/' + '2' * 64, policy)]
    roles = {
        'authority-writer': [mount('authority', authority + '-writer', False), mount('evidence', evidence)],
        'evidence-writer': [mount('evidence', evidence + '-writer', False)],
        'result-owner': result,
        'provider-reader': pr,
        'passive-worker': [],
        'coordinator': pr + result,
        'policy-writer': [mount('policy/' + '2' * 64, policy + '-writer', False)],
        'policy-reader': [mount('policy/' + '2' * 64, policy)],
        **{
            'provider-writer:' + p: [mount('providers/' + p, '/run/kaori/combined-native-provider-writer/' + p, False)]
            for p in purposes[:2]
        },
    }
    adapter.install_public_role_mounts(roles)
    need(adapter.read_role_mounts() == roles)
    approval['intent'] = None
    require_refusal(adapter.read_role_mounts)
    approval['intent'] = request['intent_fingerprint']
    need(adapter.read_role_mounts() == roles)
    print('NATIVE_PUBLIC_ROLE_MOUNTS=PASS; actual transient root/read-only role mounts, 10 roles; no role execution')
    # Do not repair a previously interrupted operator-owned leaf.
    other = dict(request, intent_fingerprint='3' * 64)
    approval['intent'] = other['intent_fingerprint']
    interrupted = state / 'combined-independent-witness/installation' / other['intent_fingerprint']
    interrupted.mkdir(mode=0o755)
    interrupted.chmod(0o755)
    other_adapter = m.ProtectedNativePublicMounts(
        other, checkout=checkout, ports=ports, clock=lambda: datetime.now(UTC)
    )
    other_w = launch.validate_native_setup_request(other)[-1]
    other_s = launch.validate_native_setup_request(dict(other, phase='publish-status', package_wire=None))[-1]
    require_refusal(lambda: other_adapter.prepare_public_directories((other_w, other_s)))
    need(interrupted.lstat().st_uid == 1000)
    print('NATIVE_PUBLIC_INTERRUPTED_CLAIM=REFUSED; preserved unchanged')

    # A synthetic independently derived review is published only as
    # root-owned stable public metadata. No provider, signer or grant.
    from scripts.devcontainer import combined_native_review_mailbox as mailbox
    from scripts.devcontainer import combined_native_review_offer as offer
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

    mailbox.VOLUME = volume
    prepared = dict(
        request, phase='prepare-package', intent_fingerprint=None, package_fingerprint=None, package_wire=None
    )
    intent = canonical(
        dict(
            schema=offer.INTENT_SCHEMA,
            scope=s,
            source_catalog_fingerprint=request['catalog_fingerprint'],
            issued_at=request['issued_at'],
            expires_at=request['expires_at'],
            execution_authorized=False,
            mutation_authorized=False,
            sources={
                p: (
                    {
                        'state': 'registered',
                        'public_key': '6' * 64,
                        'provider_authority_ref': '7' * 64,
                        'source_fingerprint': '8' * 64,
                    }
                    if p == 'independent_clock_reference'
                    else {'state': 'unavailable'}
                )
                for p in offer.PURPOSES
            },
        )
    )
    result = dict(
        state='approval_required',
        intent_wire=intent.hex(),
        intent_fingerprint=sha256(intent).hexdigest(),
        registered_count=1,
        unavailable_count=3,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    deployment = dict(
        deployment_ref='9' * 64,
        deployment_evidence_ref='a' * 64,
        source_owner_id=17,
        checker_id=18,
        cluster_id=s['cluster'],
        expires_at=(now + timedelta(minutes=12)).isoformat(),
    )
    # The actual existing root-owned mailbox is prepared before any short-lived key offer.
    prekey = mailbox.prepare_five_key_review_mailbox(
        scope=s,
        checkout=checkout,
        read_scope=lambda: s,
        clock=lambda: datetime.now(UTC),
        expires_at=now + timedelta(minutes=10),
    )
    need(prekey['state'] == 'mailbox_prepared' and prekey['execution_authorized'] is False)
    first = mailbox.publish_current_review(
        prepared,
        result,
        checkout=checkout,
        ports=ports,
        read_deployment=lambda: deployment,
        clock=lambda: datetime.now(UTC),
    )
    need(
        mailbox.publish_current_review(
            prepared,
            result,
            checkout=checkout,
            ports=ports,
            read_deployment=lambda: deployment,
            clock=lambda: datetime.now(UTC),
        )
        == first
    )
    deployment['deployment_evidence_ref'] = 'b' * 64
    current = mailbox.publish_current_review(
        prepared,
        result,
        checkout=checkout,
        ports=ports,
        read_deployment=lambda: deployment,
        clock=lambda: datetime.now(UTC),
    )
    need(current != first)
    display = portable_docker.qualified_native_owner_review_editor_projection(project, checkout)
    need(
        display['image'] == image
        and display['mount']['read_only'] is True
        and display['mount']['volume']['subpath'] == project + '/' + offer.RELATIVE
    )
    need(not (state / 'combined-independent-witness/source-active-selection').exists())
    print('NATIVE_OWNER_REVIEW_MAILBOX=PASS; exact stable public offer, receipt replacement, no activation')
    from uuid import UUID

    from scripts.devcontainer import native_five_key_offer as key_offer

    assets = [str(UUID(int=i + 1)) for i in range(3)]
    independent = key_offer.independent_owner_ref(s, deployment)
    # The private intent is produced in the App-capable qualified owner
    # worker. This fixture exercises the actual stdlib operator projection.
    key_intent = canonical(
        dict(
            schema='kaori.automation.native_five_key_intent.v1',
            authority_plan_fingerprint='1' * 64,
            scope=s,
            independent_owner_ref=independent,
            network_source_fingerprint='2' * 64,
            assets=assets,
            bindings=[
                dict(purpose=p, asset=a, binding=dict(asset_id=a, purpose=p))
                for p in key_offer.KEYS[1:]
                for a in (['reference'] if p == 'independent_clock_reference' else assets)
            ],
            source_fingerprints={p: sha256(p.encode()).hexdigest() for p in key_offer.KEYS[1:]},
            keys=list(key_offer.KEYS),
            issued_at=now.isoformat(),
            expires_at=(now + timedelta(minutes=10)).isoformat(),
            **{f: False for f in key_offer.FLAGS},
        )
    )
    from scripts.devcontainer import native_five_key_mailbox_transport as prekey_transport

    packet = dict(
        operation='publish-five-key-review',
        scope=s,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=10)).isoformat(),
        intent_wire=key_intent.hex(),
    )

    def read_owner(op, arg):
        need(arg is None)
        return {'scope': s, 'deployment': deployment, 'key-intent': key_intent.hex()}[op]

    require_refusal(
        lambda: prekey_transport.run_mailbox_request(
            dict(packet, operation='create-keys'),
            checkout=checkout,
            read_owner=read_owner,
            clock=lambda: datetime.now(UTC),
        )
    )
    require_refusal(
        lambda: prekey_transport.run_mailbox_request(
            packet,
            checkout=checkout,
            read_owner=lambda op, arg: '00' if op == 'key-intent' else read_owner(op, arg),
            clock=lambda: datetime.now(UTC),
        )
    )
    need(not (state / offer.RELATIVE / key_offer.FILE).exists())
    result = prekey_transport.run_mailbox_request(
        packet, checkout=checkout, read_owner=read_owner, clock=lambda: datetime.now(UTC)
    )
    need(result['state'] == 'approval_required' and all(result[f] is False for f in key_offer.FLAGS))
    key_ref = result['offer_fingerprint']
    key_data = key_offer.parse_key_offer((state / offer.RELATIVE / key_offer.FILE).read_bytes(), now=datetime.now(UTC))
    need(key_data['intent_fingerprint'] == sha256(key_intent).hexdigest() and len(key_data['keys']) == 5)
    need(key_ref == sha256((state / offer.RELATIVE / key_offer.FILE).read_bytes()).hexdigest())
    print('NATIVE_FIVE_KEY_MAILBOX=PASS; protected public offer only, no native keys')

    from scripts.devcontainer import native_existing_custody_selection as legacy

    legacy_binding = dict(
        mode=key_offer.LEGACY_MODE, operator_subject_ref='b' * 64, permit_ref='f' * 64, subject_approval_ref='c' * 64
    )
    key_wire = key_offer.build_key_offer_from_intent_wire(
        key_intent, deployment, now=datetime.now(UTC), legacy_binding=legacy_binding
    )
    selected = legacy.payload(
        key_wire, permit_ref='f' * 64, owner_pin=bytes.fromhex('a' * 64), subject_ref='b' * 64, now=datetime.now(UTC)
    )
    # The stock operator is intentionally stdlib-only. This is a synthetic
    # display-only envelope, not a cryptographic approval; the App and native
    # host exact signed-selection tests independently reject false signatures.
    legacy_wire = canonical(
        dict(schema=legacy.SCHEMA, payload=selected, signature='0' * 128, **{flag: False for flag in key_offer.FLAGS})
    )
    legacy_packet = dict(
        packet,
        operation=prekey_transport.PUBLISH_LEGACY,
        legacy_selection_wire=legacy_wire.hex(),
        legacy_binding=legacy_binding,
    )

    def legacy_reader(op, arg):
        return legacy_wire.hex() if op == 'legacy-selection' else read_owner(op, arg)

    legacy_result = prekey_transport.run_mailbox_request(
        legacy_packet, checkout=checkout, read_owner=legacy_reader, clock=lambda: datetime.now(UTC)
    )
    need(legacy_result['legacy_selection_ref'] == sha256(legacy_wire).hexdigest())
    need((state / offer.RELATIVE / legacy.FILE).read_bytes() == legacy_wire)
    need((state / offer.RELATIVE / key_offer.FILE).read_bytes() == key_wire)
    print('NATIVE_EXISTING_CUSTODY_MAILBOX=PASS; fixed explicit selection, read-only public display only')

    # Synthetic independent active selection: actual native signed activation
    # was qualified in the separate TLS OpenBao stock fixture. This isolates
    # the stable display-copy behavior and actual mount/reader.
    approval['intent'] = request['intent_fingerprint']
    active_parent = state / 'combined-independent-witness/source-active-selection'
    active_parent.mkdir(mode=0o700)
    reference = sha256(canonical(s)).hexdigest()
    active = active_parent / reference
    active.mkdir(mode=0o755)
    active.chmod(0o755)
    status_body = dict(
        schema='kaori.automation.combined_native_setup_status.v1',
        scope=s,
        intent_fingerprint=request['intent_fingerprint'],
        package_fingerprint=request['package_fingerprint'],
        installation_fingerprint='4' * 64,
        registry_fingerprint='5' * 64,
        policy_generation=None,
        registered=['independent_clock_reference'],
        unavailable=['dns_resolution', 'network_path_policy', 'privileged_identity'],
        issued_at=request['issued_at'],
        expires_at=request['expires_at'],
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    status_wire = canonical(status_body)
    selected = dict(
        schema='kaori.automation.native_source_active_selection.v1',
        scope=s,
        catalog_fingerprint=request['catalog_fingerprint'],
        predecessor_fingerprint=None,
        job_fingerprint=sha256(
            canonical(
                dict(
                    schema='kaori.automation.native_source_owner_renewal_job.v1',
                    operation='initial_enrollment',
                    scope=s,
                    catalog_fingerprint=request['catalog_fingerprint'],
                )
            )
        ).hexdigest(),
        intent_fingerprint=request['intent_fingerprint'],
        package_fingerprint=request['package_fingerprint'],
        status_fingerprint=sha256(status_wire).hexdigest(),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    seed_code = """
import os,sys
from pathlib import Path
active=Path('/fixture-active'); status=Path('/fixture-status')
assert os.geteuid()==0 and not list(active.iterdir()) and not list(status.iterdir())
os.chown(active,0,0)
for p,raw in ((active/'active.json',sys.argv[1]),(active/('record-'+sys.argv[3]+'.json'),sys.argv[1]),(status/'status.json',sys.argv[2])):
    p.write_bytes(bytes.fromhex(raw)); p.chmod(0o444)
"""
    docker(
        'run',
        '--rm',
        '--network',
        'none',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--cap-add',
        'CHOWN',
        '--security-opt',
        'no-new-privileges:true',
        '--user',
        '0:0',
        '--mount',
        f'type=volume,source={volume},volume-subpath={project}/combined-independent-witness/source-active-selection/{reference},target=/fixture-active,volume-nocopy',
        '--mount',
        f'type=volume,source={volume},volume-subpath={project}/combined-independent-witness/setup-status/{request["intent_fingerprint"]},target=/fixture-status,volume-nocopy',
        '--entrypoint',
        'python',
        image,
        '-B',
        '-c',
        seed_code,
        canonical(selected).hex(),
        status_wire.hex(),
        request['catalog_fingerprint'],
    )
    installed = dict(
        state='setup_required',
        registered_count=1,
        unavailable_count=3,
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    digest = mailbox.publish_current_setup_status(
        request, installed, checkout=checkout, ports=ports, clock=lambda: datetime.now(UTC)
    )
    need(digest == selected['status_fingerprint'])
    print('NATIVE_OWNER_SETUP_STATUS_MIRROR=PASS; independently selected synthetic immutable status mirrored')


def web_review(project, volume):
    need(os.getuid() == 1000 and re.fullmatch(PROJECT_RE, project) and re.fullmatch(VOLUME_RE, volume))
    from app.infrastructure_automation import managed_native_setup_review as review
    from scripts.devcontainer import combined_native_review_offer as offer

    review.VOLUME = volume
    raw = review.read_current_offer(now=datetime.now(UTC))
    data = offer.parse_review_offer(raw, now=datetime.now(UTC))
    need(
        data['scope']['project'] == project
        and data['deployment_evidence_ref'] == 'b' * 64
        and data['registered'] == ['independent_clock_reference']
    )
    need(data['execution_authorized'] is False and not Path('/var/run/docker.sock').exists())
    from app.infrastructure_automation import remote_combined_setup_status as setup

    review._application_source = lambda: data['scope']['source']  # fixture-only Git source correlation
    display = setup.parse_setup_status(setup.read_current_setup_record())
    need(
        display['scope'] == data['scope']
        and display['registered'] == ['independent_clock_reference']
        and display['execution_authorized'] is False
        and display['full_preflight_verified'] is False
    )
    from app.infrastructure_automation import managed_native_key_review as key_review
    from scripts.devcontainer import native_five_key_offer as key_offer

    key_data = key_offer.parse_key_offer(key_review.read_current_offer(now=datetime.now(UTC)), now=datetime.now(UTC))
    need(key_data['scope'] == data['scope'] and len(key_data['keys']) == 5 and not key_data['execution_authorized'])
    print('NATIVE_OWNER_REVIEW_WEB=PASS; actual nonroot stable read-only review and setup status mailbox')
    print('NATIVE_FIVE_KEY_WEB_MAILBOX=PASS; actual root-owned read-only offer')


def stock_outer_refusal(repo, checkout, project, volume, source, image, nonce):
    # Test the actual stock shell action and outer public RPC on an existing
    # isolated target intentionally lacking prior/technical custody.
    from scripts.devcontainer import combined_native_setup_host_job as h
    from scripts.devcontainer import combined_native_setup_owner_transport as transport

    identity = nonce + '0' * 48
    s = scope(project, source, image)
    now = datetime.now(UTC)
    catalog = b'fixture public catalog review only'
    request = dict(
        scope=s,
        phase='prepare-package',
        catalog_fingerprint=sha256(catalog).hexdigest(),
        predecessor_fingerprint=None,
        catalog_wire=catalog.hex(),
        predecessor_wire=None,
        issued_at=(now - timedelta(seconds=2)).isoformat(),
        expires_at=(now + timedelta(minutes=2)).isoformat(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    ports = h.ProtectedNativeSetupHostPorts(
        read_scope=lambda: s,
        read_owner_authorities=lambda: (_ for _ in ()).throw(AssertionError('unexpected owner access')),
        read_native_pin=lambda _: (_ for _ in ()).throw(AssertionError('unexpected native pin')),
        read_policy_generation=lambda: None,
        read_catalog_fingerprint=lambda: request['catalog_fingerprint'],
        read_catalog_approval=lambda: request['catalog_fingerprint'],
        read_intent_approval=lambda: None,
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: (_ for _ in ()).throw(AssertionError('unexpected role read')),
    )
    portable = runpy.run_path(str(repo / '.devcontainer/initialize-portable.py'))
    factory = portable['operator_args']
    factory.__globals__['ROOT'] = checkout
    factory.__globals__['STATE_VOLUME'] = volume
    operator_image = docker('image', 'inspect', '--format', '{{.Id}}', OPERATOR)
    command = factory('/var/run/docker.sock', identity, operator_image, 'native-source-owner-setup')
    index = command.index(operator_image)
    # The cached disposable operator predates this source change; use the
    # exact candidate entrypoint from the clean fixture checkout.
    command[index:index] = ['--entrypoint', 'bash', '--label', LABEL + '=' + nonce, '--log-driver', 'none']
    index = command.index(operator_image)
    command.insert(index + 1, '/workspace/kaori/.devcontainer/portable-operator.sh')
    name = 'kaori-portable-operator-' + nonce
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(['docker', *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        reads = []
        try:
            frames = h._Frames(proc, time.monotonic() + 90)
            frames.send(request)
            while True:
                try:
                    row = frames.receive()
                except ValueError:
                    break
                need('result' not in row)
                op, _ = transport.qualify_owner_read(row)
                reads.append(op)
                frames.send({'value': transport.owner_readback(request, ports, row, clock=lambda: datetime.now(UTC))})
            need(proc.wait(timeout=10) != 0)
            err.seek(0)
            diagnostic = err.read().decode('utf-8', 'replace')
            need('PORTABLE_CHECKOUT_BIND=PASS' in diagnostic and 'ABORT: protected native setup refused' in diagnostic)
            need({'scope', 'catalog_fingerprint', 'catalog_approval'} <= set(reads))
            print(
                'NATIVE_OWNER_OPERATOR_PIPE=PASS; actual canonical stock entrypoint and public RPC; missing custody refused'
            )
        finally:
            if proc.poll() is None:
                if proc.stdin is not None:
                    proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    check = docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', name)
                    need(check == nonce)
                    docker('rm', '-f', name)
                    proc.wait(timeout=10)
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
            if proc.stdout is not None:
                proc.stdout.close()


def stock_metadata_preparation(repo, checkout, project, volume, source, image, nonce):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from scripts.devcontainer import combined_native_setup_host_job as h
    from scripts.devcontainer import combined_native_setup_owner_transport as transport
    from scripts.devcontainer import managed_native_owner_registration as registration
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

    identity = nonce + '0' * 48
    s = scope(project, source, image)
    now = datetime.now(UTC)
    owner = Ed25519PrivateKey.generate()
    source_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw().hex()
    purpose = 'independent_clock_reference'
    sources = {p: {'state': 'unavailable'} for p in registration.PURPOSES}
    sources[purpose] = dict(
        state='registered',
        public_key=source_key,
        authority_ref=registration.provider_reference(s, purpose),
        source_fingerprint=sha256(b'synthetic approved source selection').hexdigest(),
    )
    payload = dict(
        schema='kaori.automation.combined_native_source_catalog.v1',
        scope=s,
        sources=sources,
        issued_at=(now - timedelta(seconds=2)).isoformat(),
        expires_at=(now + timedelta(minutes=5)).isoformat(),
        execution_authorized=False,
        mutation_authorized=False,
    )
    wire = canonical(dict(payload=payload, signature=owner.sign(canonical(payload)).hex()))
    request = dict(
        scope=s,
        phase='prepare-package',
        catalog_fingerprint=sha256(wire).hexdigest(),
        predecessor_fingerprint=None,
        catalog_wire=wire.hex(),
        predecessor_wire=None,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=4)).isoformat(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    ports = h.ProtectedNativeSetupHostPorts(
        read_scope=lambda: s,
        read_owner_authorities=lambda: (owner.public_key().public_bytes_raw(), ()),
        read_native_pin=lambda _: (_ for _ in ()).throw(AssertionError('no native role access')),
        read_policy_generation=lambda: None,
        read_catalog_fingerprint=lambda: request['catalog_fingerprint'],
        read_catalog_approval=lambda: request['catalog_fingerprint'],
        read_intent_approval=lambda: None,
        read_package_fingerprint=lambda: None,
        read_renewal_approval=lambda: None,
        read_role_mounts=lambda: (_ for _ in ()).throw(AssertionError('no role mounts')),
    )
    portable = runpy.run_path(str(repo / '.devcontainer/initialize-portable.py'))
    factory = portable['operator_args']
    factory.__globals__['ROOT'] = checkout
    factory.__globals__['STATE_VOLUME'] = volume
    operator_image = docker('image', 'inspect', '--format', '{{.Id}}', OPERATOR)
    name = 'kaori-portable-operator-' + nonce

    def invoke(p, expect):
        command = factory('/var/run/docker.sock', identity, operator_image, 'native-source-owner-setup')
        index = command.index(operator_image)
        command[index:index] = ['--entrypoint', 'bash', '--label', LABEL + '=' + nonce, '--log-driver', 'none']
        index = command.index(operator_image)
        command.insert(index + 1, '/workspace/kaori/.devcontainer/portable-operator.sh')
        reads = []
        result = None
        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(['docker', *command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
            try:
                frames = h._Frames(proc, time.monotonic() + 90)
                frames.send({'request': request, 'metadata_purpose': p})
                while True:
                    try:
                        row = frames.receive()
                    except ValueError:
                        break
                    if set(row) == {'result'}:
                        result = transport.qualify_metadata_workload_result(row['result'])
                        break
                    op, arg = transport.qualify_owner_read(row)
                    need(op in ('scope', 'owner', 'catalog_fingerprint', 'catalog_approval') and arg is None)
                    reads.append(op)
                    frames.send(
                        {'value': transport.owner_readback(request, ports, row, clock=lambda: datetime.now(UTC))}
                    )
                proc.stdin.close()
                code = proc.wait(timeout=20)
                err.seek(0)
                diagnostic = err.read().decode('utf-8', 'replace')
                need('PORTABLE_CHECKOUT_BIND=PASS' in diagnostic)
                if expect:
                    need(
                        code == 0
                        and result is not None
                        and {'scope', 'owner', 'catalog_fingerprint', 'catalog_approval'} <= set(reads)
                    )
                else:
                    need(code != 0 and result is None and 'ABORT: protected native setup refused' in diagnostic)
                return result
            finally:
                if proc.poll() is None:
                    if proc.stdin is not None and not proc.stdin.closed:
                        proc.stdin.close()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        need(docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', name) == nonce)
                        docker('rm', '-f', name)
                        proc.wait(timeout=10)
                if proc.stdin is not None and not proc.stdin.closed:
                    proc.stdin.close()
                if proc.stdout is not None:
                    proc.stdout.close()

    first = invoke(purpose, True)
    need(invoke(purpose, True) == first)
    need(invoke('dns_resolution', False) is None)
    # The only credential file remains in its isolated purpose directory.
    # A separate networkless probe exports only the derived public fingerprint.
    probe = """import os,stat,subprocess,hashlib,pathlib
path=pathlib.Path('/fixture-role/identity.pem')
assert set(p.name for p in path.parent.iterdir())=={'identity.pem','identity.pub','pending','verified'}
assert path.stat().st_uid==1000 and stat.S_IMODE(path.stat().st_mode)==0o600 and os.statvfs(path).f_flag & os.ST_RDONLY
assert not pathlib.Path('/var/run/docker.sock').exists()
public=subprocess.check_output(['openssl','pkey','-in',str(path),'-pubout','-outform','DER'],stderr=subprocess.DEVNULL)
print(hashlib.sha256(public).hexdigest())"""
    result = docker(
        'run',
        '--rm',
        '--network',
        'none',
        '--user',
        '1000:1000',
        '--read-only',
        '--cap-drop',
        'ALL',
        '--security-opt',
        'no-new-privileges:true',
        '--mount',
        f'type=volume,source={volume},volume-subpath={project}/combined-independent-witness/provider-metadata/{purpose},target=/fixture-role,readonly,volume-nocopy',
        '--entrypoint',
        'python',
        image,
        '-B',
        '-c',
        probe,
    )
    need(result == first['workload_public_sha256'])
    print(
        'NATIVE_METADATA_STOCK_WORKLOAD=PASS; exact signed synthetic catalog; real canonical isolated RSA workload, reuse, unavailable refused'
    )


def host_fixture(
    *,
    metadata_only=False,
    generation_only=False,
    key_mailbox_only=False,
    five_key_stock_only=False,
    full_selection_only=False,
    artifact_mailbox_only=False,
):
    need(os.getuid() == 1000 and Path(FILE).is_file())
    repo = Path.cwd().resolve()
    sys.path.insert(0, str(repo))
    nonce = secrets.token_hex(8)
    project, volume = 'kaori-dev-fresh-vscode-' + nonce, 'kaori-native-mount-fixture-' + nonce
    network = project + '_default'
    image = docker('image', 'inspect', '--format', '{{.Id}}', WORKSPACE)
    need(re.fullmatch(r'sha256:[0-9a-f]{64}', image))
    child = None
    created = network_created = False
    with tempfile.TemporaryDirectory(prefix='kaori-native-mount-host-') as temp:
        checkout = Path(temp) / 'checkout'
        checkout.mkdir()
        shutil.copytree(
            repo / 'scripts/devcontainer',
            checkout / 'scripts/devcontainer',
            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'),
        )
        shutil.copyfile(repo / FILE, checkout / 'fixture.py')
        (checkout / '.devcontainer').mkdir()
        shutil.copyfile(repo / '.devcontainer/portable-operator.sh', checkout / '.devcontainer/portable-operator.sh')
        (checkout / 'kaori').write_text('fixture source only\n', encoding='ascii')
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
        stock_mounts, workspace_mounts = [], []
        if five_key_stock_only:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

            from scripts.devcontainer import managed_issuer_host_controller as issuer
            from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

            owner = Ed25519PrivateKey.generate()
            public = Path(temp) / 'public-root.pub'
            public.write_text(owner.public_key().public_bytes_raw().hex() + '\n')
            public.chmod(0o644)
            s = scope(project, source, image)
            now = datetime.now(UTC)
            permit = dict(
                schema=issuer._SCHEMA,
                purpose='publish-issuer-evidence',
                project=project,
                source_sha=source,
                workspace_image=image,
                job_image=image,
                provider_image=image,
                cluster_id=s['cluster'],
                connection_id=s['connection_id'],
                issuer_instance_id=1,
                key_version=1,
                deployment_ref='a' * 64,
                key_sha256='b' * 64,
                source_owner_id=12,
                checker_id=13,
                authority_volume=project + '-issuer-authority',
                issued_at=now.isoformat(),
                expires_at=(now + timedelta(hours=1)).isoformat(),
            )
            wire = canonical(dict(payload=permit, signature=owner.sign(canonical(permit)).hex()))
            begin = dict(
                schema='kaori.automation.native_five_key_stock_begin.v1',
                scope=s,
                offer_fingerprint='c' * 64,
                permit=wire.hex(),
                expires_at=(now + timedelta(minutes=10)).isoformat(),
            )
            public_begin = Path(temp) / 'begin.json'
            public_begin.write_bytes(canonical(begin))
            public_begin.chmod(0o644)
            stock_mounts = [
                '--tmpfs',
                '/tmp:rw,noexec,nosuid,nodev,size=8m,uid=1000,gid=1000',
                '--mount',
                f'type=bind,source={public_begin},target=/fixture-five-key-begin.json,readonly',
            ]
            workspace_mounts = [
                '--mount',
                f'type=bind,source={public},target=/run/kaori/issuer-authority/root.pub,readonly',
            ]
        common = [
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--read-only',
            '--log-driver',
            'none',
        ]
        try:
            need(docker('volume', 'create', '--label', LABEL + '=' + nonce, volume) == volume)
            created = True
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
            need(re.fullmatch(r'[0-9a-f]{64}', network_id))
            network_created = True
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
                f'type=bind,source={checkout},target={ROOT}',
                *workspace_mounts,
                '--entrypoint',
                'sh',
                image,
                '-ec',
                'sleep 300',
            )
            need(re.fullmatch(r'[0-9a-f]{64}', child))
            if metadata_only:
                stock_metadata_preparation(repo, checkout, project, volume, source, image, nonce)
                return
            print(
                docker(
                    'run',
                    '--rm',
                    '--network',
                    'none',
                    *common,
                    '--user',
                    '1000:1000',
                    '--group-add',
                    str(Path('/var/run/docker.sock').stat().st_gid),
                    '--mount',
                    'type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock',
                    '--mount',
                    f'type=bind,source={checkout},target={ROOT},readonly',
                    '--mount',
                    f'type=volume,source={volume},target={STATE},volume-nocopy',
                    *stock_mounts,
                    '--env',
                    'GIT_OPTIONAL_LOCKS=0',
                    '--env',
                    'KAORI_PORTABLE_PROJECT=' + project,
                    '--env',
                    'KAORI_PORTABLE_SOURCE=' + str(checkout),
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python3',
                    OPERATOR,
                    '-B',
                    'fixture.py',
                    'operator',
                    project,
                    volume,
                    source,
                    image,
                    str(checkout),
                    *(
                        ['source-generation']
                        if generation_only
                        else ['full-artifact-mailbox']
                        if artifact_mailbox_only
                        else ['full-selection-directories']
                        if full_selection_only
                        else ['five-key-stock-lifecycle']
                        if five_key_stock_only
                        else []
                    ),
                    timeout=180,
                )
            )
            if artifact_mailbox_only:
                print(
                    docker(
                        'run',
                        '--rm',
                        '--network',
                        'none',
                        *common,
                        '--user',
                        '1000:1000',
                        '--mount',
                        f'type=bind,source={repo},target={ROOT},readonly',
                        '--mount',
                        f'type=volume,source={volume},volume-subpath={project}/combined-independent-witness/owner-review-public,target=/run/kaori/combined-native-owner-review,readonly,volume-nocopy',
                        '--workdir',
                        str(ROOT),
                        '--entrypoint',
                        'python',
                        image,
                        '-B',
                        FILE,
                        'artifact-web',
                        project,
                        volume,
                    )
                )
                return
            if generation_only or five_key_stock_only or full_selection_only:
                return
            print(
                docker(
                    'run',
                    '--rm',
                    '--network',
                    'none',
                    *common,
                    '--user',
                    '1000:1000',
                    '--mount',
                    f'type=bind,source={repo},target={ROOT},readonly',
                    '--mount',
                    f'type=volume,source={volume},volume-subpath={project}/combined-independent-witness/owner-review-public,target=/run/kaori/combined-native-owner-review,readonly,volume-nocopy',
                    '--workdir',
                    str(ROOT),
                    '--entrypoint',
                    'python',
                    image,
                    '-B',
                    FILE,
                    'web',
                    project,
                    volume,
                )
            )
            if key_mailbox_only:
                return
            stock_outer_refusal(repo, checkout, project, volume, source, image, nonce)
        finally:
            if child:
                need(docker('inspect', '--format', '{{ index .Config.Labels "' + LABEL + '" }}', child) == nonce)
                need(docker('rm', '-f', child) == child)
            if network_created:
                need(docker('network', 'inspect', '--format', '{{ index .Labels "' + LABEL + '" }}', network) == nonce)
                need(docker('network', 'rm', network) == network)
            if created:
                need(docker('volume', 'inspect', '--format', '{{ index .Labels "' + LABEL + '" }}', volume) == nonce)
                need(docker('volume', 'rm', volume) == volume)
            print('NATIVE_PUBLIC_MOUNT_FIXTURE_CLEANUP=PASS')


def artifact_web(project, volume):
    from app.security.authority_files import read_authority_file
    from scripts.devcontainer import native_full_artifact_admission as artifact

    directory = Path('/run/kaori/combined-native-owner-review')
    need(os.geteuid() == 1000 and bool(os.statvfs(directory).f_flag & os.ST_RDONLY))
    raw = read_authority_file(directory, artifact.FILE, max_bytes=artifact.LIMIT)
    data = artifact.parse_offer(raw, now=datetime.now(UTC))
    status = read_authority_file(directory, 'status.json', max_bytes=artifact.LIMIT)
    need(data['scope']['project'] == project and sha256(status).hexdigest() == data['setup_fingerprint'])
    need(data['execution_authorized'] is False)
    print('FULL_ARTIFACT_PUBLIC_READONLY=PASS; actual nonroot reader, synthetic candidate')


if __name__ == '__main__':
    if len(sys.argv) == 1:
        host_fixture()
    elif sys.argv[1:] == ['metadata-only']:
        host_fixture(metadata_only=True)
    elif sys.argv[1:] == ['source-generation-only']:
        host_fixture(generation_only=True)
    elif sys.argv[1:] == ['key-mailbox-only']:
        host_fixture(key_mailbox_only=True)
    elif sys.argv[1:] == ['artifact-mailbox-only']:
        host_fixture(artifact_mailbox_only=True)
    elif sys.argv[1:] == ['full-selection-only']:
        host_fixture(full_selection_only=True)
    elif sys.argv[1:] == ['five-key-stock-only']:
        host_fixture(five_key_stock_only=True)
    else:
        need(sys.argv[1] in ('seed', 'operator', 'web', 'artifact-web') and ROOT.is_dir())
        sys.path.insert(0, str(ROOT))
        {'seed': seed, 'operator': operator, 'web': web_review, 'artifact-web': artifact_web}[sys.argv[1]](
            *sys.argv[2:]
        )
