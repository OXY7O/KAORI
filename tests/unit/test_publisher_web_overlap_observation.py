import pytest

from scripts.devcontainer import inventory_editor_overlap_observation as overlap


@pytest.mark.parametrize('case', ['stable', 'churn', 'gap', 'wall-jump'])
def test_full_window_rejects_changed_identity_or_observation_gap(case):
    time = 0
    seen = 0

    def read():
        nonlocal seen
        seen += 1
        return ('candidate', 'new-key' if case == 'churn' and seen == 33 else 'qualified-key')

    def wait(seconds):
        nonlocal time
        time += 7 if case == 'gap' else seconds

    def wall():
        return 1000 + time + (10 if case == 'wall-jump' and time > 10 else 0)

    if case == 'stable':
        assert overlap._stable_window(read, clock=lambda: time, wall=wall, wait=wait) == (1000, 1060)
        assert seen == 61
    else:
        with pytest.raises(ValueError, match='independently measured'):
            overlap._stable_window(read, clock=lambda: time, wall=wall, wait=wait)


@pytest.mark.parametrize('keyring_drift', [None, 'missing', 'writable', 'foreign-source', 'foreign-subpath',
                                         'wrong-selector', 'legacy-key', 'bad-version',
                                         'asset-writable', 'asset-foreign', 'budget-alias', 'canonical-valid',
                                         'canonical-writable', 'canonical-foreign', 'canonical-missing', 'entrypoint-valid',
                                         'publication-valid', 'publication-writable', 'publication-foreign',
                                         'publication-missing', 'publication-unqualified'])
