"""Exact private stock transport contract, no root or secret input in public frames."""

import json
from hashlib import sha256
from io import BytesIO

import pytest
from test_native_five_key_dispatch_4800 import dispatch_case as dispatch_case
from test_native_five_key_dispatch_4800 import prepared as prepared
from test_native_five_key_dispatch_4800 import selection as selection
from test_native_five_key_dispatch_4800 import witness_fixture as witness_fixture

from scripts.devcontainer import native_five_key_dispatch_protocol as protocol
from scripts.devcontainer import native_five_key_offer as offer
from scripts.devcontainer import native_provider_key_plan as provider
from scripts.devcontainer import native_vmware_authority_key as authority
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_public_review_primitives import source_manifest_fingerprint


@pytest.mark.parametrize(
    'fault', ['none', 'retirement', 'actor-replay', 'key-reuse', 'source-drift', 'mount-drift', 'secret-field']
)
def test_exact_retired_cohort_result(dispatch_case, fault):
    from scripts.devcontainer.native_five_key_private_wire import qualify_retired_result

    _, prepared, decision, expected, ports, _ = dispatch_case
    raw = protocol.build_dispatch_packet(
        prepared, decision, lifecycle_ref=expected['lifecycle_ref'], now=ports['clock']()
    )
    decoded = protocol.qualify_dispatch_packet(raw, now=ports['clock'](), **expected)
    plan = prepared.intent.authority_plan
    pin = sha256(b'fixture-network-authority').digest()
    ref = sha256(
        canonical(dict(cluster=plan.scope.cluster, mount=plan.mount, key=authority.KEY, version=1))
    ).hexdigest()
    network = NetworkPolicyAuthority(pin, ref, plan.source.source_fingerprint)
    refs = dict(prepared.intent.source_fingerprints)
    bindings = {(purpose, asset): binding for purpose, asset, binding in prepared.intent.bindings}
    refs['network_path_policy'] = source_manifest_fingerprint(
        'network_path_policy',
        prepared.intent.assets,
        lambda asset: bindings['network_path_policy', asset],
        network_authority=network,
    )
    rows = {}
    for purpose in sorted(provider.PURPOSES):
        mount, key = provider.provider_mount_key(plan.scope.project, purpose)
        rows[purpose] = dict(
            state='registered',
            public_key=sha256(purpose.encode()).hexdigest(),
            authority_ref=sha256(
                canonical(dict(cluster=plan.scope.cluster, mount=mount, key=key, version=1))
            ).hexdigest(),
            source_fingerprint=refs[purpose],
        )
    body = dict(
        schema='kaori.automation.native_five_key_result.v1',
        intent_fingerprint=prepared.intent.fingerprint,
        authority=network.public_payload(),
        provider_keys=rows,
        **{f: False for f in offer.FLAGS},
    )
    receipt = dict(
        schema='kaori.automation.native_five_key_recovery_retirement.v1',
        lifecycle_ref=decoded.lifecycle_ref,
        intent_fingerprint=prepared.intent.fingerprint,
        result=canonical(body).hex(),
        temporary_authority='retired',
        operator_authority='retired',
    )
    if fault == 'retirement':
        receipt['operator_authority'] = 'pending'
    elif fault == 'actor-replay':
        receipt['lifecycle_ref'] = '0' * 64
    elif fault == 'key-reuse':
        rows['dns_resolution']['public_key'] = network.public_key.hex()
    elif fault == 'source-drift':
        rows['dns_resolution']['source_fingerprint'] = '0' * 64
    elif fault == 'mount-drift':
        rows['dns_resolution']['authority_ref'] = '0' * 64
    elif fault == 'secret-field':
        body['root'] = 'not-permitted'
    receipt['result'] = canonical(body).hex()
    if fault == 'none':
        assert qualify_retired_result(receipt, decoded, now=ports['clock']()) == receipt
    else:
        with pytest.raises(ValueError):
            qualify_retired_result(receipt, decoded, now=ports['clock']())


def test_native_public_wire_nested_read_and_unknown_frame():
    from scripts.devcontainer.native_five_key_private_wire import NativeRootPublicWire

    ref = 'a' * 64
    calls = []
    nested = {'op': 'network-authority', 'lifecycle_ref': ref}
    incoming = BytesIO(canonical({'native-read': nested}) + b'\n' + canonical({'value': 'f' * 64}) + b'\n')
    outgoing = BytesIO()
    wire = NativeRootPublicWire(incoming, outgoing)
    wire.bind_native_read(lambda value: (calls.append(value), None)[1])
    assert wire({'op': 'review', 'argument': 'e' * 64}) == 'f' * 64
    assert calls == [nested]
    assert [json.loads(v) for v in outgoing.getvalue().splitlines()] == [
        {'frame': {'op': 'review', 'argument': 'e' * 64}},
        {'native-value': None},
    ]
    redirected = NativeRootPublicWire(BytesIO(canonical({'root': 'forbidden'}) + b'\n'), BytesIO())
    redirected.bind_native_read(lambda value: None)
    with pytest.raises(ValueError):
        redirected({'op': 'review', 'argument': 'e' * 64})


