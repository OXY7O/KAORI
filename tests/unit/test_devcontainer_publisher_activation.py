import json
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

NOW = datetime(2026, 12, 20, tzinfo=UTC)
CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
SOURCE = 'a' * 40
IMAGE = 'sha256:' + 'b' * 64
TOOL = 'c' * 40
TARGET = 'kaori-dev-fresh-vscode-' + '1' * 16


@pytest.mark.parametrize(
    'mode', ['valid', 'missing', 'pending', 'wrong_image', 'wrong_key', 'wrong_stage_source', 'wrong_stage_cluster']
)
def test_activation_output_binds_verified_enrollment_and_never_publishes(monkeypatch, tmp_path, mode):
    from scripts.devcontainer import inventory_publisher_activation as activation

    raw = b'admission'
    digest = sha256(raw).hexdigest()
    files = {
        'local-inventory-enrollment-admission.json': raw,
        # Match the on-disk order used by both staging and portable recovery.
        'local-inventory-enrollment-staged': f'{SOURCE} {TOOL} {CLUSTER} {IMAGE} {digest}\n'.encode(),
        f'local-inventory-enrollment-{digest}.verified': f'{CLUSTER} {SOURCE} {digest}\n'.encode(),
    }

    def read(root, name, mode, *, size=32768):
        return files[name], NOW

    monkeypatch.setattr(activation, 'read_protected', read)
    monkeypatch.setattr(
        activation,
        'verify_completed_local_enrollment',
        lambda *_args, **_kw: (SimpleNamespace(connection_id=2, provider_id=1), 'publisher-public'),
    )
    if mode == 'wrong_stage_source':
        files['local-inventory-enrollment-staged'] = files['local-inventory-enrollment-staged'].replace(
            SOURCE.encode(), ('f' * 40).encode()
        )
    if mode == 'wrong_stage_cluster':
        files['local-inventory-enrollment-staged'] = files['local-inventory-enrollment-staged'].replace(
            CLUSTER.encode(), b'ef8d7ea5-367d-4e50-94b7-d37f0080b24b'
        )
    if mode == 'missing':
        del files[f'local-inventory-enrollment-{digest}.verified']
    if mode == 'pending':
        (tmp_path / 'local-inventory-enrollment.pending').touch()
    kwargs = dict(
        target=TARGET,
        source=SOURCE,
        tooling=TOOL,
        cluster=CLUSTER,
        image=IMAGE if mode != 'wrong_image' else 'sha256:' + 'd' * 64,
        public_pem='publisher-public' if mode != 'wrong_key' else 'different',
        now=NOW,
    )
    if mode != 'valid':
        with pytest.raises(ValueError):
            activation.activation_inputs(tmp_path, **kwargs)
        return
    result = activation.activation_inputs(tmp_path, **kwargs)
    assert result['enrollment_sha256'] == digest
    assert result['scope'] == {'connection': 2, 'provider_id': 1, 'cluster': CLUSTER}
    assert result['publication_authorized'] is False
    assert result['execution_authorized'] is False


def test_portable_producer_and_recovery_use_the_same_stage_receipt_field_order():
    scripts = Path(__file__).resolve().parents[2] / 'scripts' / 'devcontainer'
    stage = (scripts / 'lifecycle.sh').read_text()
    recovery = (scripts / 'local-recovery-bootstrap.sh').read_text()
    assert '"$installed_sha" "$source_sha" "$cluster_id" "$workspace_image" "${binding%% *}"' in stage
    assert '"$installed_sha" "$source_sha" "$cluster_id" "$image_id" "$binding"' in recovery


def _verified_activation_input():
    return {
        'schema': 'kaori.inventory.publisher.local_activation_inputs.v1',
        'target': TARGET,
        'installed_source': SOURCE,
        'enrollment_image': IMAGE,
        'enrollment_sha256': 'e' * 64,
        'scope': {'connection': 2, 'provider_id': 1, 'cluster': CLUSTER},
        'publisher_public_sha256': 'f' * 64,
        'publication_authorized': False,
        'execution_authorized': False,
    }


def test_render_activation_only_wires_verified_writer_and_web_socket():
    from scripts.devcontainer.inventory_publisher_activation import render_local_activation

    result = render_local_activation(_verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4)
    assert result['scope'] == {'connection': 2, 'provider_id': 1, 'cluster': CLUSTER, 'web_uid': 1000, 'writer_uid': 1201}
    web, writer = (result['compose']['services'][name] for name in ('workspace', 'native-inventory-publisher'))
    assert set(web) == {'group_add', 'volumes'}
    assert set(m['target'] for m in web['volumes']) == {
        '/run/kaori/inventory-publication-authority', '/run/kaori/inventory-publication'
    }
    assert all(m['read_only'] for m in web['volumes'])
    assert writer['image'] == IMAGE and writer['user'] == '1201:1201'
    assert writer['read_only'] is True and writer['cap_drop'] == ['ALL']
    assert writer['entrypoint'] == ['python', '-B', '-m', 'scripts.inventory_native_publish']
    assert all(m['type'] == 'volume' and m['volume']['subpath'].startswith(TARGET + '/') for m in writer['volumes'])
    assert {m['target'] for m in writer['volumes'] if not m['read_only']} == {'/run/kaori/inventory-publication'}
    assert not set(writer) & {'ports', 'privileged', 'build', 'env_file'}
    assert 'DATABASE_URL' not in writer['environment']
    assert writer['environment']['DATABASE_OPENBAO_VERSION'] == '4'


@pytest.mark.parametrize('drift', ['target', 'image', 'publish', 'exec', 'digest', 'scope', 'database_version'])
def test_activation_projection_refuses_authority_or_metadata_drift(drift):
    from scripts.devcontainer.inventory_publisher_activation import render_local_activation

    candidate = _verified_activation_input()
    version = 4
    if drift == 'target':
        candidate['target'] = TARGET.replace('1111', '2323')
    elif drift == 'image':
        candidate['enrollment_image'] = 'sha256:' + 'd' * 64
    elif drift == 'publish':
        candidate['publication_authorized'] = True
    elif drift == 'exec':
        candidate['execution_authorized'] = True
    elif drift == 'digest':
        candidate['enrollment_sha256'] = '../foreign'
    elif drift == 'scope':
        candidate['scope']['connection'] = True
    else:
        version = True
    with pytest.raises(ValueError):
        render_local_activation(candidate, expected_target=TARGET, expected_image=IMAGE, db_version=version)


def test_stage_credentials_separates_web_authority_from_private_writer_material(monkeypatch, tmp_path):
    import json
    import os

    from scripts.devcontainer import inventory_publisher_activation as activation

    if os.geteuid() != 0:
        pytest.skip('ownership integration fixture requires isolated root')
    approved = _verified_activation_input()
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    os.chown(state, 1000, 1000)
    stub = {'publisher.pem': b'fixture key', 'postgresql-runtime.json': b'fixture db',
            'openbao-ca.crt': b'fixture bao CA', 'postgres-ca.crt': b'fixture pg CA'}

    monkeypatch.setattr(activation, '_read_qualified_writer_sources', lambda *_args: stub)
    options = dict(expected_target=TARGET, expected_image=IMAGE, db_version=4, key_mount=tmp_path / 'fixture-key')
    plan = activation.stage_local_material(state, state, approved, **options)
    saved = state / 'inventory-publisher' / approved['enrollment_sha256']
    scope = saved / 'authority' / 'publisher-scope.json'
    assert json.loads(scope.read_bytes()) == plan['scope']
    assert scope.stat().st_uid == 0
    assert not list((saved / 'authority').glob('*.pem'))
    for name in ('publisher.pem', 'postgresql-runtime.json'):
        f = saved / 'private' / name
        assert f.stat().st_uid == 1201 and f.stat().st_mode & 0o777 == 0o600
        assert f.read_bytes() == stub[name]
    assert (saved / 'socket').stat().st_gid == 1201
    assert (saved / 'socket').stat().st_mode & 0o777 == 0o750
    assert activation.stage_local_material(state, state, approved, **options) == plan
    (saved / 'private' / 'publisher.pem').write_bytes(b'changed')
    with pytest.raises(ValueError):
        activation.stage_local_material(state, state, approved, **options)
    assert (saved / 'private' / 'publisher.pem').read_bytes() == b'changed'


def test_staging_does_not_create_material_for_rejected_sources(monkeypatch, tmp_path):
    import os

    from scripts.devcontainer import inventory_publisher_activation as activation

    if os.geteuid() != 0:
        pytest.skip('ownership integration fixture requires isolated root')
    state = tmp_path / 'state'
    state.mkdir(mode=0o700)
    os.chown(state, 1000, 1000)

    def reject(*_args):
        raise ValueError('fixture source rejected')

    monkeypatch.setattr(activation, '_read_qualified_writer_sources', reject)
    with pytest.raises(ValueError):
        activation.stage_local_material(state, state, _verified_activation_input(), expected_target=TARGET,
                                        expected_image=IMAGE, db_version=4, key_mount=tmp_path / 'fixture-key')
    assert not list(state.iterdir())


@pytest.mark.parametrize('failure', ['', 'preflight', 'writer-start', 'writer-proof', 'workspace-start', 'workspace-proof'])
def test_apply_compose_activation_gates_web_on_writer_and_keeps_failed_receipt(tmp_path, failure):
    from scripts.devcontainer import portable_docker as transport

    command = ['docker', 'compose', '--project-name', TARGET]
    events = []
    pending = tmp_path / 'activation.pending'
    verified = tmp_path / 'activation.verified'
    writer = ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--no-recreate', 'native-inventory-publisher']
    switch = ['up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--force-recreate', 'workspace']

    def compose(argv):
        assert argv[:len(command)] == command
        if argv[-2:] == ['config', '--quiet']:
            stage = 'preflight'
            assert not pending.exists()
        elif argv[-len(writer):] == writer:
            stage = 'writer-start'
            assert pending.is_file()
        elif argv[-len(switch):] == switch:
            stage = 'workspace-start'
            assert pending.is_file() and 'writer-proof' in events
        else:
            raise AssertionError(argv)
        events.append(stage)
        return int(stage == failure)

    def proven(stage):
        events.append(stage)
        return stage != failure

    kwargs = dict(
        command=command, workspace_fragment=tmp_path/'workspace.yml', activation_fragment=tmp_path/'writer.json',
        pending=pending, verified=verified, receipt=b'exact fixture binding\n',
        compose_call=compose, writer_ready=lambda: proven('writer-proof'),
        workspace_ready=lambda: proven('workspace-proof'),
    )
    steps = ['preflight', 'writer-start', 'writer-proof', 'workspace-start', 'workspace-proof']
    if failure:
        with pytest.raises(transport.TransportRefusal):
            transport.apply_activation_transaction(**kwargs)
        assert not verified.exists()
        assert pending.exists() == (failure != 'preflight')
        assert events == steps[:steps.index(failure)+1]
    else:
        assert transport.apply_activation_transaction(**kwargs) is None
        assert events == steps and not pending.exists() and verified.read_bytes() == b'exact fixture binding\n'
        with pytest.raises(transport.TransportRefusal):
            transport.apply_activation_transaction(**kwargs)
        assert events == steps


def test_activation_transport_respects_existing_quiet_config_boundary():
    root = Path(__file__).resolve().parents[2] / 'scripts/devcontainer'
    shell = (root / 'fresh-compose.sh').read_text().split('if [[ "$1" = publisher-activation ]]; then', 1)[1].split('\nfi', 1)[0]
    transport = (root / 'portable_docker.py').read_text().split("if activation := os.environ.get('KAORI_PORTABLE_PUBLISHER_ACTIVATION'):", 1)[1]
    assert 'set -- config --quiet' in shell and '--format json' not in shell
    assert "operation == ['config', '--quiet']" in transport.split('parts = activation.split()', 1)[0]


def test_activation_transport_uses_the_portable_environment_allowlist_and_attests_the_projection():
    root = Path(__file__).resolve().parents[2] / 'scripts/devcontainer'
    docker_local = (root / 'fresh-common.sh').read_text().split('docker_local() {', 1)[1].split('\n}', 1)[0]
    shell = (root / 'lifecycle.sh').read_text().split('  inventory-publisher-activation-plan|inventory-publisher-activate)', 1)[1]
    assert 'KAORI_PORTABLE_PUBLISHER_ACTIVATION' in docker_local.split('\n  do', 1)[0]
    assert shell.index('PUBLISHER_ACTIVATION_PROJECTION_VERIFIED=PASS') < shell.index("confirm 'Start the enrolled")