def test_immutable_role_requires_exact_process_and_material(keyring_drift):
    project = 'kaori-dev-fresh-vscode-' + '1' * 16
    image = 'sha256:' + '2' * 64
    mount = {
        'Type': 'volume', 'Target': overlap.WEB_BUDGET_OVERLAP_TARGET, 'Source': 'kaori-dev-native-portable-state-v1',
        'ReadOnly': True, 'VolumeOptions': {'NoCopy': True, 'Subpath': f'{project}/{overlap.WEB_BUDGET_OVERLAP_SUBPATH}'},
    }
    keyring = {
        'Type': 'volume', 'Target': '/run/kaori/startup/integration-keyring.json', 'Source': 'kaori-dev-native-portable-state-v1',
        'ReadOnly': True, 'VolumeOptions': {'NoCopy': True, 'Subpath': f'{project}/startup/integration-keyring.json'},
    }
    assets = [
        {'Type': 'volume', 'Target': f'/workspace/kaori/app/static/{name}',
         'Source': 'kaori-dev-native-portable-state-v1', 'ReadOnly': True,
         'VolumeOptions': {'NoCopy': True, 'Subpath': f'{project}/frontend/{name}'}}
        for name in ('fonts', 'vendor')
    ]
    record = {
        'Id': '3' * 64, 'Image': image, 'RestartCount': 0,
        'State': {'Pid': 2100, 'StartedAt': '2026-12-22T10:00:01Z', 'Running': True,
                  'Paused': False, 'Restarting': False},
        'HostConfig': {'ReadonlyRootfs': True, 'Privileged': False, 'PortBindings': overlap._PORT,
                       'PublishAllPorts': False, 'Init': True, 'NetworkMode': f'{project}_default', 'Mounts': [mount, keyring, *assets]},
        'Config': {'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'workspace'},
                   'User': '1000:1000', 'WorkingDir': '/workspace/kaori', 'Cmd': overlap._COMMAND,
                   'Env': [f'{k}={v}' for k, v in overlap._REQUIRED_ENV.items()] + [
                       'REDIS_OPENBAO_VERSION=1', 'INTEGRATION_CREDENTIAL_KEY_SOURCE=protected-file',
                       'INTEGRATION_KEYRING_FILE=/run/kaori/startup/integration-keyring.json',
                       'INTEGRATION_OPENBAO_VERSION=1', 'INTEGRATION_CREDENTIAL_KEY=',
                       'INTEGRATION_CREDENTIAL_PREVIOUS_KEYS=',
                   ]},
    }
    canonical = keyring_drift is not None and keyring_drift.startswith('canonical-')
    enrollment = 'c' * 64 if canonical else None
    cmd = list(overlap._COMMAND)
    if canonical:
        cmd[4] = 'scripts.devcontainer.inventory_editor_launch:create_canonical_inventory_review_app'
        record['Config']['Cmd'] = cmd
        record['Config']['Env'].extend([
            f'KAORI_LOCAL_INVENTORY_WRITER_TARGET={project}',
            'KAORI_LOCAL_INVENTORY_PROVIDER_ID=1', 'KAORI_LOCAL_INVENTORY_KV_MOUNT=kaori-automation',
        ])
        root = f'inventory-publisher/{enrollment}'
        canonical_mounts = [
            {'Type': 'volume', 'Target': target, 'ReadOnly': True, 'Source': 'kaori-dev-native-portable-state-v1',
             'VolumeOptions': {'NoCopy': True, 'Subpath': f'{project}/{root}/{relative}'}}
            for target, relative in (
                ('/run/kaori/inventory-publication-authority', 'authority'),
                ('/run/kaori/editor-inventory-review', 'editor-pending-review/config'),
                ('/run/kaori/inventory-authentication/canonical-session.json',
                 'editor-pending-review/canonical-authority/canonical-session.json'),
                ('/run/kaori/inventory-authentication/canonical-proof-db.json',
                 'editor-pending-review/canonical-authority/canonical-proof-db.json'),
                ('/run/kaori/editor-inventory-decision', 'editor-pending-review/canonical-authority/decision-channel'),
            )
        ]
        record['HostConfig']['Mounts'].extend(canonical_mounts)
        if keyring_drift == 'canonical-writable':
            canonical_mounts[-1]['ReadOnly'] = False
        elif keyring_drift == 'canonical-foreign':
            canonical_mounts[-1]['VolumeOptions']['Subpath'] = 'foreign/request'
        elif keyring_drift == 'canonical-missing':
            record['HostConfig']['Mounts'].remove(canonical_mounts[-1])
    publication = keyring_drift is not None and keyring_drift.startswith('publication-')
    if publication:
        enrollment = 'c' * 64
        publication_mounts = [
            {'Type': 'volume', 'Target': target, 'ReadOnly': True, 'Source': 'kaori-dev-native-portable-state-v1',
             'VolumeOptions': {'NoCopy': True, 'Subpath': f'{project}/inventory-publisher/{enrollment}/{relative}'}}
            for target, relative in (
                ('/run/kaori/inventory-publication-authority', 'authority'),
                ('/run/kaori/inventory-publication', 'socket'),
            )
        ]
        record['HostConfig']['Mounts'].extend(publication_mounts)
        if keyring_drift == 'publication-writable':
            publication_mounts[-1]['ReadOnly'] = False
        elif keyring_drift == 'publication-foreign':
            publication_mounts[-1]['VolumeOptions']['Subpath'] = 'foreign/socket'
        elif keyring_drift == 'publication-missing':
            record['HostConfig']['Mounts'].remove(publication_mounts[-1])
    command = ' '.join(cmd)
    if keyring_drift == 'entrypoint-valid':
        record['Config']['Entrypoint'] = ['kaori-entrypoint']
        record['Config']['Env'].append('AUTH_LOGIN_ORIGIN_BUDGET_ENABLED=false')
        top = f'PID PPID COMMAND\n2100 7 /sbin/docker-init -- kaori-entrypoint {command}\n2101 2100 {command}'
        assert overlap._qualify_workspace(record, project=project, image=image, top=top)[0] == record['Id']
        return
    top = f'PID PPID COMMAND\n2100 7 /sbin/docker-init -- {command}\n2101 2100 {command}'
    if publication:
        kwargs = {} if keyring_drift == 'publication-unqualified' else {'publication_enrollment': enrollment}
        if keyring_drift == 'publication-valid':
            assert overlap._qualify_workspace(record, project=project, image=image, top=top,
                                              **kwargs)[0] == record['Id']
        else:
            with pytest.raises(ValueError, match='independently measured'):
                overlap._qualify_workspace(record, project=project, image=image, top=top, **kwargs)
        return
    if canonical:
        if keyring_drift == 'canonical-valid':
            assert overlap._qualify_workspace(record, project=project, image=image, top=top,
                                             canonical_enrollment=enrollment)[0] == record['Id']
        else:
            with pytest.raises(ValueError, match='independently measured'):
                overlap._qualify_workspace(record, project=project, image=image, top=top, canonical_enrollment=enrollment)
        return
    if keyring_drift:
        if keyring_drift == 'missing':
            record['HostConfig']['Mounts'].remove(keyring)
        elif keyring_drift == 'writable':
            keyring['ReadOnly'] = False
        elif keyring_drift == 'foreign-source':
            keyring['Source'] = 'other-volume'
        elif keyring_drift == 'foreign-subpath':
            keyring['VolumeOptions']['Subpath'] = 'foreign-project/startup/integration-keyring.json'
        elif keyring_drift == 'asset-writable':
            assets[0]['ReadOnly'] = False
        elif keyring_drift == 'asset-foreign':
            assets[1]['VolumeOptions']['Subpath'] = 'foreign-project/frontend/vendor'
        elif keyring_drift == 'budget-alias':
            mount['Source'] = 'kaori_portable_state'
        else:
            name, value = {
                'wrong-selector': ('INTEGRATION_CREDENTIAL_KEY_SOURCE', 'env'),
                'legacy-key': ('INTEGRATION_CREDENTIAL_KEY', 'fixture-not-canonical'),
                'bad-version': ('INTEGRATION_OPENBAO_VERSION', '0'),
            }[keyring_drift]
            record['Config']['Env'] = [
                f'{name}={value}' if entry.startswith(f'{name}=') else entry for entry in record['Config']['Env']
            ]
        with pytest.raises(ValueError, match='independently measured'):
            overlap._qualify_workspace(record, project=project, image=image, top=top)
        return
    assert overlap._qualify_workspace(record, project=project, image=image, top=top)[0] == record['Id']
    with pytest.raises(ValueError):
        overlap._qualify_workspace(record, project=project, image=image, top=top + '\n2101 stray-process')
    record['HostConfig']['Mounts'].append({'Type': 'volume', 'Target': '/workspace/kaori/app/config'})
    with pytest.raises(ValueError):
        overlap._qualify_workspace(record, project=project, image=image, top=top)