@pytest.mark.parametrize(
    'fault', ['none', 'foreign-offer', 'foreign-pin', 'foreign-permit', 'scope', 'expiry', 'extra-field']
)
def test_host_accepts_only_actual_stock_scope_and_permit(dispatch_case, fault):
    from dataclasses import asdict
    from types import SimpleNamespace

    from scripts.devcontainer.native_five_key_installer_dispatch import qualify_stock_presentation

    _, prepared, decision, expected, ports, _ = dispatch_case
    p = prepared.intent.authority_plan
    permit = SimpleNamespace(
        project=p.scope.project,
        cluster_id=p.scope.cluster,
        source_sha=p.scope.source,
        workspace_image=p.scope.image,
        connection_id=p.scope.connection_id,
        evidence_ref='a' * 64,
        expires_at=p.expires_at,
    )
    row = dict(
        project=p.scope.project,
        scope=asdict(p.scope),
        offer_fingerprint=expected['offer_fingerprint'],
        lifecycle_ref=expected['lifecycle_ref'],
        owner_pin=p.deployment_owner.hex(),
        permit_ref=permit.evidence_ref,
        expires_at=p.expires_at.isoformat(),
        **{f: False for f in offer.FLAGS},
    )
    if fault == 'foreign-offer':
        row['offer_fingerprint'] = '0' * 64
    elif fault == 'foreign-pin':
        row['owner_pin'] = '0' * 64
    elif fault == 'foreign-permit':
        row['permit_ref'] = '0' * 64
    elif fault == 'scope':
        row['scope']['connection_id'] += 1
    elif fault == 'expiry':
        row['expires_at'] = p.issued_at.isoformat()
    elif fault == 'extra-field':
        row['root'] = 'forbidden'
    if fault == 'none':
        assert qualify_stock_presentation(row, prepared, permit, p.deployment_owner, now=ports['clock']()) == row
    else:
        with pytest.raises(ValueError):
            qualify_stock_presentation(row, prepared, permit, p.deployment_owner, now=ports['clock']())


@pytest.mark.parametrize(
    'fault',
    ['none', 'journal-subpath', 'lease-subpath', 'authority-volume', 'code-bind', 'socket-bind', 'command', 'env'],
)
def test_stock_child_config_independently_qualifies_declared_sources(fault):
    from copy import deepcopy
    from types import SimpleNamespace

    from scripts.devcontainer import native_five_key_stock_dispatch as stock

    scoped = dict(project='kaori-dev-fresh-vscode-' + 'a' * 16)
    life = SimpleNamespace(scope=scoped, _checkout='/fixture/checkout')
    nonce = 'b' * 32
    mounts = stock.expected_child_mount_config(life, nonce)
    row = {
        'HostConfig': {'Mounts': deepcopy(list(mounts.values()))},
        'Config': {
            'Entrypoint': ['python'],
            'Cmd': ['-B', '-m', 'scripts.devcontainer.native_five_key_private_job'],
            'WorkingDir': '/workspace/kaori',
            'Env': ['BASE=fixture', *stock.expected_job_env(life)],
        },
    }
    vals = {m['Target']: m for m in row['HostConfig']['Mounts']}
    if fault == 'journal-subpath':
        vals['/run/kaori/five-key-journal']['VolumeOptions']['Subpath'] = 'wrong'
    elif fault == 'lease-subpath':
        vals['/run/kaori/five-key-lease.json']['VolumeOptions']['Subpath'] = 'wrong'
    elif fault == 'authority-volume':
        vals['/run/kaori/issuer-authority']['Source'] = 'foreign'
    elif fault == 'code-bind':
        vals['/workspace/kaori/app']['Source'] = '/foreign/app'
    elif fault == 'socket-bind':
        vals['/run/kaori/five-key-input']['Source'] = '/foreign/socket'
    elif fault == 'command':
        row['Config']['Cmd'] = ['-c', 'foreign']
    elif fault == 'env':
        row['Config']['Env'].append('VAULT_TOKEN=fixture')
    if fault == 'none':
        assert stock.qualify_child_config(row, life, nonce, base_env=['BASE=fixture']) is True
    else:
        with pytest.raises(ValueError):
            stock.qualify_child_config(row, life, nonce, base_env=['BASE=fixture'])