def test_editor_publisher_preview_keeps_web_and_socket_consumer_out_of_projection():
    from scripts.devcontainer.portable_docker import plan_editor_inventory_writer

    result = plan_editor_inventory_writer(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4
    )
    assert result['schema'] == 'kaori.inventory.publisher.editor_writer_plan.v1'
    assert result['publication_authorized'] is False
    assert result['execution_authorized'] is False
    assert result['editor_dispatch_authorized'] is False
    assert set(result['compose']['services']) == {'native-inventory-publisher'}
    writer = result['compose']['services']['native-inventory-publisher']
    assert writer['image'] == IMAGE
    assert writer['read_only'] is True
    assert writer['user'] == '1201:1201'
    assert 'ports' not in writer
    assert writer['entrypoint'][-1] == '--editor-bridge'
    (inbox,) = [m for m in writer['volumes'] if m['target'] == '/run/kaori/inventory-editor-publish-authority']
    assert inbox['read_only'] is True
    assert inbox['volume']['subpath'] == f"{TARGET}/inventory-publisher/{'e' * 64}/editor-authority"
    assert all(m['type'] == 'volume' for m in writer['volumes'])


def test_editor_publisher_preview_cannot_use_unenrolled_image():
    from scripts.devcontainer.portable_docker import plan_editor_inventory_writer

    with pytest.raises(ValueError, match='qualified enrollment'):
        plan_editor_inventory_writer(
            _verified_activation_input(), expected_target=TARGET, expected_image='sha256:' + 'c' * 64, db_version=4
        )