@pytest.mark.parametrize('change', ['valid', 'wrong-password', 'extra-command', 'extra-key', 'denial-missing'])
def test_redis_readback_requires_exact_acl_and_active_positive_and_negative_checks(change):
    import json

    patterns, _ = overlap._budget_key_patterns(b'b' * 32)
    expected = 'a' * 64
    acl = {
        'flags': ['on', 'sanitize-payload'], 'passwords': [expected],
        'commands': ' '.join(sorted(overlap._REDIS_COMMANDS)), 'keys': ' '.join(sorted(patterns)),
        'channels': '', 'selectors': [],
    }
    checks = ['OK'] * 3 + ['This user has no permissions'] * 3
    if change == 'wrong-password':
        acl['passwords'] = ['c' * 64]
    elif change == 'extra-command':
        acl['commands'] += ' +del'
    elif change == 'extra-key':
        acl['keys'] += ' ~*'
    elif change == 'denial-missing':
        checks[-1] = 'OK'
    raw = '\n'.join((json.dumps(acl), *checks))
    if change == 'valid':
        overlap._verify_acl_readback(raw, patterns=patterns, password_sha256=expected)
    else:
        with pytest.raises(ValueError, match='independently measured'):
            overlap._verify_acl_readback(raw, patterns=patterns, password_sha256=expected)