@pytest.mark.parametrize('fault', ['none', 'missing-result', 'tampered-result', 'missing-retired', 'tampered-claim'])
def test_stock_retired_readback_requires_all_native_records(dispatch_case, tmp_path, fault):
    from dataclasses import asdict
    from types import SimpleNamespace

    from scripts.devcontainer import native_five_key_review as cohort
    from scripts.devcontainer import native_five_key_stock_dispatch as stock

    _, prepared, decision, expected, ports, _ = dispatch_case
    raw = protocol.build_dispatch_packet(
        prepared, decision, lifecycle_ref=expected['lifecycle_ref'], now=ports['clock']()
    )
    decoded = protocol.qualify_dispatch_packet(raw, now=ports['clock'](), **expected)
    p = prepared.intent.authority_plan
    life = SimpleNamespace(scope=asdict(p.scope), pin=p.deployment_owner, current=lambda: expected['lifecycle_ref'])
    result = canonical(dict(schema='fixture-result', intent_fingerprint=prepared.intent.fingerprint))
    receipt = dict(
        schema='kaori.automation.native_five_key_recovery_retirement.v1',
        lifecycle_ref=expected['lifecycle_ref'],
        intent_fingerprint=prepared.intent.fingerprint,
        result=result.hex(),
        temporary_authority='retired',
        operator_authority='retired',
    )
    name = 'native-five-key-' + sha256(canonical(life.scope)).hexdigest()
    records = {
        'root.pub': life.pin.hex().encode() + b'\n',
        name + '.recovery.pending': canonical(protocol.lifecycle_payload(decoded)),
        name + '.pending': canonical(
            dict(schema=cohort.SCHEMA, scope=life.scope, intent_fingerprint=prepared.intent.fingerprint)
        ),
        name + '.json': result,
        name + '.recovery.retired': canonical(receipt),
    }
    tmp_path.chmod(0o700)
    for path, data in records.items():
        if fault == 'missing-result' and path == name + '.json':
            continue
        if fault == 'missing-retired' and path == name + '.recovery.retired':
            continue
        if (fault == 'tampered-result' and path == name + '.json') or (
            fault == 'tampered-claim' and path == name + '.recovery.pending'
        ):
            data = b'{}'
        leaf = tmp_path / path
        leaf.write_bytes(data)
        leaf.chmod(0o600)
    if fault == 'none':
        assert stock.verify_native_retirement_records(life, tmp_path, json.loads(raw), receipt) is True
    else:
        with pytest.raises(ValueError):
            stock.verify_native_retirement_records(life, tmp_path, json.loads(raw), receipt)


@pytest.mark.parametrize('fault', ['none', 'external-bind', 'transport-downgrade'])
def test_wsl_direct_child_cannot_mount_external_recovery_socket(monkeypatch, fault):
    from copy import deepcopy
    from types import SimpleNamespace

    from scripts.devcontainer import native_five_key_stock_dispatch as stock

    monkeypatch.setenv('KAORI_PORTABLE_WSL_DISTRO', 'Ubuntu')
    life = SimpleNamespace(scope={'project': 'kaori-dev-fresh-vscode-' + 'a' * 16}, _checkout='/fixture/checkout')
    nonce = 'b' * 32
    mounts = stock.expected_child_mount_config(life, nonce)
    assert '/run/kaori/five-key-input' not in mounts
    row = {
        'HostConfig': {'Mounts': deepcopy(list(mounts.values()))},
        'Config': {
            'Entrypoint': ['python'],
            'Cmd': ['-B', '-m', 'scripts.devcontainer.native_five_key_private_job'],
            'WorkingDir': '/workspace/kaori',
            'Env': ['BASE=fixture', *stock.expected_job_env(life)],
        },
    }
    assert 'KAORI_NATIVE_FIVE_KEY_INPUT_TRANSPORT=daemon-exec' in row['Config']['Env']
    if fault == 'external-bind':
        row['HostConfig']['Mounts'].append(dict(
            Type='bind', Source='/run/user/1000/kaori-five-key-input-' + nonce,
            Target='/run/kaori/five-key-input', ReadOnly=True,
        ))
    if fault == 'transport-downgrade':
        row['Config']['Env'] = [v.replace('daemon-exec', 'unix-peer') for v in row['Config']['Env']]
    if fault == 'none':
        assert stock.qualify_child_config(row, life, nonce, base_env=['BASE=fixture'])
    else:
        with pytest.raises(ValueError):
            stock.qualify_child_config(row, life, nonce, base_env=['BASE=fixture'])