def test_editor_service_preview_separates_provider_signer_inbox_and_reviewer_custody():
    from scripts.devcontainer.portable_docker import plan_editor_inventory_services

    result = plan_editor_inventory_services(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    assert result['schema'] == 'kaori.inventory.publisher.editor_services_preview.v1'
    assert all(result[key] is False for key in (
        'reviewer_ingress_authorized', 'editor_dispatch_authorized', 'publication_authorized', 'execution_authorized',
    ))
    services = result['compose']['services']
    assert set(services) == {
        'native-inventory-publisher', 'editor-inventory-grant-receiver', 'editor-inventory-reviewer',
    }
    writer, receiver, reviewer = (services[name] for name in (
        'native-inventory-publisher', 'editor-inventory-grant-receiver', 'editor-inventory-reviewer',
    ))
    for service in services.values():
        assert service['image'] == IMAGE and service['pull_policy'] == 'never'
        assert service['profiles'] == ['local-inventory-editor-review']
        assert not set(service) & {'ports', 'privileged', 'build', 'env_file'}
        assert all(mount['type'] == 'volume' for mount in service['volumes'])
    assert [service['user'] for service in (writer, receiver, reviewer)] == ['1201:1201', '0:0', '1202:1202']
    assert receiver['cap_add'] == ['CHOWN'] and 'cap_add' not in reviewer
    by_role = [{entry['target']: entry for entry in service['volumes']} for service in (writer, receiver, reviewer)]
    w, r, v = by_role
    custody = '/run/kaori/editor-inventory-custody'
    inbox = '/run/kaori/inventory-editor-publish-authority'
    channel = '/run/kaori/editor-inventory-channel'
    assert custody not in w and custody not in r and v[custody]['read_only']
    assert w[inbox]['read_only'] and not r[inbox]['read_only'] and inbox not in v
    assert channel not in w and not r[channel]['read_only'] and v[channel]['read_only']
    assert not any('publisher.pem' in key for entries in (r, v) for key in entries)
    assert r['/run/kaori/inventory-provider-ca.crt']['read_only']
    assert '/run/kaori/inventory-provider-ca.crt' not in v
    assert receiver['environment']['APP_ENV'] == 'development'
    assert reviewer['environment']['APP_ENV'] == 'production'
    assert receiver['environment']['KAORI_LOCAL_INVENTORY_PROVIDER_ID'] == str(result['scope']['provider_id'])
    assert receiver['environment']['KAORI_LOCAL_INVENTORY_KV_MOUNT'] == 'kaori-automation'
    db = '/run/kaori/inventory-database/postgresql-runtime.json'
    assert len({entries[db]['volume']['subpath'] for entries in by_role}) == 3


@pytest.mark.parametrize('case', ['ready', 'bad_material', 'pending', 'receiver_not_ready', 'bad_compose', 'wrong_image'])
def test_editor_sidecar_startup_only_targets_three_services_and_keeps_partial_receipt(case, tmp_path, monkeypatch):
    import json

    from scripts.devcontainer import portable_docker as docker

    pending, started, fragment = (tmp_path / name for name in ('pending', 'started', 'sidecars.json'))
    if case == 'pending':
        pending.write_bytes(b'preserve')
    calls = []
    readings = []
    services = ['native-inventory-publisher', 'editor-inventory-grant-receiver', 'editor-inventory-reviewer']

    def check_image(image, source):
        assert (image, source) == (IMAGE, SOURCE)
        if case == 'wrong_image':
            raise RuntimeError('Publisher source not admitted.')

    def compose(argv):
        calls.append(argv)
        if case == 'bad_compose':
            return 1
        return 0

    def ready(service):
        assert pending.exists()
        readings.append(service)
        return not (case == 'receiver_not_ready' and service == services[1])

    monkeypatch.setattr(docker, 'require_publisher_workspace_image', check_image)
    args = dict(verified=_verified_activation_input(), target=TARGET, image=IMAGE, db_version=4, fragment=fragment,
                pending=pending, started=started, compose_call=compose, ready=ready,
                verify_material=lambda plan: case != 'bad_material' and plan['reviewer_ingress_authorized'] is False)
    if case == 'ready':
        docker.start_editor_inventory_services(['docker', 'compose'], **args)
        assert readings == services
        assert started.exists() and not pending.exists()
        receipt = json.loads(started.read_bytes())
        assert receipt['publication_authorized'] is False and receipt['editor_dispatch_authorized'] is False
    else:
        with pytest.raises((RuntimeError, ValueError)):
            docker.start_editor_inventory_services(['docker', 'compose'], **args)
        assert not started.exists()
        assert readings == (services[:2] if case == 'receiver_not_ready' else [])
        assert pending.exists() is (case in ('pending', 'receiver_not_ready'))
        if case == 'pending':
            assert pending.read_bytes() == b'preserve'
    assert [call[-1] for call in calls if 'up' in call] == readings
    for call in calls:
        assert 'workspace' not in call and '--force-recreate' not in call
        if 'up' in call:
            assert '--no-recreate' in call and '--no-deps' in call and '--no-build' in call


@pytest.mark.parametrize('state', ['exact', 'different', 'pending', 'unhealthy'])
def test_refresh_registered_web_preserves_writer_and_receipt(tmp_path, state):
    from scripts.devcontainer.portable_docker import refresh_activated_publisher_web

    expected = b'exact activation receipt\n'
    actual = b'other receipt\n' if state == 'different' else expected
    verified = tmp_path / 'verified'
    verified.write_bytes(actual)
    verified.chmod(0o600)
    pending = tmp_path / 'pending'
    if state == 'pending':
        pending.write_bytes(expected)
    calls = []

    def compose(argv):
        calls.append(argv)
        return 0

    kwargs = dict(argv=['docker', 'compose'], pending=pending, verified=verified, expected_receipt=expected,
                  compose_call=compose, writer_ready=lambda: state != 'unhealthy',
                  workspace_ready=lambda: True, parser_ready=lambda: bool(calls and calls[-1][-1] == 'workspace'),
                  apply=True)
    if state != 'exact':
        with pytest.raises(ValueError):
            refresh_activated_publisher_web(**kwargs)
        assert all(call[-1] != 'workspace' for call in calls)
    else:
        assert refresh_activated_publisher_web(**kwargs) is True
        assert calls[0][-2:] == ['config', '--quiet']
        assert calls[1][-1] == 'workspace' and '--no-deps' in calls[1]
    assert verified.read_bytes() == actual


def test_pending_decision_compose_projects_only_distinct_reviewer_material():
    from scripts.devcontainer.portable_docker import plan_pending_inventory_reviewer

    plan = plan_pending_inventory_reviewer(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    assert all(plan[key] is False for key in ('reviewer_ingress_authorized', 'publication_authorized',
                                              'execution_authorized', 'editor_dispatch_authorized'))
    services = plan['compose']['services']
    assert set(services) == {'editor-inventory-pending-reviewer'}
    reviewer = services['editor-inventory-pending-reviewer']
    assert reviewer['image'] == IMAGE and reviewer['pull_policy'] == 'never'
    assert reviewer['user'] == '1202:1202' and reviewer['entrypoint'][-1] == 'pending-decision'
    assert reviewer['read_only'] is True and reviewer['cap_drop'] == ['ALL']
    assert reviewer['security_opt'] == ['no-new-privileges:true']
    assert not set(reviewer) & {'ports', 'build', 'privileged', 'env_file', 'cap_add'}
    assert reviewer['environment']['APP_ENV'] == 'development'
    assert reviewer['environment']['KAORI_LOCAL_INVENTORY_PROVIDER_ID'] == '1'
    assert reviewer['environment']['KAORI_LOCAL_INVENTORY_KV_MOUNT'] == 'kaori-automation'
    assert not set(reviewer['environment']) & {'DATABASE_URL', 'SECRET_KEY', 'INTEGRATION_OPENBAO_ALLOWED_ORIGINS'}
    mounts = {item['target']: item for item in reviewer['volumes']}
    channel = '/run/kaori/editor-inventory-decision'
    assert set(mounts) == {
        '/run/kaori/editor-inventory-review', '/run/kaori/inventory-publication-authority',
        '/run/kaori/inventory-database/postgresql-runtime.json', '/run/kaori/postgres-ca.crt', channel,
    }
    for target, mount in mounts.items():
        assert mount['read_only'] is (target != channel)
        assert mount['type'] == 'volume' and mount['volume']['nocopy'] is True
    assert mounts[channel]['volume']['subpath'].endswith('/editor-pending-review/decision-channel')
    assert mounts['/run/kaori/editor-inventory-review']['volume']['subpath'].endswith('/editor-pending-review/config')
    assert mounts['/run/kaori/inventory-database/postgresql-runtime.json']['volume']['subpath'].endswith(
        '/editor-pending-review/reviewer-postgresql-runtime.json'
    )
    with pytest.raises(ValueError, match='qualified enrollment'):
        plan_pending_inventory_reviewer(
            _verified_activation_input(), expected_target=TARGET, expected_image='sha256:' + 'c' * 64, db_version=4,
        )


def test_pending_authentication_mount_is_bound_and_read_only():
    from scripts.devcontainer.portable_docker import plan_pending_inventory_authentication_database_mount

    result = plan_pending_inventory_authentication_database_mount(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    assert set(result) == {'type', 'source', 'read_only', 'target', 'volume'}
    assert result['type'] == 'volume' and result['read_only'] is True
    assert result['target'] == '/run/kaori/inventory-authentication/postgresql-runtime.json'
    assert result['volume']['nocopy'] is True
    assert result['volume']['subpath'].endswith(
        '/editor-pending-review/authentication-postgresql-runtime.json'
    )
    with pytest.raises(ValueError, match='qualified enrollment'):
        plan_pending_inventory_authentication_database_mount(
            _verified_activation_input(), expected_target=TARGET, expected_image='sha256:' + 'c' * 64, db_version=4,
        )


def test_pending_publication_compose_has_one_writable_inbox_and_no_editor_mount():
    from scripts.devcontainer.portable_docker import plan_pending_inventory_publication

    plan = plan_pending_inventory_publication(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    services = plan['compose']['services']
    assert set(services) == {
        'editor-inventory-pending-reviewer', 'editor-inventory-pending-grant-receiver', 'native-inventory-publisher',
    }
    reviewer = services['editor-inventory-pending-reviewer']
    receiver = services['editor-inventory-pending-grant-receiver']
    writer = services['native-inventory-publisher']
    assert reviewer['entrypoint'][-1] == 'pending-decision-publication'
    assert receiver['entrypoint'][-1] == 'pending-grant-receiver'
    assert writer['entrypoint'][-1] == '--editor-bridge'
    assert [service['user'] for service in (reviewer, receiver, writer)] == ['1202:1202', '0:0', '1201:1201']
    mountsets = [{entry['target']: entry for entry in service['volumes']} for service in (reviewer, receiver, writer)]
    signer = '/run/kaori/editor-pending-signer'
    channel = '/run/kaori/editor-pending-grant'
    inbox = '/run/kaori/inventory-editor-publish-authority'
    db_file = '/run/kaori/inventory-database/postgresql-runtime.json'
    assert mountsets[0][signer]['read_only'] and all(signer not in mounts for mounts in mountsets[1:])
    assert mountsets[0][channel]['read_only'] and not mountsets[1][channel]['read_only']
    assert inbox not in mountsets[0] and not mountsets[1][inbox]['read_only'] and mountsets[2][inbox]['read_only']
    assert len({mounts[db_file]['volume']['subpath'] for mounts in mountsets}) == 3
    ca = '/run/kaori/inventory-provider-ca.crt'
    key = '/run/kaori/inventory-publication-identity/publisher.pem'
    assert all(mounts[ca]['read_only'] for mounts in mountsets)
    assert key not in mountsets[0] and key not in mountsets[1] and key in mountsets[2]
    assert reviewer['environment']['KAORI_INTERNAL_SECRET_STORE_ENDPOINT'] == 'https://secret-store:8200'
    assert receiver['environment']['INTEGRATION_OPENBAO_CA_BUNDLE'] == ca
    for service in services.values():
        assert service['image'] == IMAGE and service['pull_policy'] == 'never'
        assert not set(service) & {'ports', 'build', 'privileged', 'env_file'}
    assert plan['reviewer_ingress_authorized'] is plan['publication_authorized'] is plan['execution_authorized'] is False



def test_pending_authentication_compose_matches_bridge_and_custody_contract():
    from scripts.devcontainer.inventory_editor_browser_bridge import _AUTH_MOUNTS
    from scripts.devcontainer.portable_docker import plan_pending_inventory_authentication

    plan = plan_pending_inventory_authentication(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    assert all(plan[k] is False for k in ('reviewer_ingress_authorized', 'publication_authorized',
                                          'execution_authorized', 'editor_dispatch_authorized'))
    service, = plan['compose']['services'].values()
    assert service['user'] == '1203:1203'
    assert service['entrypoint'][-1] == 'pending-authentication'
    assert service['profiles'] == ['local-inventory-pending-authentication']
    assert service['read_only'] is True and service['cap_drop'] == ['ALL']
    assert not set(service) & {'ports', 'privileged', 'env_file', 'cap_add'}
    assert all(m['read_only'] is True and m['volume']['nocopy'] is True for m in service['volumes'])
    assert {m['target'] for m in service['volumes']} == _AUTH_MOUNTS
    assert not set(service['environment']) & {'SECRET_KEY', 'DATABASE_URL', 'RATELIMIT_STORAGE_URI'}


def test_web_overlap_fragment_is_exact_private_optional_mount(tmp_path, monkeypatch):
    from scripts.devcontainer import portable_docker

    monkeypatch.setattr(portable_docker, 'PARENT', tmp_path)
    startup = tmp_path / TARGET / 'startup'
    startup.mkdir(parents=True, mode=0o700)
    assert not portable_docker.web_login_budget_overlap_available(TARGET)
    target = startup / 'login-budget-overlap.json'
    target.write_text('fixture')
    target.chmod(0o644)
    with pytest.raises(portable_docker.TransportRefusal):
        portable_docker.web_login_budget_overlap_available(TARGET)
    target.chmod(0o600)
    assert portable_docker.web_login_budget_overlap_available(TARGET)
    fragment = portable_docker.web_login_budget_overlap_fragment(TARGET)
    assert set(fragment['services']) == {'workspace'}
    entry = fragment['services']['workspace']
    assert entry['environment'] == {
        'AUTH_LOGIN_BUDGET_MATERIAL_FILE': '/run/kaori/startup/login-budget-overlap.json',
    }
    assert entry['volumes'] == [{
        'type': 'volume', 'source': portable_docker.VOLUME_KEY,
        'target': '/run/kaori/startup/login-budget-overlap.json', 'read_only': True,
        'volume': {'nocopy': True, 'subpath': TARGET + '/startup/login-budget-overlap.json'},
    }]


@pytest.mark.parametrize('case', ['plan', 'apply', 'unqualified', 'auth_failure', 'receipt_exists'])
def test_pending_dev_activation_starts_only_protected_services_in_order(case, tmp_path, monkeypatch):
    from scripts.devcontainer import portable_docker as transport

    verified = _verified_activation_input()
    services = ('native-inventory-publisher', 'editor-inventory-pending-grant-receiver',
                'editor-inventory-pending-reviewer', 'editor-inventory-pending-authentication')
    pending = tmp_path / 'pending'
    started = tmp_path / 'started'
    fragment = tmp_path / 'compose.json'
    calls = []
    monkeypatch.setattr(transport, 'require_publisher_workspace_image', lambda image, revision: None)
    if case == 'receipt_exists':
        pending.write_text('previous')

    def compose(argv):
        calls.append(tuple(argv))
        assert 'workspace' not in argv
        return 0

    def ready(service, plan):
        assert service in services and sorted(plan['compose']['services']) == sorted(services)
        return not (case == 'auth_failure' and service == services[-1])

    args = dict(command=['docker', 'compose'], verified=verified, target=TARGET, image=IMAGE, db_version=4,
                fragment=fragment, pending=pending, started=started, compose_call=compose,
                verify_material=lambda plan: case != 'unqualified', ready=ready,
                mode='plan' if case == 'plan' else 'apply')
    if case in ('unqualified', 'auth_failure', 'receipt_exists'):
        with pytest.raises(transport.TransportRefusal):
            transport.activate_native_pending_inventory_services(**args)
        assert not started.exists()
        assert pending.exists() == (case != 'unqualified')
        if case != 'auth_failure':
            assert calls == []
    else:
        transport.activate_native_pending_inventory_services(**args)
        assert set(json.loads(fragment.read_text())['services']) == set(services)
        if case == 'plan':
            assert len(calls) == 1 and not started.exists() and not pending.exists()
        else:
            assert [entry[-1] for entry in calls[1:]] == list(services)
            assert started.exists() and not pending.exists()
            receipt = json.loads(started.read_text())
            assert receipt['publication_authorized'] is receipt['execution_authorized'] is False


@pytest.mark.parametrize('case', ['ready', 'missing_budget', 'no_review'])
def test_pending_material_caller_prepares_only_current_protected_request(case, tmp_path, monkeypatch):
    import os

    from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublisherScope
    from app.infrastructure_automation.kubernetes.inventory_store import LocalInventoryStoreIntent
    from scripts.devcontainer import inventory_editor_material as material
    from scripts.devcontainer import inventory_publisher_activation as activation
    from scripts.devcontainer.inventory_editor_reviewer_confirmation import PendingReviewerRequest

    if os.geteuid() != 0:
        pytest.skip('ownership integration fixture requires isolated root')
    state = tmp_path / TARGET
    state.mkdir()
    pending = PendingReviewerRequest(LocalInventoryStoreIntent(
        2, 1, CLUSTER, 'kaori-automation', '10.233.64.0/18', '10.233.0.0/18',
    ), 10, 11, 42, 'b' * 64)
    calls = []
    budget = {'schema': 'kaori.login_budget.redis_acl.v1', 'budget_key': 'a' * 64, 'password': 'c' * 64}

    def read(root, name, mode, **_kwargs):
        if name == 'inventory-authentication-budget.json':
            if case == 'missing_budget':
                raise FileNotFoundError()
            return json.dumps(budget).encode(), NOW
        if name == 'postgres-bootstrap.env':
            return ('POSTGRES_PASSWORD=' + 'p' * 48 + '\nKAORI_RUNTIME_PASSWORD=' + 'r' * 48 + '\n').encode(), NOW
        raise AssertionError(name)

    class Connection:
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def cursor(self): return self
        def close(self): pass

    def observe(cursor, *, scope):
        assert scope == PublisherScope(CLUSTER, 2, 1, 1000, 1201)
        calls.append('observe')
        if case == 'no_review':
            raise ValueError('no current request')
        return pending

    def writer(*args, **kwargs):
        calls.append('writer')
        return {'scope': {'cluster': CLUSTER, 'connection': 2, 'provider_id': 1, 'web_uid': 1000, 'writer_uid': 1201},
                'enrollment_sha256': 'e'*64}

    def custody(root, **kwargs):
        assert kwargs['pending'] == pending and kwargs['budget'] == budget
        calls.append('custody')
        return {'signer': b'fixture'}, {'startup': b'fixture'}

    def prepare(root, **kwargs):
        assert kwargs['pending'] == pending and kwargs['owner'] is not None
        calls.append('install')

    monkeypatch.setattr(activation, 'read_protected', read)
    monkeypatch.setattr(activation, 'stage_local_material', writer)
    monkeypatch.setattr(material, 'observe_native_pending_review', observe)
    monkeypatch.setattr(material, 'prepare_installer_pending_custody', custody)
    monkeypatch.setattr(material, 'prepare_native_pending_review_installation', prepare)
    monkeypatch.setattr('psycopg2.connect', lambda **kw: Connection())
    args = dict(expected_target=TARGET, expected_image=IMAGE, db_version=4, key_mount=tmp_path/'key')
    if case == 'ready':
        activation.stage_existing_pending_material(state, state, _verified_activation_input(), **args)
        assert calls == ['observe', 'writer', 'custody', 'install']
    else:
        with pytest.raises((ValueError, OSError)):
            activation.stage_existing_pending_material(state, state, _verified_activation_input(), **args)
        assert 'install' not in calls and 'writer' not in calls


def test_exclusive_pending_activation_uses_candidate_only_for_isolated_services(tmp_path, monkeypatch):
    from scripts.devcontainer import portable_docker as transport

    verified = _verified_activation_input()
    tool_image = 'sha256:' + '9' * 64
    tool_revision = '8' * 40
    seen = []
    monkeypatch.setattr(transport, 'require_publisher_workspace_image',
                        lambda image, revision: seen.append((image, revision)))
    args = dict(
        command=['docker', 'compose'], verified=verified, target=TARGET, image=IMAGE, db_version=4,
        mode='plan', fragment=tmp_path / 'preview.json', pending=tmp_path / 'pending',
        started=tmp_path / 'started', compose_call=lambda _argv: 0,
        verify_material=lambda _plan: True, ready=lambda *_: True,
        exclusive_tool_image=tool_image, exclusive_tool_revision=tool_revision,
    )
    transport.activate_native_pending_inventory_services(**args)
    services = json.loads(args['fragment'].read_text())['services']
    assert 'workspace' not in services
    assert {service['image'] for service in services.values()} == {tool_image}
    auth = services['editor-inventory-pending-authentication']
    assert auth['entrypoint'][-1] == 'pending-authentication-exclusive'
    assert auth['environment']['KAORI_LOCAL_AUTHENTICATION_EXCLUSIVE_WORKSPACE_IMAGE'] == IMAGE
    assert (IMAGE, verified['installed_source']) in seen
    assert (tool_image, tool_revision) in seen
    args.update(mode='apply', fragment=tmp_path / 'apply.json')
    with pytest.raises(transport.TransportRefusal, match='guard'):
        transport.activate_native_pending_inventory_services(**args)
    assert not args['pending'].exists() and not args['started'].exists()


@pytest.mark.parametrize('case', ['valid', 'expired', 'checker-live', 'grant-changed', 'source-changed'])
def test_editor_dispatch_requires_committed_current_grant_and_stopped_checker(tmp_path, monkeypatch, case):
    from scripts.devcontainer import portable_docker as transport

    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    state = tmp_path / TARGET
    state.mkdir()
    scope = {**_verified_activation_input()['scope'], 'web_uid': 1000, 'writer_uid': 1201}
    grant = {'review_event': 12, 'fingerprint': 'd' * 64,
             'operation': '00000000-0000-0000-0000-000000000001', 'expires': 1200}
    record = {'schema': 'kaori.inventory.publisher.exclusive_dispatch.v1', 'target': TARGET,
              'installed_source': SOURCE, 'installed_image': IMAGE,
              'tooling_source': TOOL, 'tool_image': 'sha256:' + '9' * 64,
              'writer_id': '8' * 64, 'enrollment_sha256': 'e' * 64, 'scope': scope,
              'grant': grant, 'publication_authorized': False, 'execution_authorized': False}
    path = state / 'local-pending-publication-dispatch.verified'
    path.write_text(json.dumps(record))
    path.chmod(0o600)
    monkeypatch.setattr(transport.time, 'time', lambda: 1300 if case == 'expired' else 1100)
    monkeypatch.setattr(transport, 'require_publisher_workspace_image', lambda *_: None)
    monkeypatch.setattr(transport, '_activation_service_ready', lambda *_: True)
    monkeypatch.setattr(transport, 'verify_pending_writer_grant',
                        lambda *_: {**grant, 'review_event': 13} if case == 'grant-changed' else grant)

    def output(args, **_kwargs):
        if args[0] == 'git':
            return ('1' * 40 if case == 'source-changed' else TOOL) + '\n'
        if any('native-inventory-publisher' in item for item in args):
            return record['writer_id'] + '\n'
        return 'checker\n' if case == 'checker-live' else ''

    monkeypatch.setattr(transport.subprocess, 'check_output', output)
    result = transport.qualified_editor_dispatch_projection(TARGET)
    if case == 'valid':
        assert result == {'enrollment_sha256': 'e' * 64, 'installed_image': IMAGE}
    else:
        assert result is None


@pytest.mark.parametrize('origin,expected', [('false', False), ('true', True), ('0', False), ('1', True)])
@pytest.mark.parametrize('fail_grant', [False, True])
def test_exclusive_controller_stages_proof_then_starts_and_reconciles_grant(tmp_path, monkeypatch, fail_grant,
                                                                          origin, expected):
    from scripts.devcontainer import inventory_editor_overlap_observation as observe
    from scripts.devcontainer import portable_docker as transport

    state = tmp_path / TARGET
    state.mkdir()
    temp = tmp_path / 'compose'
    temp.mkdir()
    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    monkeypatch.setattr(transport, 'require_publisher_workspace_image', lambda *_: None)
    def read_metadata(project, image, installed, cluster, *, observer_image):
        assert observer_image == tool_image and image == IMAGE
        return {'verified': _verified_activation_input(), 'version': 4}

    monkeypatch.setattr(transport, 'qualified_activation_metadata', read_metadata)
    monkeypatch.setattr(transport, 'qualified_native_pending_material', lambda *_, **_kw: True)
    monkeypatch.setattr(transport, '_native_pending_service_ready', lambda *_: True)
    tool_image = 'sha256:' + '9' * 64
    workspace = '7' * 64
    children = dict(zip(transport.PENDING_DEV_SERVICES, (str(i) * 64 for i in range(1, 5)), strict=True))
    running = {}
    operations = []
    grant = {'review_event': 12, 'fingerprint': 'd' * 64,
             'operation': '00000000-0000-0000-0000-000000000001', 'expires': 1200}

    def read_grant(*_):
        operations.append('verified-grant')
        if fail_grant:
            raise transport.TransportRefusal('grant readback failed')
        return grant

    monkeypatch.setattr(transport, 'verify_pending_writer_grant', read_grant)

    def call(args):
        if 'create' in args:
            assert 'workspace' not in args
            running.update({cid: False for cid in children.values()})
            operations.append('create')
        elif 'up' in args:
            name = args[-1]
            assert 'stage-proof' in operations
            running[children[name]] = True
            operations.append(name)
            if name == transport.PENDING_DEV_SERVICES[-1]:
                running[children[transport.PENDING_DEV_SERVICES[1]]] = False
                running[children[transport.PENDING_DEV_SERVICES[2]]] = False
        return 0

    def run(args, **kwargs):
        assert args[0] == 'docker'
        action = args[1]
        if action == 'ps':
            service = args[-1].split('=', 2)[-1]
            cid = workspace if service == 'workspace' else children[service]
            output = cid + '\n' if service == 'workspace' or cid in running else ''
            return SimpleNamespace(stdout=output if kwargs.get('text') else output.encode(), returncode=0)
        if action == 'inspect':
            cid = args[-1]
            row = {'Id': cid, 'Image': IMAGE if cid == workspace else tool_image,
                   'State': {'Running': running.get(cid, False), 'ExitCode': 0},
                   'Config': {'Env': ['AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=' + origin] if cid == workspace else []}}
            return SimpleNamespace(stdout=json.dumps([row]).encode(), returncode=0)
        if action == 'run':
            if kwargs.get('input'):
                operations.append('stage-proof')
                output = b''
            elif args[args.index('--user') + 1] == '1203:1203':
                assert '--network' in args and 'none' in args and '--read-only' in args
                assert any('target=/authentication-startup,readonly' in part for part in args)
                operations.append('tls-owner-proof')
                output = ('d' * 64 + '\n').encode()
            else:
                assert args[args.index('--user') + 1] == '0:0'
                output = json.dumps({'request_fingerprint': 'c' * 64,
                                     'budget_key': 'a' * 64, 'redis_uri': 'fixture'}).encode()
            return SimpleNamespace(stdout=output, returncode=0)
        if action == 'stop':
            cid = args[-1]
            running[cid] = False
            operations.append('stop-' + cid[0])
            return SimpleNamespace(stdout=b'', returncode=0)
        raise AssertionError(action)

    def exclusive(**kwargs):
        assert kwargs['input_material']['origin_budget'] is expected
        operations.append('pause')
        try:
            return kwargs['work']({'schema': 'fixture'}, lambda: None)
        finally:
            assert kwargs['cleanup']()
            operations.append('resume')

    monkeypatch.setattr(transport.subprocess, 'run', run)
    monkeypatch.setattr(transport.subprocess, 'call', call)
    monkeypatch.setattr(observe, 'run_pending_authentication_exclusive', exclusive)
    args = dict(command=['docker', 'compose'], project=TARGET, image=IMAGE, installed=SOURCE,
                cluster=CLUSTER, tool_image=tool_image, tooling_source=TOOL, temporary=temp)
    if fail_grant:
        with pytest.raises(transport.TransportRefusal, match='grant readback'):
            transport.combine_exclusive_pending_activation(**args)
        assert not (state / 'local-pending-publication-dispatch.verified').exists()
        assert not any(running.values())
    else:
        assert transport.combine_exclusive_pending_activation(**args) == 0
        receipt = json.loads((state / 'local-pending-publication-dispatch.verified').read_text())
        assert receipt['grant'] == grant and receipt['writer_id'] == children[transport.PENDING_DEV_SERVICES[0]]
        assert receipt['publication_authorized'] is receipt['execution_authorized'] is False
        assert running[children[transport.PENDING_DEV_SERVICES[0]]]
    assert operations.index('tls-owner-proof') < operations.index('pause')
    assert operations.index('stage-proof') < operations.index(transport.PENDING_DEV_SERVICES[0])
    assert operations.index('stop-4') < operations.index('resume')


def test_pending_cli_preserves_canonical_project_name_on_writable_mount(monkeypatch):
    import io
    import os
    import sys
    from contextlib import nullcontext

    from scripts.devcontainer import inventory_publisher_activation as activation

    monkeypatch.setattr(os, 'getuid', lambda: 0)
    monkeypatch.setattr(sys, 'argv', [
        'activation', '--target', TARGET, '--source', SOURCE, '--tooling', TOOL,
        '--image', IMAGE, '--cluster', CLUSTER, '--plan-db-version', '4',
        '--expected-connection', '2', '--stage-editor-pending', '--prepare-authentication-budget',
    ])
    monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(b'-----BEGIN PUBLIC KEY-----\nfixture')))
    monkeypatch.setattr(Path, 'is_dir', lambda _: True)
    monkeypatch.setattr(Path, 'is_symlink', lambda _: False)
    monkeypatch.setattr(activation, '_open_global_lifecycle_lock', nullcontext)
    monkeypatch.setattr(activation, '_open_lifecycle_lock', lambda _: nullcontext())
    monkeypatch.setattr(activation, 'activation_inputs', lambda *a, **k: _verified_activation_input())
    captured = []
    monkeypatch.setattr(activation, 'stage_existing_pending_material',
                        lambda source, destination, *a, **k: captured.append((source, destination)))
    assert activation.main() == 0
    assert captured == [(Path('/kaori-state') / TARGET, Path('/kaori-publisher-target') / TARGET)]


def test_editor_enrollment_metadata_uses_tooling_image_not_original_dependency_image(monkeypatch):
    import json

    from scripts.devcontainer import portable_docker as transport

    tool_image = 'sha256:' + '9' * 64
    def readback(args, **kwargs):
        assert args[args.index('--entrypoint') + 2] == tool_image
        assert args[-4:] == [TARGET, IMAGE, SOURCE, CLUSTER]
        assert '--network' in args and 'none' in args and '--read-only' in args
        return SimpleNamespace(returncode=0, stdout=json.dumps({'version': 4}).encode())

    monkeypatch.setattr(transport.subprocess, 'run', readback)
    assert transport.qualified_activation_metadata(TARGET, IMAGE, SOURCE, CLUSTER, observer_image=tool_image) == {
        'version': 4,
    }


@pytest.mark.parametrize('entries', [
    ['AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=false', 'AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=true'],
    ['AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=unknown'], ['AUTH_LOGIN_ORIGIN_BUDGET_ENABLED='],
])
def test_login_origin_policy_refuses_duplicate_or_unqualified_values(entries):
    from scripts.devcontainer import portable_docker as transport

    with pytest.raises(transport.TransportRefusal, match='existing login origin policy unavailable'):
        transport.qualified_login_origin_policy(entries)


@pytest.mark.parametrize('case', ['docker_native', 'explicit_false', 'extra_cap', 'writable_readonly', 'duplicate_cap',
                                  'wrong_subpath', 'invalid_readonly'])
def test_pending_receiver_readiness_matches_native_docker_projection(case, monkeypatch):
    from types import SimpleNamespace

    from scripts.devcontainer import portable_docker as transport

    plan = transport.plan_pending_inventory_publication(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    service = 'editor-inventory-pending-grant-receiver'
    expected = plan['compose']['services'][service]
    mounts = []
    for item in expected['volumes']:
        mount = {'Type': 'volume', 'Source': transport.VOLUME, 'Target': item['target'],
                 'VolumeOptions': {'Subpath': item['volume']['subpath']}}
        if item['read_only'] or case == 'explicit_false':
            mount['ReadOnly'] = item['read_only']
        mounts.append(mount)
    caps = ['CAP_CHOWN']
    if case == 'extra_cap':
        caps.append('CAP_DAC_OVERRIDE')
    if case == 'duplicate_cap':
        caps.append('CHOWN')
    if case == 'writable_readonly':
        mounts[0].pop('ReadOnly', None)
    if case == 'wrong_subpath':
        mounts[0]['VolumeOptions']['Subpath'] = 'foreign'
    if case == 'invalid_readonly':
        mounts[0]['ReadOnly'] = None
    record = {'Image': IMAGE, 'State': {'Running': True},
              'Config': {'User': expected['user'], 'Entrypoint': expected['entrypoint']},
              'HostConfig': {'Mounts': mounts, 'ReadonlyRootfs': True, 'Privileged': False,
                             'NetworkMode': f'{TARGET}_default', 'PortBindings': {},
                             'CapDrop': ['ALL'], 'CapAdd': caps}}

    def run(args, **kwargs):
        if args[1] == 'ps':
            return SimpleNamespace(stdout='a'*64, returncode=0)
        if args[1] == 'inspect':
            return SimpleNamespace(stdout=json.dumps([record]), returncode=0)
        assert args[1] == 'exec'
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(transport.subprocess, 'run', run)
    result = transport._native_pending_service_ready(TARGET, IMAGE, service, plan)
    assert result is (case in ('docker_native', 'explicit_false'))


@pytest.mark.parametrize('case', ['valid', 'reviewer_started', 'receiver_running', 'restart', 'unknown_exit', 'wrong_image',
                                  'started_timeout', 'started_timeout_unknown_exit', 'started_timeout_running'])
def test_failed_launch_requires_all_exact_attempts_and_never_started_checker(case):
    from scripts.devcontainer import portable_docker as transport

    tool_image = 'sha256:' + '9' * 64
    plan = transport.plan_pending_inventory_publication(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )
    services = plan['compose']['services']
    services.update(transport.plan_pending_inventory_authentication(
        _verified_activation_input(), expected_target=TARGET, expected_image=IMAGE, db_version=4,
    )['compose']['services'])
    services[transport.PENDING_DEV_SERVICES[-1]]['entrypoint'][-1] = 'pending-authentication-exclusive'
    records = {}
    for index, service in enumerate(transport.PENDING_DEV_SERVICES):
        expected = services[service]
        never = index >= 2
        start = '0001-01-01T00:00:00Z' if never else '2026-12-23T02:51:14Z'
        end = '0001-01-01T00:00:00Z' if never else '2026-12-23T02:51:30Z'
        mounts = [{'Type': 'volume', 'Source': transport.VOLUME, 'Target': item['target'],
                   'VolumeOptions': {'Subpath': item['volume']['subpath']}, 'ReadOnly': item['read_only']}
                  for item in expected['volumes']]
        records[service] = {'Id': str(index+1)*64, 'Image': tool_image, 'RestartCount': 0,
                            'Config': {'User': expected['user'], 'Entrypoint': expected['entrypoint'],
                                       'Labels': {'com.docker.compose.project': TARGET, 'com.docker.compose.service': service}},
                            'State': {'Running': False, 'Paused': False, 'Restarting': False, 'OOMKilled': False,
                                      'Status': 'created' if never else 'exited', 'StartedAt': start,
                                      'FinishedAt': end, 'ExitCode': 137 if index == 1 else 0},
                            'HostConfig': {'Mounts': mounts, 'ReadonlyRootfs': True, 'Privileged': False,
                                           'NetworkMode': f'{TARGET}_default', 'PortBindings': {},
                                           'CapDrop': ['ALL'], 'CapAdd': expected.get('cap_add', [])}}
    if case.startswith('started_timeout'):
        # Actual X300 started-checker timeout: all four entered running state,
        # no successful decision/grant delivery, editor already resumed.
        starts = ('03:21:34', '03:21:44', '03:21:49', '03:21:55')
        ends = ('03:26:39', '03:26:37', '03:26:36', '03:26:27')
        for index, service in enumerate(transport.PENDING_DEV_SERVICES):
            records[service]['State'].update(
                Status='exited', StartedAt=f'2026-12-23T{starts[index]}Z',
                FinishedAt=f'2026-12-23T{ends[index]}Z', ExitCode=(0, 2, 2, 0)[index],
            )
        if case == 'started_timeout_unknown_exit':
            records[transport.PENDING_DEV_SERVICES[2]]['State']['ExitCode'] = 42
        elif case == 'started_timeout_running':
            records[transport.PENDING_DEV_SERVICES[3]]['State']['Running'] = True
    elif case == 'reviewer_started':
        records[transport.PENDING_DEV_SERVICES[2]]['State']['StartedAt'] = '2026-12-23T02:51:14Z'
    elif case == 'receiver_running':
        records[transport.PENDING_DEV_SERVICES[1]]['State']['Running'] = True
    elif case == 'restart':
        records[transport.PENDING_DEV_SERVICES[1]]['RestartCount'] = 1
    elif case == 'unknown_exit':
        records[transport.PENDING_DEV_SERVICES[1]]['State']['ExitCode'] = 42
    elif case == 'wrong_image':
        records[transport.PENDING_DEV_SERVICES[1]]['Image'] = IMAGE
    if case in ('valid', 'started_timeout'):
        evidence = transport.qualify_failed_launch_containers(records, project=TARGET, image=tool_image, services=services,
                                                             started_checker=case == 'started_timeout')
        assert set(evidence) == set(services)
        assert evidence[transport.PENDING_DEV_SERVICES[2]]['status'] == (
            'created' if case == 'valid' else 'exited'
        )
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.qualify_failed_launch_containers(records, project=TARGET, image=tool_image, services=services,
                                                       started_checker=case.startswith('started_timeout'))


@pytest.mark.parametrize('case', ['success', 'archive_failure', 'remove_failure', 'started_timeout',
                                  'started_timeout_archive_failure', 'started_timeout_unexpected_log',
                                  'started_timeout_tls_unknown', 'started_timeout_other_tls',
                                  'started_timeout_http_request', 'started_timeout_decision_exists'])
def test_failed_launch_archives_before_removing_only_qualified_stopped_ids(tmp_path, monkeypatch, case):
    import os
    import subprocess
    from types import SimpleNamespace

    from scripts.devcontainer import inventory_editor_overlap_observation as observe
    from scripts.devcontainer import portable_docker as transport

    state = tmp_path / TARGET
    state.mkdir()
    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    monkeypatch.setattr(transport, 'require_publisher_workspace_image', lambda *_: None)
    verified = _verified_activation_input()
    monkeypatch.setattr(transport, 'qualified_activation_metadata', lambda *_, **_kw: {'verified': verified, 'version': 4})
    original = 'sha256:' + '9'*64
    candidate = 'sha256:' + '8'*64
    receipt = {'schema': 'kaori.inventory.publisher.native_pending_start.v1', 'target': TARGET,
               'installed_source': SOURCE, 'image': IMAGE, 'enrollment_sha256': verified['enrollment_sha256'],
               'scope': {**verified['scope'], 'web_uid': 1000, 'writer_uid': 1201},
               'services': list(transport.PENDING_DEV_SERVICES), 'editor_dispatch_authorized': False,
               'publication_authorized': False, 'execution_authorized': False, 'exclusive_editor': True,
               'tool_image': original, 'tooling_source': TOOL}
    started = case.startswith('started_timeout')
    pending = state / ('local-pending-publication-activation.verified' if started else
                       'local-pending-publication-activation.pending')
    pending.write_text(json.dumps(receipt))
    pending.chmod(0o600)
    if os.geteuid() == 0:
        os.chown(pending, 1000, 1000)
    else:
        pytest.skip('protected owner fixture')
    ids = {name: str(i+1)*64 for i, name in enumerate(transport.PENDING_DEV_SERVICES)}
    ids['workspace'] = '7'*64
    evidence = {name: {'id': ids[name]} for name in transport.PENDING_DEV_SERVICES}
    monkeypatch.setattr(transport, 'qualify_failed_launch_containers', lambda *_, **_kw: evidence)
    monkeypatch.setattr(observe, '_exclusive_workspace_identity', lambda *_, **_kw: ('7'*64, IMAGE, 1, 'start', 0))
    seen = []
    removed = set()
    observed_log = []

    def run(args, **kwargs):
        if args[:2] == ['git', 'merge-base']:
            return SimpleNamespace(returncode=0)
        if args[1] == 'ps':
            key = args[-1].split('=', 2)[-1]
            output = '' if ids[key] in removed else ids[key]
        elif args[1] == 'inspect':
            output = json.dumps([{'Id': args[-1]}])
        elif args[1] == 'logs':
            logged = b''
            if started and args[-1] == ids[transport.PENDING_DEV_SERVICES[-1]]:
                logged = (b'[2026-12-23 03:21:59 +0000] [1] [INFO] Starting gunicorn 26.0.0\n'
                          b"[2026-12-23 03:21:59 +0000] [1] [ERROR] Control server error: [Errno 30] Read-only file system: '/.gunicorn'\n")
                if case in ('started_timeout_tls_unknown', 'started_timeout_other_tls'):
                    alert = (b'SSLV3_ALERT_CERTIFICATE_UNKNOWN] sslv3 alert certificate unknown'
                             if case == 'started_timeout_tls_unknown' else
                             b'SSLV3_ALERT_BAD_CERTIFICATE] sslv3 alert bad certificate')
                    logged += (b'[2026-12-23 05:00:20 +0000] [35] [WARNING] Invalid request from ip=127.0.0.1: [SSL: '
                               + alert + b' (_ssl.c:2581)\n')
                if case == 'started_timeout_http_request':
                    logged += b'127.0.0.1 - - "POST /inventory-review/session HTTP/1.1" 200 4\n'
                if case == 'started_timeout_unexpected_log':
                    logged += b'unqualified output\n'
                observed_log.append(logged)
            return SimpleNamespace(stdout=b'', stderr=logged)
        elif args[1] == 'run':
            if kwargs.get('input'):
                seen.append('archive')
                assert pending.exists() and (state/'failed-launch-cleanup.pending').exists()
                # Current contract: independent protected archive/DB proof is authority,
                # not interpretation of Authentication log text. Raw bytes stay private.
                if started:
                    import base64

                    private = json.loads(kwargs['input'])
                    assert base64.b64decode(private['authentication_log']) == observed_log[-1]
                    journal = json.loads((state/'failed-launch-cleanup.pending').read_text())
                    assert journal['authentication_log'] == {
                        'sha256': sha256(observed_log[-1]).hexdigest(), 'bytes': len(observed_log[-1]),
                    }
                    assert journal['sanitized_logs'] == {}
                if case in ('archive_failure', 'started_timeout_archive_failure', 'started_timeout_decision_exists'):
                    raise subprocess.CalledProcessError(42, args)
                output = ''
            else:
                output = '42'
        elif args[1] == 'rm':
            assert seen[0] == 'archive' and args[-1] != ids['workspace'] and len(args) == 3
            if case == 'remove_failure':
                raise subprocess.CalledProcessError(1, args)
            seen.append(args[-1])
            removed.add(args[-1])
            output = ''
        else:
            raise AssertionError(args)
        return SimpleNamespace(stdout=output if kwargs.get('text') else output.encode(), returncode=0)

    monkeypatch.setattr(transport.subprocess, 'run', run)
    monkeypatch.setattr(transport.subprocess, 'call', lambda *_, **_kw: 0)
    kwargs = dict(image=IMAGE, installed=SOURCE, cluster=CLUSTER, tool_image=candidate, tooling_source='a'*40)
    if case in ('archive_failure', 'remove_failure', 'started_timeout_archive_failure',
                'started_timeout_decision_exists'):
        with pytest.raises(subprocess.CalledProcessError):
            transport.reconcile_failed_pending_launch(TARGET, **kwargs)
        assert pending.exists() and (state/'failed-launch-cleanup.pending').exists()
        assert not removed
    else:
        assert transport.reconcile_failed_pending_launch(TARGET, **kwargs) == 0
        assert removed == {ids[name] for name in transport.PENDING_DEV_SERVICES}
        assert not pending.exists()
        assert (state/'failed-launch-receipts-42/cleanup.verified').exists()
        assert (state/'failed-launch-receipts-42'/pending.name).exists()
        if started:
            archived = json.loads((state/'failed-launch-receipts-42/cleanup.verified').read_text())
            assert archived['authentication_log'] == {
                'sha256': sha256(observed_log[-1]).hexdigest(), 'bytes': len(observed_log[-1]),
            }
            assert archived['sanitized_logs'] == {}


@pytest.mark.parametrize('case', ['valid', 'missing-budget', 'wrong-target'])
def test_canonical_review_projection_uses_one_existing_workspace_and_separate_reviewer(case):
    from scripts.devcontainer import portable_docker as transport
    from tests.unit.test_devcontainer_publisher_workspace_overlay import CHECKOUT, _workspace
    from tests.unit.test_devcontainer_publisher_workspace_overlay import TARGET as OVERLAY_TARGET

    workspace = _workspace()
    for mount in workspace['volumes']:
        if mount.get('volume', {}).get('subpath'):
            mount['volume']['subpath'] = mount['volume']['subpath'].replace(OVERLAY_TARGET, TARGET)
    if case != 'missing-budget':
        workspace['volumes'].append(transport.web_login_budget_overlap_fragment(TARGET)['services']['workspace']['volumes'][0])
    verified = _verified_activation_input()
    if case == 'wrong-target':
        verified['target'] = OVERLAY_TARGET
    if case != 'valid':
        with pytest.raises(ValueError):
            transport.plan_canonical_inventory_review(
                verified, expected_target=TARGET, expected_image=IMAGE, db_version=4,
                workspace=workspace, checkout=CHECKOUT, canonical_image=IMAGE,
            )
        return
    plan = transport.plan_canonical_inventory_review(
        verified, expected_target=TARGET, expected_image=IMAGE, db_version=4,
        workspace=workspace, checkout=CHECKOUT, canonical_image=IMAGE,
    )
    fragment = plan['workspace_fragment']
    mounts = {m['target']: m for m in json.loads(fragment.split('volumes: !override ', 1)[1])}
    services = plan['compose']['services']
    assert set(services) == {'native-inventory-publisher', 'editor-inventory-pending-reviewer',
                             'editor-inventory-pending-grant-receiver'}
    reviewer = services['editor-inventory-pending-reviewer']
    assert reviewer['entrypoint'][-1] == 'pending-decision-canonical-publication'
    assert reviewer['environment']['KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW'] == '1'
    assert all('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW' not in svc['environment']
               for name, svc in services.items() if name != 'editor-inventory-pending-reviewer')
    assert 'scripts.devcontainer.inventory_editor_launch:create_canonical_inventory_review_app' in fragment
    assert CHECKOUT not in fragment
    assert mounts['/run/kaori/startup/integration-keyring.json']['volume']['subpath'] == (
        f'{TARGET}/startup/integration-keyring.json'
    )
    assert mounts['/run/kaori/inventory-authentication/canonical-session.json']['read_only']
    proof_db = '/run/kaori/inventory-authentication/canonical-proof-db.json'
    assert mounts[proof_db]['read_only']
    assert mounts[proof_db]['volume']['subpath'].endswith('/canonical-authority/canonical-proof-db.json')
    assert all(proof_db not in [m['target'] for m in svc['volumes']] for svc in services.values())
    ca = mounts['/run/kaori/postgres-ca.crt']
    assert ca['read_only'] is True
    assert ca['volume']['subpath'] == f"{TARGET}/inventory-publisher/{verified['enrollment_sha256']}/trust/postgres-ca.crt"
    socket = '/run/kaori/editor-inventory-decision'
    reviewer_mount = next(m for m in reviewer['volumes'] if m['target'] == socket)
    assert mounts[socket]['volume']['subpath'] == reviewer_mount['volume']['subpath']
    assert mounts[socket]['read_only'] and not reviewer_mount['read_only']
    assert all('integration-keyring.json' not in m['target'] for svc in services.values() for m in svc['volumes'])
    assert '/run/kaori/editor-pending-signer' not in mounts
    assert '/run/kaori/inventory-publication-identity/publisher.pem' not in mounts
    assert plan['publication_authorized'] is plan['execution_authorized'] is False

@pytest.mark.parametrize('case', ['approved', 'timeout', 'start-failure', 'guard-drift', 'restore-failure', 'maker-timeout', 'grant-drift'])
def test_canonical_review_transition_preserves_rollback_and_never_publishes(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    pending = tmp_path / 'pending'
    verified = tmp_path / 'verified'
    events = []

    def step(name):
        events.append(name)
        if case == 'start-failure' and name == 'start':
            raise transport.TransportRefusal('startup failed')
        if case == 'guard-drift' and name == 'guard':
            raise transport.TransportRefusal('listener changed')
        return True

    def await_decision():
        step('decision')
        if case == 'timeout':
            raise transport.TransportRefusal('window expired')
        return {'review_event': 42, 'operation': 'op', 'fingerprint': 'fp'}

    def await_grant(decision):
        assert decision == {'review_event': 42, 'operation': 'op', 'fingerprint': 'fp'}
        assert ('restore', None) in events and ('verify', None) in events
        step('grant')
        if case == 'maker-timeout':
            raise transport.TransportRefusal('maker was not ready')
        return {**decision, 'review_event': 43 if case == 'grant-drift' else 42, 'expires': 999}

    def restore(grant):
        events.append(('restore', grant))
        return case != 'restore-failure' or grant is None

    args = dict(
        pending=pending, verified=verified, receipt={'target': TARGET, 'publication_authorized': False},
        stage=lambda: step('stage'), switch=lambda: step('switch'), guard=lambda: step('guard'),
        start=lambda: step('start'), await_decision=await_decision, await_grant=await_grant,
        shutdown=lambda keep_writer: step(('shutdown', keep_writer)),
        restore=restore, verify_restored=lambda grant: step(('verify', grant)),
    )
    if case == 'approved':
        grant = {'review_event': 42, 'operation': 'op', 'fingerprint': 'fp', 'expires': 999}
        assert transport.run_canonical_inventory_review_transaction(**args) == grant
        assert not pending.exists() and verified.exists()
        assert events == ['stage', 'switch', 'guard', 'start', 'guard', 'decision', 'guard',
                          ('restore', None), ('verify', None), 'grant', ('shutdown', True),
                          ('restore', grant), ('verify', grant)]
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.run_canonical_inventory_review_transaction(**args)
        if case == 'restore-failure':
            assert not pending.exists() and verified.exists()
            assert ('shutdown', True) in events
        else:
            assert ('shutdown', False) in events and ('restore', None) in events


@pytest.mark.parametrize('case', ['valid', 'unsigned', 'pending', 'wrong-image', 'decision-drift', 'symlink'])
def test_canonical_transport_requires_existing_signed_workspace_receipt(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    decision = tmp_path / 'publisher-workspace-switch-decision.json'
    decision.write_bytes(b'fixture-signed-decision')
    decision.chmod(0o444)
    receipt = tmp_path / 'publisher-web-switch.verified'
    digest = sha256(decision.read_bytes()).hexdigest()
    fingerprint = 'c' * 64
    candidate = 'sha256:' + 'd' * 64
    payload = f'{SOURCE} {TOOL} {CLUSTER} {candidate} {fingerprint} signed-v1:{digest}'
    if case == 'unsigned':
        payload = payload.split(' signed-v1:')[0]
    if case == 'wrong-image':
        candidate = IMAGE
    receipt.write_text(payload + chr(10))
    receipt.chmod(0o600)
    if case == 'pending':
        (tmp_path / 'publisher-web-switch.pending').touch()
    if case == 'decision-drift':
        decision.chmod(0o600)
        decision.write_bytes(b'different-decision')
        decision.chmod(0o444)
    if case == 'symlink':
        receipt.rename(tmp_path / 'elsewhere')
        receipt.symlink_to(tmp_path / 'elsewhere')
    assert transport.qualified_canonical_switch_receipt(
        tmp_path, installed=SOURCE, revision=TOOL, cluster=CLUSTER, image=candidate, fingerprint=fingerprint,
    ) is (case == 'valid')


@pytest.mark.parametrize('case', [
    'valid', 'compose-short-volumes', 'foreign-short-volume', 'duplicate-short-volume',
    'wrong-command', 'wrong-image', 'foreign-mount', 'extra-bind', 'foreign-port',
])
def test_canonical_failed_workspace_restore_requires_exact_projection(case):
    from scripts.devcontainer import inventory_editor_overlap_observation as observer
    from scripts.devcontainer import portable_docker as transport

    volume_names = {'private': {'name': transport.VOLUME}}
    mounts = [{'source': 'private', 'target': '/run/kaori/editor-inventory-decision',
               'read_only': True, 'volume': {'subpath': f'{TARGET}/fixture'}}]
    command = list(observer._COMMAND)
    command[4] = 'scripts.devcontainer.inventory_editor_launch:create_canonical_inventory_review_app'
    record = {
        'Image': IMAGE, 'Config': {'Cmd': command, 'User': '1000:1000', 'Labels': {
            'com.docker.compose.project': TARGET, 'com.docker.compose.service': 'workspace',
        }},
        'HostConfig': {'ReadonlyRootfs': True, 'Privileged': False, 'PortBindings': observer._PORT,
                       'NetworkMode': f'{TARGET}_default', 'Mounts': [
                           {'Type': 'volume', 'Target': mounts[0]['target'], 'Source': transport.VOLUME,
                            'ReadOnly': True, 'VolumeOptions': {'Subpath': f'{TARGET}/fixture'}},
                       ]},
    }
    if case in ('compose-short-volumes', 'foreign-short-volume', 'duplicate-short-volume'):
        for key, target in (
            ('kaori_instance_data', '/workspace/kaori/instance'),
            ('kaori_node_modules', '/workspace/kaori/node_modules'),
        ):
            volume_names[key] = {'name': f'{TARGET}_{key}'}
            mounts.append({'type': 'volume', 'source': key, 'target': target})
        record['HostConfig']['Binds'] = [
            f'{TARGET}_kaori_instance_data:/workspace/kaori/instance:rw',
            f'{TARGET}_kaori_node_modules:/workspace/kaori/node_modules:rw',
        ]
        record['Mounts'] = [
            {'Type': 'volume', 'Name': f'{TARGET}_kaori_instance_data',
             'Destination': '/workspace/kaori/instance', 'RW': True},
            {'Type': 'volume', 'Name': f'{TARGET}_kaori_node_modules',
             'Destination': '/workspace/kaori/node_modules', 'RW': True},
        ]
        if case == 'foreign-short-volume':
            record['HostConfig']['Binds'][0] = '/foreign:/workspace/kaori/instance:rw'
        elif case == 'duplicate-short-volume':
            record['HostConfig']['Binds'].append(record['HostConfig']['Binds'][0])
    elif case == 'wrong-command':
        record['Config']['Cmd'] = observer._COMMAND
    elif case == 'wrong-image':
        record['Image'] = 'sha256:' + 'a' * 64
    elif case == 'foreign-mount':
        record['HostConfig']['Mounts'][0]['VolumeOptions']['Subpath'] = 'other/fixture'
    elif case == 'extra-bind':
        record['HostConfig']['Mounts'].append({'Type': 'bind', 'Target': '/workspace/kaori'})
    elif case == 'foreign-port':
        record['HostConfig']['PortBindings'] = {'5000/tcp': [{'HostIp': '0.0.0.0', 'HostPort': '5443'}]}
    assert transport.qualified_canonical_workspace_restore(
        record, project=TARGET, image=IMAGE, mounts=mounts, volume_names=volume_names,
    ) is (case in ('valid', 'compose-short-volumes'))




@pytest.mark.parametrize('mode', ['normal', 'canonical', 'foreign'])
def test_canonical_recovery_accepts_only_a_qualified_listener(mode):
    from scripts.devcontainer import portable_docker as transport

    def listener(*, canonical):
        if mode == ('canonical' if canonical else 'normal'):
            return ('exact-listener',)
        raise ValueError('unqualified listener')

    if mode == 'foreign':
        with pytest.raises(ValueError):
            transport.canonical_recovery_listener(listener)
    else:
        assert transport.canonical_recovery_listener(listener) == (mode == 'canonical', ('exact-listener',))


@pytest.mark.parametrize('case', ['valid', 'history-denied', 'restore-denied', 'wrong-receipt', 'changed-container'])
def test_recover_expired_canonical_review_preserves_receipt(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    state = tmp_path
    pending = state / 'local-pending-publication-activation.pending'
    receipt = {'schema': 'kaori.inventory.publisher.canonical_pending_start.v1', 'target': TARGET,
               'publication_authorized': False, 'execution_authorized': False}
    stored = {**receipt, 'target': 'foreign'} if case == 'wrong-receipt' else receipt
    raw = json.dumps(stored).encode()
    pending.write_bytes(raw)
    pending.chmod(0o600)
    snapshot = {'native-inventory-publisher': {'id': '1' * 64, 'exit': 0}}
    calls = []
    def qualify():
        calls.append('qualify')
        if case == 'changed-container' and calls.count('qualify') >= 2:
            return {'changed': {}}
        return snapshot

    def history():
        calls.append('history')
        return None if case == 'history-denied' else 2181

    def restore():
        calls.append('restore')
        return case != 'restore-denied'

    def remove(evidence):
        assert evidence == snapshot
        calls.append('remove')
        return True

    args = dict(state=state, receipt=receipt, qualify=qualify, history=history, restore=restore,
                remove=remove)
    if case == 'valid':
        assert transport.recover_expired_canonical_review(**args) == 0
        assert calls == ['qualify', 'history', 'qualify', 'restore', 'qualify', 'remove']
        assert not pending.exists()
        assert (state / 'failed-launch-receipts-2181' / pending.name).read_bytes() == raw
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.recover_expired_canonical_review(**args)
        assert pending.read_bytes() == raw
        assert 'remove' not in calls



@pytest.mark.parametrize('case', ['valid', 'missing-archive', 'wrong-archive', 'unverified-archive', 'changed-container'])
def test_canonical_recovery_archives_preswitch_orphan_only_after_prior_verified_cleanup(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    pending = tmp_path / 'local-pending-publication-activation.pending'
    receipt = {'schema': 'kaori.inventory.publisher.canonical_pending_start.v1', 'target': TARGET,
               'publication_authorized': False, 'execution_authorized': False}
    raw = json.dumps(receipt).encode()
    pending.write_bytes(raw)
    pending.chmod(0o600)
    archive = tmp_path / 'failed-launch-receipts-2218'
    if case != 'missing-archive':
        archive.mkdir(mode=0o700)
        archived = archive / pending.name
        archived.write_bytes(raw if case != 'wrong-archive' else b'{}')
        archived.chmod(0o600)
        if case != 'unverified-archive':
            checked = archive / 'cleanup.verified'
            checked.write_text(json.dumps({
                'schema': 'kaori.inventory.canonical_failed_launch.v1', 'request_event': 2218,
                'activation_sha256': transport.hashlib.sha256(raw).hexdigest(),
                'containers': {'native-inventory-publisher': {'id': '1'*64, 'exit': 0}},
            }))
            checked.chmod(0o600)
    calls = []
    def qualify():
        calls.append('qualify')
        if case == 'changed-container' and len(calls) > 1:
            return {'foreign': {}}
        return {}
    def remove(evidence):
        assert evidence == {}
        calls.append('remove')
        return True
    args = dict(state=tmp_path, receipt=receipt, qualify=qualify, history=lambda: 2218,
                restore=lambda: True, remove=remove)
    if case == 'valid':
        assert transport.recover_expired_canonical_review(**args) == 0
        assert not pending.exists()
        assert (archive / pending.name).read_bytes() == raw
        assert (tmp_path / 'failed-launch-receipts-2218-prestart' / pending.name).read_bytes() == raw
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.recover_expired_canonical_review(**args)
        assert pending.read_bytes() == raw
        assert 'remove' not in calls

def test_existing_signed_lifecycle_is_canonical_review_entry_not_legacy_authentication():
    root = Path(__file__).resolve().parents[2]
    lifecycle = (root / 'scripts/devcontainer/lifecycle.sh').read_text()
    transport = (root / 'scripts/devcontainer/fresh-compose.sh').read_text()
    activation = lifecycle.split('  inventory-publisher-activation-plan|inventory-publisher-activate)', 1)[1]
    canonical = activation.split('read_verified_publisher_runtime_source || abort', 1)[1].split('activation_receipt=', 1)[0]
    assert 'publisher-canonical-enrollment-check' in canonical
    assert 'publisher-canonical-review "$enrollment_image"' in canonical
    assert '"$exclusive_tool_image" = "$candidate"' in canonical
    assert 'read_verified_publisher_runtime_source' in canonical
    assert 'publisher-exclusive-review' not in canonical
    selected = transport.split('if [[ "$1" = publisher-canonical-review ]]; then', 1)[1].split(
        'if [[ "$1" = publisher-exclusive-review ]]; then', 1
    )[0]
    assert 'flock -n 8 && flock -n 9' in selected
    assert 'KAORI_PORTABLE_PENDING_PUBLICATION="canonical ' in selected


def test_existing_canonical_installer_drives_one_review_and_restores_publisher(tmp_path, monkeypatch):
    from scripts.devcontainer import inventory_editor_overlap_observation as observer
    from scripts.devcontainer import portable_docker as transport
    from tests.unit.test_devcontainer_publisher_workspace_overlay import CHECKOUT, _workspace
    from tests.unit.test_devcontainer_publisher_workspace_overlay import TARGET as OVERLAY_TARGET

    state = tmp_path / TARGET
    state.mkdir()
    temporary = tmp_path / 'compose'
    temporary.mkdir()
    candidate = 'sha256:' + '9' * 64
    verified = _verified_activation_input()
    workspace = _workspace()
    for mount in workspace['volumes']:
        if mount.get('volume', {}).get('subpath'):
            mount['volume']['subpath'] = mount['volume']['subpath'].replace(OVERLAY_TARGET, TARGET)
    workspace['volumes'].append(transport.web_login_budget_overlap_fragment(TARGET)['services']['workspace']['volumes'][0])
    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    monkeypatch.setattr(transport, 'qualified_activation_metadata', lambda *a, **k: {'verified': verified, 'version': 4})
    monkeypatch.setattr(transport, 'qualified_canonical_switch_receipt', lambda *a, **k: True)
    monkeypatch.setattr(transport, 'require_publisher_workspace_image', lambda *a: None)
    monkeypatch.setattr(transport, 'web_login_budget_overlap_available', lambda *a: True)
    monkeypatch.setattr(transport, 'workspace_model', lambda *a, **k: {
        'services': {'workspace': workspace}, 'volumes': {},
    })
    monkeypatch.setattr(transport, 'qualified_native_pending_material', lambda *a, **k: True)
    monkeypatch.setattr(transport, 'qualified_pending_service_projection', lambda *a, **k: True)
    monkeypatch.setattr(transport, 'qualified_canonical_workspace_restore', lambda *a, **k: True)
    monkeypatch.setattr(transport, '_native_pending_service_ready', lambda *a, **k: True)
    monkeypatch.setattr(transport, '_activation_service_ready', lambda *a, **k: True)
    decision = {'review_event': 42, 'operation': 'df78984f-e604-4c61-b339-3f5e5a5fc190', 'fingerprint': 'd' * 64}
    grant = {**decision, 'expires': 123456789}
    monkeypatch.setattr(transport, 'verify_pending_writer_grant', lambda *a, **k: grant)
    monkeypatch.setattr(transport.time, 'sleep', lambda _: None)

    events = []
    services = {}
    original_id, canonical_id, restored_id, published_id = ('1' * 64, '2' * 64, '3' * 64, 'a' * 64)
    services['workspace'] = [original_id, True]
    phase = 'normal'

    def record(name):
        cid, running = services[name]
        return {'Id': cid, 'Config': {}, 'HostConfig': {'PortBindings': observer._PORT if name == 'workspace' else {}},
                'State': {'Running': running, 'ExitCode': 0}}

    def checked(argv, **kwargs):
        if argv[-4:] == ['config', '--no-env-resolution', '--format', 'json']:
            return b'{}'
        if argv[:2] == ['docker', 'ps']:
            if '--filter' in argv:
                name = argv[-1].split('=')[-1]
                return services[name][0] + chr(10) if name in services else ''
            return chr(10).join(cid for cid, running in services.values() if running)
        if argv[:2] == ['docker', 'inspect']:
            return json.dumps([record(name) for name in services if services[name][0] in argv])
        if argv[:2] == ['docker', 'top']:
            return 'fixture process'
        if argv[:2] == ['docker', 'exec']:
            if 'observe_pending_review_expiry' in argv[-1]:
                from datetime import UTC, datetime, timedelta

                assert argv[2] == services[transport.PENDING_DEV_SERVICES[1]][0]
                assert services[transport.PENDING_DEV_SERVICES[2]][1] is False
                events.append('read_deadline')
                return (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
            if 'decision.sock' in argv[-1]:
                assert phase == 'canonical'
                events.append('decision_closed')
                return 'closed'
            if 'observe_committed_pending_dispatch' in argv[-1]:
                assert phase == 'canonical' and events[-1] == 'decision_closed'
                events.append('review_readback')
                return json.dumps(decision)
            if argv[-1] == observer._KEYRING_STAT:
                return '1 2 3 4'
            if observer._MATERIAL_STAT in argv:
                return 'a' * 64 + ' 1 2 3 4'
            return ''
        if argv[:2] == ['docker', 'kill']:
            assert argv[2] == '--signal=USR1' and phase == 'restored'
            assert argv[-1] == services[transport.PENDING_DEV_SERVICES[2]][0]
            events.append('maker_ready_signal')
            for svc in transport.PENDING_DEV_SERVICES[1:3]:
                services[svc][1] = False
            return ''
        if argv[:2] == ['docker', 'stop']:
            for name, item in services.items():
                if item[0] == argv[-1]:
                    item[1] = False
                    events.append(('stop', name))
                    return ''
        raise AssertionError(argv)

    def call(argv, **kwargs):
        nonlocal phase
        if 'config' in argv:
            return 0
        if argv[:2] == ['docker', 'run']:
            events.append('stage')
            return 0
        if argv[-1] == 'workspace':
            if phase == 'normal':
                services['workspace'] = [canonical_id, True]
                phase = 'canonical'
                events.append('switch')
            elif phase == 'canonical':
                services['workspace'] = [restored_id, True]
                phase = 'restored'
                events.append('restore')
            else:
                assert phase == 'restored' and 'maker_ready_signal' in events
                assert (state / 'local-pending-publication-activation.verified').is_file()
                services['workspace'] = [published_id, True]
                phase = 'published'
                events.append('publish_projection')
            return 0
        if 'create' in argv:
            name = argv[-1]
            services[name] = [str(len(services) + 3) * 64, False]
            events.append(('create', name))
            return 0
        if 'up' in argv:
            name = argv[-1]
            services[name][1] = True
            events.append(('start', name))
            return 0
        raise AssertionError(argv)

    def qualify(row, *, canonical_enrollment=None, publication_enrollment=None, **kwargs):
        if (canonical_enrollment is not None) != (phase == 'canonical'):
            raise ValueError('wrong fixture phase')
        if (publication_enrollment is not None) != (phase == 'published'):
            raise ValueError('wrong publication fixture phase')
        return (row['Id'], 'start', 0, 123, False, 1000, '4')

    monkeypatch.setattr(observer, '_qualify_workspace', qualify)
    monkeypatch.setattr(transport.subprocess, 'check_output', checked)
    monkeypatch.setattr(transport.subprocess, 'call', call)
    assert transport.combine_canonical_pending_activation(
        ['docker', 'compose'], TARGET, CHECKOUT, CHECKOUT, image=IMAGE, installed=SOURCE,
        cluster=CLUSTER, canonical_image=candidate, revision=TOOL, fingerprint='c' * 64,
        issuer_authority=False, temporary=temporary,
    ) == 0
    assert events[:2] == ['stage', 'switch']
    assert [event[1] for event in events if isinstance(event, tuple) and event[0] == 'start'] == list(
        transport.PENDING_DEV_SERVICES[:3]
    )
    assert events.index('read_deadline') < events.index(('start', transport.PENDING_DEV_SERVICES[2]))
    assert events.index('review_readback') < events.index('restore') < events.index('maker_ready_signal')
    assert events[-1] == 'publish_projection'
    assert transport.PENDING_DEV_SERVICES[-1] not in services
    assert services[transport.PENDING_DEV_SERVICES[0]][1] is True
    receipt = json.loads((state / 'local-pending-publication-activation.verified').read_text())
    assert receipt['grant'] == grant and receipt['publication_authorized'] is False


@pytest.mark.parametrize('case', ['missing', 'existing', 'drift'])
def test_existing_budget_projection_never_rotates_or_exposes_redis_password(tmp_path, monkeypatch, case):
    import json

    from scripts.devcontainer import portable_docker as transport

    state = tmp_path / TARGET
    for directory in (state, state / 'startup', state / 'redis'):
        directory.mkdir(mode=0o700)
    auth = {'schema': 'kaori.login_budget.redis_acl.v1', 'budget_key': 'a' * 64, 'password': 'b' * 64}
    for path, data in ((state / 'redis/inventory-authentication-budget.json', auth),
                       (state / 'startup/redis-clients.json', {'version': 4})):
        path.write_text(json.dumps(data))
        path.chmod(0o600)
    expected = {'version': 4, 'material': {'schema': 'kaori.login_budget.overlap.v1', 'budget_key': 'a' * 64}}
    dest = state / 'startup/login-budget-overlap.json'
    if case != 'missing':
        dest.write_text(json.dumps(expected if case == 'existing' else {'version': 5}))
        dest.chmod(0o600)
    monkeypatch.setattr(transport, 'PARENT', tmp_path)
    if case == 'drift':
        with pytest.raises(transport.TransportRefusal):
            transport.prepare_existing_web_budget_overlap(TARGET)
        assert json.loads(dest.read_text()) == {'version': 5}
    else:
        transport.prepare_existing_web_budget_overlap(TARGET)
        assert json.loads(dest.read_text()) == expected
        assert dest.stat().st_mode & 0o777 == 0o600
    assert json.loads((state / 'redis/inventory-authentication-budget.json').read_text()) == auth


@pytest.mark.parametrize('case', ['successor', 'wrong-digest', 'pending', 'symlink'])
def test_canonical_transport_resolves_exact_successor_decision_without_replacing_original(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    original = tmp_path / 'publisher-workspace-switch-decision.json'
    original.write_bytes(b'original-signed-decision')
    original.chmod(0o444)
    raw = b'successor-signed-decision'
    digest = sha256(raw).hexdigest()
    decision = tmp_path / f'publisher-workspace-switch-decision.{digest}.json'
    decision.write_bytes(raw if case != 'wrong-digest' else b'wrong')
    decision.chmod(0o444)
    receipt = tmp_path / 'publisher-web-switch.verified'
    fingerprint = 'e' * 64
    receipt.write_text(f'{SOURCE} {TOOL} {CLUSTER} {IMAGE} {fingerprint} signed-v1:{digest}\n')
    receipt.chmod(0o600)
    if case == 'pending':
        (tmp_path / 'publisher-web-switch.pending').touch()
    if case == 'symlink':
        decision.rename(tmp_path / 'elsewhere')
        decision.symlink_to(tmp_path / 'elsewhere')
    assert transport.qualified_canonical_switch_receipt(
        tmp_path, installed=SOURCE, revision=TOOL, cluster=CLUSTER, image=IMAGE, fingerprint=fingerprint,
    ) is (case == 'successor')
    assert original.read_bytes() == b'original-signed-decision'


@pytest.mark.parametrize('case', ['qualified', 'history-denied', 'unqualified', 'restore-denied', 'changed-container'])
def test_first_canonical_failure_before_sidecars_preserves_undecided_receipt(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    pending = tmp_path / 'local-pending-publication-activation.pending'
    receipt = {'schema': 'kaori.inventory.publisher.canonical_pending_start.v1', 'target': TARGET,
               'publication_authorized': False, 'execution_authorized': False}
    raw = json.dumps(receipt).encode()
    pending.write_bytes(raw)
    pending.chmod(0o600)
    calls = []

    def qualify():
        calls.append('qualify')
        return {'foreign': {}} if case == 'changed-container' and calls.count('qualify') > 1 else {}

    def remove(evidence):
        assert evidence == {}
        calls.append('remove')
        return True

    args = dict(state=tmp_path, receipt=receipt, qualify=qualify,
                history=lambda: None if case == 'history-denied' else 2273,
                restore=lambda: case != 'restore-denied', remove=remove,
                qualify_first_pre_sidecar=lambda: case != 'unqualified')
    if case == 'qualified':
        assert transport.recover_expired_canonical_review(**args) == 0
        archive = tmp_path / 'failed-launch-receipts-2273'
        assert (archive / pending.name).read_bytes() == raw
        assert json.loads((archive / 'cleanup.verified').read_text())['containers'] == {}
        assert not pending.exists()
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.recover_expired_canonical_review(**args)
        assert pending.read_bytes() == raw
        assert 'remove' not in calls


@pytest.mark.parametrize('case', ['exact', 'no_pending', 'wrong_checkout', 'non_descendant', 'bad_image'])
def test_expired_canonical_recovery_qualifies_only_exact_descendant_tooling(case, tmp_path, monkeypatch):
    from scripts.devcontainer import portable_docker as transport

    original, revision = '1'*40, '2'*40
    image = 'sha256:' + '3'*64
    pending = tmp_path / 'local-pending-publication-activation.pending'
    if case != 'no_pending':
        pending.write_text('{}')
    calls = []

    def verify(candidate, source):
        calls.append((candidate, source))
        if case == 'bad_image':
            raise ValueError('unqualified image')

    monkeypatch.setattr(transport, 'require_publisher_workspace_image', verify)
    monkeypatch.setattr(transport.subprocess, 'check_output', lambda *a, **kw: (
        '4'*40 if case == 'wrong_checkout' else revision))
    monkeypatch.setattr(transport.subprocess, 'call', lambda *a, **kw: int(case == 'non_descendant'))
    if case == 'exact':
        assert transport.qualified_canonical_recovery_tool(pending, original=original,
                                                          image=image, revision=revision) == image
        assert calls == [(image, revision)]
    else:
        with pytest.raises(ValueError):
            transport.qualified_canonical_recovery_tool(pending, original=original, image=image, revision=revision)


@pytest.mark.parametrize('case', ['valid', 'active', 'history-denied', 'changed-history', 'restore-denied', 'dispatch', 'ambiguous', 'changed-receipt'])
def test_recover_expired_committed_canonical_publication(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    verified = tmp_path / 'local-pending-publication-activation.verified'
    grant = {'review_event': 17, 'fingerprint': 'a' * 64,
             'operation': '8f91b9a7-80fc-4cfe-b034-b0884fe8acbb',
             'expires': int(transport.time.time()) + (600 if case == 'active' else -600)}
    receipt = {'schema': 'kaori.inventory.publisher.canonical_pending_start.v1', 'target': TARGET,
               'publication_authorized': False, 'execution_authorized': False}
    raw = json.dumps({**receipt, 'grant': grant}).encode()
    verified.write_bytes(raw)
    verified.chmod(0o600)
    if case == 'dispatch':
        (tmp_path / 'local-pending-publication-dispatch.verified').touch()
    if case == 'ambiguous':
        (tmp_path / 'local-pending-publication-activation.pending').touch()
    evidence = {'native-inventory-publisher': {'id': '1' * 64, 'exit': 255}}
    calls = []

    def history(observed_grant):
        assert observed_grant == grant
        calls.append('history')
        if case == 'history-denied' or (case == 'changed-history' and calls.count('history') > 1):
            return None
        return 12

    def restore():
        calls.append('restore')
        if case == 'changed-receipt':
            verified.write_bytes(b'{}')
        return case != 'restore-denied'

    def remove(observed):
        calls.append('remove')
        assert observed == evidence
        return True

    args = dict(state=tmp_path, receipt=receipt, qualify=lambda: evidence,
                committed_history=history, restore=restore, remove=remove)
    if case == 'valid':
        assert transport.recover_expired_canonical_review(**args) == 0
        archive = tmp_path / 'failed-launch-receipts-12'
        assert (archive / verified.name).read_bytes() == raw
        assert json.loads((archive / 'cleanup.verified').read_text())['activation_sha256'] == transport.hashlib.sha256(raw).hexdigest()
        assert not verified.exists()
        assert calls == ['history', 'restore', 'history', 'remove']
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.recover_expired_canonical_review(**args)
        assert verified.exists()
        assert 'remove' not in calls


@pytest.mark.parametrize('case', ['pending', 'committed', 'both', 'dispatch', 'no-tool'])
def test_canonical_recovery_selects_only_one_qualified_receipt(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    pending = tmp_path / 'local-pending-publication-activation.pending'
    verified = tmp_path / 'local-pending-publication-activation.verified'
    if case in ('pending', 'both'):
        pending.touch()
    if case in ('committed', 'both', 'dispatch', 'no-tool'):
        verified.touch()
    if case == 'dispatch':
        (tmp_path / 'local-pending-publication-dispatch.verified').touch()
    if case in ('pending', 'committed'):
        assert transport.canonical_recovery_receipt(tmp_path, has_recovery_tool=True) == (
            pending if case == 'pending' else verified,
            case == 'committed',
        )
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.canonical_recovery_receipt(tmp_path, has_recovery_tool=case != 'no-tool')


@pytest.mark.parametrize('case', ['empty', 'socket', 'attempted', 'foreign', 'wrong-mode'])
def test_expired_committed_socket_only_accepts_exact_stale_socket(tmp_path, case):
    import socket

    from scripts.devcontainer.inventory_editor_material import observe_expired_publisher_socket

    path = tmp_path / 'socket'
    path.mkdir(mode=0o750)
    if case in ('socket', 'wrong-mode'):
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(path / 'publisher.sock'))
            (path / 'publisher.sock').chmod(0o660 if case == 'socket' else 0o666)
    elif case == 'attempted':
        (path / ('a' * 36 + '.attempted')).touch()
    elif case == 'foreign':
        (path / 'publisher.sock').touch()
    uid = path.stat().st_uid
    if case in ('empty', 'socket'):
        result = observe_expired_publisher_socket(path, uid=uid)
        if case == 'empty':
            assert result is None
        else:
            info = (path / 'publisher.sock').lstat()
            assert result == (info.st_dev, info.st_ino)
    else:
        with pytest.raises(ValueError):
            observe_expired_publisher_socket(path, uid=uid)


@pytest.mark.parametrize('case', ['completed', 'live_grant', 'wrong_history', 'interrupted', 'ambiguous'])
def test_finalize_completed_canonical_publication_preserves_readback_and_attempt(tmp_path, case):
    from scripts.devcontainer import portable_docker as transport

    verified = tmp_path / 'local-pending-publication-activation.verified'
    grant = {'review_event': 17, 'fingerprint': 'a' * 64,
             'operation': '8f91b9a7-80fc-4cfe-b034-b0884fe8acbb',
             'expires': int(transport.time.time()) + (600 if case == 'live_grant' else -600)}
    receipt = {'schema': 'kaori.inventory.publisher.canonical_pending_start.v1', 'target': TARGET,
               'publication_authorized': False, 'execution_authorized': False}
    raw = json.dumps({**receipt, 'grant': grant}).encode()
    verified.write_bytes(raw)
    verified.chmod(0o600)
    if case == 'ambiguous':
        (tmp_path / 'local-pending-publication-activation.pending').touch()
    evidence = {'native-inventory-publisher': {'id': '1' * 64, 'exit': 0}}
    removed = []

    def remove(observed):
        removed.append(observed)
        return True

    args = dict(state=tmp_path, receipt=receipt, qualify=lambda: evidence,
                completed_history=lambda observed: 12 if observed == grant and case != 'wrong_history' else None,
                restore=lambda: case != 'interrupted', remove=remove)
    if case in ('completed', 'live_grant'):
        assert transport.recover_expired_canonical_review(**args) == 0
        archive = tmp_path / 'completed-publication-receipts-12'
        assert (archive / verified.name).read_bytes() == raw
        assert json.loads((archive / 'cleanup.verified').read_text())['activation_sha256'] == transport.hashlib.sha256(raw).hexdigest()
        assert not verified.exists() and removed == [evidence]
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.recover_expired_canonical_review(**args)
        assert verified.read_bytes() == raw and not removed


@pytest.mark.parametrize('case', ['complete', 'missing', 'wrong', 'foreign', 'symlink'])
def test_completed_publisher_custody_retains_exact_attempt_marker(tmp_path, case):
    import os

    from scripts.devcontainer.inventory_editor_material import observe_completed_publisher_socket

    operation = '8f91b9a7-80fc-4cfe-b034-b0884fe8acbb'
    tmp_path.chmod(0o750)
    marker = tmp_path / (operation + '.attempted')
    if case == 'symlink':
        marker.symlink_to(tmp_path / 'other')
    elif case != 'missing':
        marker.write_bytes(b'other\n' if case == 'wrong' else b'attempted\n')
        marker.chmod(0o600)
    if case == 'foreign':
        (tmp_path / 'foreign.attempted').touch()
    if case == 'complete':
        assert observe_completed_publisher_socket(tmp_path, uid=os.getuid(), operation=operation) is None
        assert marker.read_bytes() == b'attempted\n'
    else:
        with pytest.raises(ValueError):
            observe_completed_publisher_socket(tmp_path, uid=os.getuid(), operation=operation)


@pytest.mark.parametrize('case', ['unused', 'success', 'foreign', 'wrong-content'])
def test_terminal_publisher_socket_classification_uses_exact_attempt(tmp_path, case):
    import os

    from scripts.devcontainer.inventory_editor_material import classify_terminal_publisher_socket

    operation = '8f91b9a7-80fc-4cfe-b034-b0884fe8acbb'
    tmp_path.chmod(0o750)
    if case != 'unused':
        name = 'foreign.attempted' if case == 'foreign' else operation + '.attempted'
        marker = tmp_path / name
        marker.write_bytes(b'other\n' if case == 'wrong-content' else b'attempted\n')
        marker.chmod(0o600)
    if case in ('unused', 'success'):
        assert classify_terminal_publisher_socket(tmp_path, uid=os.getuid(), operation=operation) == (
            case == 'success', None,
        )
    else:
        with pytest.raises(ValueError):
            classify_terminal_publisher_socket(tmp_path, uid=os.getuid(), operation=operation)


@pytest.mark.parametrize('case', ['expired', 'completed', 'changed', 'no-proof', 'unknown'])
def test_terminal_writer_drains_only_after_unchanged_terminal_proof(case):
    from scripts.devcontainer import portable_docker as transport

    writer, receiver = 'native-inventory-publisher', 'receiver'
    running = {writer: {'id': '1', 'exit': 0, 'started': 'x', 'finished': ''}, receiver: {'id': '2'}}
    stopped = {writer: {**running[writer], 'finished': 'now'}, receiver: running[receiver]}
    terminal = (case == 'completed', 37)
    calls = []
    halted = False

    def history():
        if case == 'unknown':
            raise transport.TransportRefusal('ambiguous history')
        if case == 'no-proof':
            return None
        if case == 'changed' and calls:
            return terminal[0], 38
        return terminal

    def qualify(*, allow_running_writer=False):
        return stopped if halted else running

    def stop(child):
        nonlocal halted
        assert child == '1'
        halted = True
        calls.append('stop')

    def verify():
        calls.append('verify')
        return True

    def reset():
        calls.append('reset')

    if case in ('expired', 'completed'):
        assert transport.drain_committed_terminal_writer(
            history=history, qualify=qualify, verify=verify, writer=writer,
            running=lambda child: not halted, stop=stop, reset_socket=reset,
        ) == terminal
        assert calls == ['verify', 'stop', 'reset']
    else:
        with pytest.raises(transport.TransportRefusal):
            transport.drain_committed_terminal_writer(
                history=history, qualify=qualify, verify=verify, writer=writer,
                running=lambda child: not halted, stop=stop, reset_socket=reset,
            )
        assert not halted