def test_existing_native_budget_preserves_default_and_never_reissues(tmp_path):
    import hashlib
    import os

    from redis import Redis

    from scripts.devcontainer.inventory_editor_material import install_existing_authentication_budget

    if os.geteuid() != 0 or os.environ.get('KAORI_QA_PENDING_REDIS') != 'loopback-56379':
        pytest.skip('isolated test-only Redis and ownership fixture required')
    redis = Redis(host='127.0.0.1', port=56379, password='fixture-only', decode_responses=True)
    name = 'kaori_inventory_authentication_budget'
    assert redis.ping()
    assert name not in redis.acl_users()
    original = set(redis.acl_list())
    root = tmp_path / 'redis'
    root.mkdir(mode=0o700)
    os.chown(root, 1000, 1000)
    acl = root / 'users.acl'
    default_line = 'user default on #' + hashlib.sha256(b'fixture-only').hexdigest() + ' ~* &* +@all\n'
    acl.write_text(default_line)
    acl.chmod(0o600)
    os.chown(acl, 999, 999)
    try:
        material = install_existing_authentication_budget(root, redis=redis, default_password='fixture-only')
        assert material['schema'] == 'kaori.login_budget.redis_acl.v1'
        assert material == install_existing_authentication_budget(root, redis=redis, default_password='fixture-only')
        assert original <= set(redis.acl_list())
        assert len(set(redis.acl_list())-original) == 1
        assert acl.read_text().startswith(default_line)
        assert 'user '+name in acl.read_text()
        assert acl.stat().st_uid == 999 and acl.stat().st_mode & 0o777 == 0o600
        scoped = Redis(host='127.0.0.1', port=56379, username=name, password=material['password'],
                       db=2, decode_responses=True)
        from redis.exceptions import ResponseError
        with pytest.raises(ResponseError):
            scoped.get('unrelated')
        with pytest.raises(ResponseError):
            scoped.execute_command('SELECT', 1)
        with pytest.raises(ResponseError):
            scoped.acl_list()
        assert scoped.acl_whoami() == name
        scoped.close()
    finally:
        redis.acl_deluser(name)
        redis.close()