@pytest.mark.parametrize('fault', ['none', 'same-source', 'partial-journal', 'foreign-scope', 'tampered-lease', 'unknown-directory', 'same-slot', 'live-child', 'unexpired-lease', 'foreign-pin', 'detached-child'])
def test_timed_stock_history_preserved_and_exact_new_source_isolated(dispatch_case, tmp_path, monkeypatch, fault):
    import subprocess
    from dataclasses import asdict
    from datetime import timedelta
    from hashlib import sha256
    from types import SimpleNamespace

    from scripts.devcontainer import native_five_key_offer as offer
    from scripts.devcontainer import native_five_key_stock_dispatch as stock
    from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

    _, prepared, _, _, ports, _ = dispatch_case
    p = prepared.intent.authority_plan
    repo = tmp_path / 'repo'
    repo.mkdir()
    def git(*args):
        return subprocess.check_output(['git', '-C', str(repo), *args], text=True).strip()
    git('init', '-q')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '--allow-empty', '-qm', 'old')
    old = git('rev-parse', 'HEAD')
    git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '--allow-empty', '-qm', 'new')
    new = git('rev-parse', 'HEAD')
    monkeypatch.setattr(stock, 'ROOT', repo)
    monkeypatch.setattr(stock.host, '_docker', lambda *a: 'fixture-child' if fault == 'live-child' or (fault == 'detached-child' and not any(str(v).startswith('network=') for v in a)) else '')
    scope = dict(asdict(p.scope), source=new)
    before = dict(scope, source=old if fault != 'same-source' else new)
    if fault == 'foreign-scope':
        before['connection_id'] += 1
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    prev_stock, prev_journal = state / stock.STOCK, state / stock.JOURNAL
    prev_stock.mkdir(mode=0o700)
    prev_journal.mkdir(mode=0o700)
    common = dict(scope=before, offer_fingerprint='a'*64, lifecycle_ref='b'*64,
                  packet_fingerprint='c'*64, **{f:False for f in offer.FLAGS})
    claim = dict(common, schema='kaori.automation.native_five_key_stock_claim.v1', socket_nonce='d'*32)
    lease = dict(common, schema='kaori.automation.native_five_key_stock_lease.v1',
                 project=scope['project'], owner_pin=p.deployment_owner.hex(), permit_ref='e'*64,
                 expires_at=(p.expires_at+timedelta(minutes=2) if fault == 'unexpired-lease' else p.expires_at).isoformat())
    if fault == 'foreign-pin':
        lease['owner_pin'] = '9'*64
    if fault == 'tampered-lease':
        lease['packet_fingerprint'] = 'f'*64
    def put(path, raw):
        path.write_bytes(raw)
        path.chmod(0o600)
    put(prev_stock/'claim.json', canonical(claim))
    put(prev_stock/'lease.json', canonical(lease))
    put(prev_journal/'root.pub', p.deployment_owner.hex().encode()+b'\n')
    if fault == 'partial-journal':
        put(prev_journal/'native-five-key-held.recovery.pending', b'{}')
    if fault == 'unknown-directory':
        (state/'native-five-key-stock-unrecognized').mkdir(mode=0o700)
    life = SimpleNamespace(scope=scope, begin={'offer_expires_at':p.expires_at.isoformat()},
                           pin=p.deployment_owner, _state=state, _checkout=str(repo), current=lambda:'b'*64,
                           _clock=lambda:p.expires_at+timedelta(minutes=1))
    digest=sha256(canonical(scope)).hexdigest()
    if fault == 'same-slot':
        (state/(stock.STOCK+'-'+digest)).mkdir(mode=0o700)
    if fault == 'none':
        paths = stock.qualify_stock_slot(life)
        assert paths == (state/(stock.STOCK+'-'+digest), state/(stock.JOURNAL+'-'+digest))
        assert not any(q.exists() for q in paths)
        assert (prev_stock/'claim.json').read_bytes()==canonical(claim)
        mounts = stock.expected_child_mount_config(life, 'd'*32)
        assert mounts['/run/kaori/five-key-journal']['VolumeOptions']['Subpath'].endswith(stock.JOURNAL+'-'+digest)
        assert mounts['/run/kaori/five-key-lease.json']['VolumeOptions']['Subpath'].endswith(stock.STOCK+'-'+digest+'/lease.json')
    else:
        with pytest.raises(ValueError):
            stock.qualify_stock_slot(life)
    assert (prev_stock/'claim.json').is_file() and (prev_journal/'root.pub').is_file()