@pytest.mark.parametrize('case', ['success', 'drift', 'operation_failure', 'prepaused', 'foreign_listener'])
def test_exclusive_editor_window_pauses_only_exact_workspace_and_restores(case):
    import json

    project = 'kaori-dev-fresh-vscode-' + 'a'*16
    image = 'sha256:'+'b'*64
    cid = 'c'*64
    clock = 0
    paused = case == 'prepaused'
    operations = []

    def record():
        return {'Id': cid, 'Image': image, 'RestartCount': 0,
                'Config': {'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'workspace'}},
                'State': {'Running': True, 'Paused': paused, 'Restarting': False,
                          'StartedAt': '2026-12-22T10:00:00Z', 'Pid': 123},
                'HostConfig': {'Privileged': False, 'NetworkMode': project+'_default', 'PortBindings': {},
                               'Mounts': [{'Type': 'bind', 'Target': '/workspace/kaori'}]}}

    def docker(*args):
        nonlocal paused
        if args[0]=='ps':
            return cid+'\n'+('d'*64+'\n' if case=='foreign_listener' or case=='drift' and clock>30 else '')
        if args[0]=='inspect':
            rows=[record()]
            if 'd'*64 in args:
                rows.append({'Id':'d'*64, 'HostConfig': {'PortBindings': {'5000/tcp':[{'HostPort':'5443'}]}}})
            return json.dumps(rows)
        if args[0]=='pause':
            assert args[1]==cid
            paused=True
            operations.append('pause')
        elif args[0]=='unpause':
            assert args[1]==cid
            paused=False
            operations.append('unpause')
        return cid

    def wait(seconds):
        nonlocal clock
        clock+=seconds

    def work(evidence, guard):
        assert paused and evidence['workspace_id']==cid and evidence['web_exclusion_verified']
        assert evidence['finished_at']-evidence['started_at']==60
        guard()
        operations.append('checker')
        if case=='operation_failure':
            raise RuntimeError('fixture failure')
        return 'approved-fixture'

    args = dict(project=project, image=image, docker=docker, work=work,
                inspect_redis=lambda *_: ('redis','unchanged'), clock=lambda:clock, wall=lambda:1000+clock, wait=wait)
    if case=='success':
        assert overlap.run_exclusive_editor_window(**args)=='approved-fixture'
        assert operations==['pause','checker','unpause'] and not paused
    else:
        with pytest.raises((ValueError,RuntimeError)):
            overlap.run_exclusive_editor_window(**args)
        if case in ('prepaused','foreign_listener'):
            assert not operations
        else:
            assert 'pause' in operations and 'unpause' in operations and not paused


@pytest.mark.parametrize('case', ['valid', 'unpaused', 'restarted', 'other_listener', 'expired', 'wrong_project'])
def test_exclusive_proof_requires_still_paused_exact_editor(case):
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    image = 'sha256:' + 'b' * 64
    cid = 'c' * 64
    observation = {
        'schema': 'kaori.inventory.editor_authentication_exclusive_observation.v1',
        'project': project, 'workspace_id': cid, 'workspace_image': image,
        'workspace_started_at': '2026-12-22T10:00:00Z',
        'started_at': 1000, 'finished_at': 1060, 'web_exclusion_verified': True,
    }
    record = {
        'Id': cid, 'Image': image, 'RestartCount': 0,
        'Config': {'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'workspace'}},
        'State': {'Running': True, 'Paused': True, 'Restarting': False, 'Pid': 123,
                  'StartedAt': observation['workspace_started_at']},
        'HostConfig': {'Privileged': False, 'NetworkMode': project + '_default', 'PortBindings': {},
                       'Mounts': [{'Type': 'bind', 'Target': '/workspace/kaori'}]},
    }
    records = [record]
    if case == 'unpaused':
        record['State']['Paused'] = False
    elif case == 'restarted':
        record['State']['StartedAt'] = '2026-12-22T10:01:00Z'
    elif case == 'other_listener':
        records.append({'Id': 'd' * 64, 'State': {'Running': True}, 'HostConfig': {
            'PortBindings': {'5000/tcp': [{'HostPort': '5443'}]}}})
    elif case == 'wrong_project':
        observation['project'] = 'other'
    args = dict(observation=observation, records=records, project=project, now=1361 if case == 'expired' else 1070)
    if case == 'valid':
        assert overlap.qualify_exclusive_editor_guard(**args) == cid
    else:
        with pytest.raises(ValueError):
            overlap.qualify_exclusive_editor_guard(**args)


@pytest.mark.parametrize('failure', [False, True, 'timeout'])
def test_exclusive_window_stops_checker_before_resuming_editor(failure):
    import json

    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    image = 'sha256:' + 'b' * 64
    cid = 'c' * 64
    paused = False
    clock = 0
    operations = []

    def docker(*args):
        nonlocal paused
        if args[0] == 'ps':
            return cid + '\n'
        if args[0] == 'inspect':
            return json.dumps([{
                'Id': cid, 'Image': image, 'RestartCount': 0,
                'Config': {'Labels': {'com.docker.compose.project': project, 'com.docker.compose.service': 'workspace'}},
                'State': {'Running': True, 'Paused': paused, 'Restarting': False, 'Pid': 123,
                          'StartedAt': '2026-12-22T10:00:00Z'},
                'HostConfig': {'Privileged': False, 'NetworkMode': project + '_default',
                               'Mounts': [{'Type': 'bind', 'Target': '/workspace/kaori'}]},
            }])
        if args[0] in ('pause', 'unpause'):
            paused = args[0] == 'pause'
            operations.append(args[0])
        return cid

    def wait(seconds):
        nonlocal clock
        clock += seconds

    def work(_proof, guard):
        assert paused
        guard()
        operations.append('checker')
        if failure == 'timeout':
            wait(300)
            guard()
        return 'decision'

    def cleanup():
        assert paused
        operations.append('stop-checker')
        return failure is not True

    args = dict(project=project, image=image, docker=docker, work=work, cleanup=cleanup,
                inspect_redis=lambda *_: (), clock=lambda: clock, wall=lambda: 1000 + clock, wait=wait)
    if failure == 'timeout':
        with pytest.raises(overlap.ExclusiveCheckerExpired):
            overlap.run_exclusive_editor_window(**args)
        assert not paused and operations == ['pause', 'checker', 'stop-checker', 'unpause']
    elif failure:
        with pytest.raises(ValueError, match='preserve'):
            overlap.run_exclusive_editor_window(**args)
        assert paused and operations == ['pause', 'checker', 'stop-checker']
    else:
        assert overlap.run_exclusive_editor_window(**args) == 'decision'
        assert not paused and operations == ['pause', 'checker', 'stop-checker', 'unpause']
