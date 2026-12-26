"""Source regression for independent native operator authority; no live provider."""

import base64
import os
from io import StringIO
from unittest.mock import Mock

import pytest

from scripts import openbao_native_recovery as recovery


def test_operator_policy_is_exact_and_does_not_grant_root_or_workload_access():
    assert {path for path, _ in recovery.RULES} == {
        'auth/token/lookup-self',
        'auth/token/revoke-self',
        'sys/generate-root-token/attempt',
        'sys/generate-root-token/update',
    }
    assert '*' not in recovery.POLICY_TEXT and 'sudo' not in recovery.POLICY_TEXT
    assert recovery.USER_SETTINGS['token_no_default_policy'] is True
    assert recovery.USER_SETTINGS['token_explicit_max_ttl'] == recovery.MAX_TTL


@pytest.mark.parametrize('scenario', ['valid', 'wrong-length', 'invalid-base64', 'legacy-otp'])
def test_native_encoded_token_modern_format(scenario):
    token, otp = 'x' * 24, 'A' * 24
    encoded = (
        base64.b64encode(bytes(a ^ b for a, b in zip(token.encode(), otp.encode(), strict=True))).decode().rstrip('=')
    )
    if scenario == 'wrong-length':
        otp = 'A' * 25
    elif scenario == 'invalid-base64':
        encoded = 'invalid!'
    elif scenario == 'legacy-otp':
        otp = ''
    if scenario == 'valid':
        assert recovery.decode_native_token(encoded, otp) == token
    else:
        with pytest.raises(ValueError):
            recovery.decode_native_token(encoded, otp)


@pytest.mark.parametrize('scenario', ['valid', 'started', 'threshold', 'progress', 'legacy-otp'])
def test_quorum_status_requires_idle_three_share_attempt(scenario):
    status = {'started': False, 'complete': False, 'progress': 0, 'required': 3, 'otp_length': 24}
    if scenario == 'started':
        status['started'] = True
    elif scenario == 'threshold':
        status['required'] = 2
    elif scenario == 'progress':
        status['progress'] = 1
    elif scenario == 'legacy-otp':
        status['otp_length'] = 0
    transport = Mock()
    transport._request.return_value = (200, {'data': status})
    if scenario == 'valid':
        assert recovery.require_idle(transport, 'synthetic') == status
    else:
        with pytest.raises(ValueError):
            recovery.require_idle(transport, 'synthetic')


@pytest.mark.parametrize(
    ('anonymous', 'legacy', 'policy', 'accepted'),
    [
        (403, 405, 403, True),  # Actual pinned OpenBao 2.7.3 behavior.
        (403, 403, 403, True),
        (404, 404, 403, True),
        (405, 405, 403, False),
        (200, 405, 403, False),
        (403, 200, 403, False),
        (403, 500, 403, False),
        (403, 405, 405, False),
        (403, 405, 200, False),
    ],
)
def test_operator_boundary_accepts_only_legacy_disabled_route_405(anonymous, legacy, policy, accepted):
    status = {'started': False, 'complete': False, 'progress': 0, 'required': 3, 'otp_length': 26}
    transport = Mock()
    transport._request.side_effect = [
        (200, {'data': status}),
        (anonymous, {}),
        (legacy, {}),
        (policy, {}),
    ]
    if accepted:
        assert recovery.verify_operator_boundary(transport, 'synthetic-token') == status
        assert transport._request.call_count == 4
    else:
        with pytest.raises(recovery.RecoveryStageError):
            recovery.verify_operator_boundary(transport, 'synthetic-token')
    for call in transport._request.call_args_list:
        assert call.kwargs.get('method', 'GET') == 'GET'
        assert call.kwargs.get('payload') is None


def test_revoke_requires_authoritative_denial():
    transport = Mock()
    transport._request.side_effect = [(204, {}), (200, {})]
    with pytest.raises(ValueError):
        recovery.revoke(transport, 'synthetic')


@pytest.mark.parametrize(
    'scenario',
    [
        'success',
        'duplicate',
        'insufficient',
        'provider-rejected',
        'early-complete',
        'nonce-drift',
        'legacy-open',
        'identity-success',
        'identity-failure',
        'material-success',
        'material-failure',
        'cert-success',
        'cert-failure',
        'worker-success',
        'worker-failure',
    ],
)
def test_native_quorum_does_not_export_root_and_fails_closed(monkeypatch, scenario):
    from uuid import UUID

    nonce = str(UUID(int=1))
    cluster = str(UUID(int=2))
    idle = {'started': False, 'complete': False, 'progress': 0, 'required': 3, 'otp_length': 24}
    state = {'started': False, 'progress': 0, 'otp': '', 'revoked': False}
    updates = []
    generated_root = 'R' * 24
    monkeypatch.setattr(recovery, '_require_current_cluster', Mock())
    identity = Mock(side_effect=ValueError('identity drift') if scenario == 'identity-failure' else None)
    monkeypatch.setattr(recovery, 'verify_enrolled_identity', identity)
    material = Mock(side_effect=ValueError('material drift') if scenario == 'material-failure' else None)
    monkeypatch.setattr(recovery, 'recover_startup_material', material)
    monkeypatch.setattr(recovery, 'startup_recovery_preflight', Mock())
    cert = Mock(side_effect=ValueError('certificate drift') if scenario == 'cert-failure' else None)
    monkeypatch.setattr(recovery, 'replace_native_certificate_roles', cert)
    monkeypatch.setattr(recovery, 'certificate_recovery_inputs', Mock())

    worker = Mock(cluster=cluster) if scenario.startswith('worker-') else None
    if scenario == 'worker-failure':
        worker.enroll.side_effect = ValueError('worker custody refused')

    def request(path, *, method='GET', token=None, payload=None):
        if token is None:
            return (200 if scenario == 'legacy-open' and path != recovery.ATTEMPT else 403), {}
        if path == '/v1/sys/policies/acl/root':
            return 403, {}
        if path == recovery.ATTEMPT:
            if method == 'POST':
                state.update(started=True, otp=payload['otp'])
                return 200, {'data': {**idle, 'started': True, 'nonce': nonce}}
            if method == 'DELETE':
                state.update(started=False, progress=0)
                return 204, {}
            return 200, {
                'data': {
                    **idle,
                    'started': state['started'],
                    'progress': state['progress'],
                    'nonce': nonce if state['started'] else '',
                }
            }
        if path == recovery.UPDATE:
            updates.append(payload)
            if scenario == 'provider-rejected':
                return 400, {}
            state['progress'] += 1
            progress = state['progress']
            complete = progress == 3
            encoded = ''
            if complete:
                encoded = (
                    base64.b64encode(
                        bytes(
                            a ^ b
                            for a, b in zip(
                                generated_root.encode(),
                                state['otp'].encode(),
                                strict=True,
                            )
                        )
                    )
                    .decode()
                    .rstrip('=')
                )
                state.update(started=False, progress=0)
            return 200, {
                'data': {
                    'nonce': 'other' if scenario == 'nonce-drift' else nonce,
                    'required': 3,
                    'progress': progress,
                    'complete': complete or scenario == 'early-complete',
                    'encoded_token': encoded,
                }
            }
        if path == recovery.LOOKUP:
            assert token == generated_root
            return (403, {}) if state['revoked'] else (200, {'data': {'policies': ['root']}})
        if path == recovery.REVOKE:
            assert token == generated_root
            state['revoked'] = True
            return 204, {}
        raise AssertionError('unexpected request')

    shares = ['01' * 32, '02' * 32, '03' * 32]
    if scenario == 'duplicate':
        shares.insert(1, base64.b64encode(bytes.fromhex(shares[0])).decode())
    if scenario == 'insufficient':
        shares.insert(2, '')
    transport = Mock()
    transport._request.side_effect = request
    prompt = Mock(side_effect=shares)
    verify_identity = scenario.startswith(('identity-', 'material-', 'cert-', 'worker-'))
    references = ['synthetic'] if scenario.startswith('material-') else None
    fingerprints = ['a' * 64, 'b' * 64, 'c' * 64, 'd' * 64] if scenario.startswith('cert-') else None
    if scenario in ('success', 'duplicate', 'insufficient', 'identity-success', 'material-success', 'cert-success', 'worker-success'):
        assert (
            recovery.prove_quorum(
                transport,
                cluster,
                'scoped-operator',
                prompt,
                verify_identity=verify_identity,
                startup_references=references,
                certificate_fingerprints=fingerprints,
                worker_custody=worker,
            )
            is None
        )
        assert state['revoked'] and len(updates) == 3
    else:
        with pytest.raises(ValueError):
            recovery.prove_quorum(
                transport,
                cluster,
                'scoped-operator',
                prompt,
                verify_identity=verify_identity,
                startup_references=references,
                certificate_fingerprints=fingerprints,
                worker_custody=worker,
            )
        assert state['revoked'] is (scenario in ('identity-failure', 'material-failure', 'cert-failure', 'worker-failure'))
        assert (len(updates) == 3) is (scenario in ('identity-failure', 'material-failure', 'cert-failure', 'worker-failure'))
    if verify_identity:
        identity.assert_called_once_with(transport, cluster, generated_root)
    else:
        identity.assert_not_called()
    if references is not None:
        material.assert_called_once_with(transport, cluster, generated_root, references)
    else:
        material.assert_not_called()
    if fingerprints is not None:
        cert.assert_called_once_with(transport, cluster, generated_root, fingerprints)
    else:
        cert.assert_not_called()
    assert not state['started']
    if scenario == 'provider-rejected':
        assert len(updates) == 1

    if worker is not None:
        worker.validate.assert_called_once_with()
        worker.enroll.assert_called_once_with(transport, generated_root)


def test_independent_operator_compose_only_mounts_public_ca():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[2]
    model = yaml.safe_load((root / 'deploy/server/secret-store/compose.native-recovery-operator.yml').read_text())
    service = model['services']['native-recovery-operator']
    assert set(model['services']) == {'native-recovery-operator'}
    assert 'volumes' not in model and 'env_file' not in service
    assert service['read_only'] is True and service['cap_drop'] == ['ALL']
    assert len(service['volumes']) == 1
    mount = service['volumes'][0]
    assert mount['target'] == '/run/kaori/operator-ca.crt' and mount['read_only'] is True
    assert mount['bind']['create_host_path'] is False
    assert model['networks']['kaori_production']['external'] is True


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'wrong-target',
        'mismatch',
        'same-secret',
        'extra-field',
        'missing-newline',
        'oversized-root',
        'short-password',
        'terminal',
    ],
)
def test_installer_handoff_requires_exact_private_frame(scenario):
    target = 'kaori-app-isolated'
    root, password = 'R' * 24, 'P' * 40
    fields = [target, root, password, password, '']
    if scenario == 'wrong-target':
        fields[0] = 'kaori-app-other'
    elif scenario == 'mismatch':
        fields[3] = 'Q' * 40
    elif scenario == 'same-secret':
        fields[1] = password
    elif scenario == 'extra-field':
        fields.insert(4, 'extra')
    elif scenario == 'missing-newline':
        fields.pop()
    elif scenario == 'oversized-root':
        fields[1] = 'R' * 5000
    elif scenario == 'short-password':
        fields[2:4] = ['short', 'short']
    stream = StringIO('\n'.join(fields))
    if scenario == 'terminal':
        stream.isatty = Mock(return_value=True)
    if scenario == 'valid':
        assert recovery.installer_handoff(stream, target) == (root, password)
    else:
        with pytest.raises(ValueError):
            recovery.installer_handoff(stream, target)


@pytest.mark.parametrize('technical', ['0', '1'])
@pytest.mark.parametrize('scenario', ['valid', 'wrong-target', 'regular-file'])
def test_installer_entrypoint_enrolls_only_from_valid_pipe(monkeypatch, capsys, tmp_path, scenario, technical):
    monkeypatch.setenv('KAORI_TECHNICAL_OUTPUT', technical)
    from uuid import UUID

    target, cluster = 'kaori-app-isolated', str(UUID(int=2))
    root, password = 'R' * 24, 'P' * 40
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setenv(recovery.OpenBaoClient.allowed_origins_env, 'https://secret-store:8200')
    monkeypatch.setenv(recovery.OpenBaoClient.ca_bundle_env, '/run/kaori/operator-ca.crt')
    for key in (
        'BAO_TOKEN',
        'VAULT_TOKEN',
        'DATABASE_URL',
        'KAORI_DB_MIGRATION_URL',
        'BAO_PG_CONNECTION_URL',
        'ADMIN_PASSWORD',
        'REDIS_PASSWORD',
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(recovery.sys, 'argv', ['operator', 'enroll-installer-stdin', cluster])
    enroll = Mock()
    transport = Mock()
    monkeypatch.setattr(recovery, 'enroll', enroll)
    monkeypatch.setattr(recovery, 'KV2HTTPTransport', Mock(return_value=transport))
    monkeypatch.setattr(recovery, 'hidden', Mock(side_effect=AssertionError('unexpected prompt')))
    frame_target = 'kaori-app-other' if scenario == 'wrong-target' else target
    frame = f'{frame_target}\n{root}\n{password}\n{password}\n'
    if scenario == 'regular-file':
        # Synthetic non-secret fixture; no real credentials written.
        path = tmp_path / 'replay'
        path.write_text(frame)
        stream = path.open()
    else:
        read_fd, write_fd = os.pipe()
        with os.fdopen(write_fd, 'w') as writer:
            writer.write(frame)
        stream = os.fdopen(read_fd)
    with stream:
        monkeypatch.setattr(recovery.sys, 'stdin', stream)
        if scenario == 'valid':
            recovery.main()
            enroll.assert_called_once_with(transport, cluster, root, password)
        else:
            with pytest.raises(SystemExit, match='ABORT: native recovery incomplete'):
                recovery.main()
            enroll.assert_not_called()
    output = capsys.readouterr()
    assert root not in output.out + output.err
    assert password not in output.out + output.err
    assert ('root retirement not admitted' in output.out) is (scenario == 'valid' and technical == '1')
    assert ('Recovery operator configured.' in output.out) is (scenario == 'valid' and technical == '0')


@pytest.mark.parametrize('scenario', ['valid', 'audit-drift', 'policy-drift', 'mount-drift', 'user-drift'])
def test_generated_root_identity_proof_is_read_only(monkeypatch, scenario):
    cluster = '12345678-1234-4234-9234-123456789abc'
    root = 'synthetic-root'
    transport = Mock()
    monkeypatch.setattr(recovery, '_require_current_cluster', Mock())
    monkeypatch.setattr(recovery, '_verify_internal_audit', Mock())
    audits = {'kaori-operator/': {}}
    mounts = {recovery.MOUNT + '/': {'type': 'userpass'}}
    if scenario == 'audit-drift':
        audits['other/'] = {}
    if scenario == 'mount-drift':
        mounts[recovery.MOUNT + '/']['type'] = 'other'
    monkeypatch.setattr(recovery, '_read_metadata', Mock(side_effect=[audits, mounts]))
    settings = dict(recovery.USER_SETTINGS)
    if scenario == 'user-drift':
        settings['token_period'] = 60
    policy = recovery.POLICY_TEXT if scenario != 'policy-drift' else 'path "*" {}'
    transport._request.side_effect = [
        (200, {'data': {'policies': ['root']}}),
        (200, {'data': {'policy': policy}}),
        (200, {'data': settings}),
    ]
    if scenario == 'valid':
        recovery.verify_enrolled_identity(transport, cluster, root)
        assert transport._request.call_count == 3
    else:
        with pytest.raises(ValueError):
            recovery.verify_enrolled_identity(transport, cluster, root)
    for call in transport._request.call_args_list:
        assert call.kwargs['method'] == 'GET'
        assert call.kwargs['token'] == root
        assert call.kwargs['payload'] is None
        assert '/data/' not in call.args[0]


def test_independent_recovery_helpers_reuse_locked_operator_without_activation():
    from pathlib import Path

    server = Path(__file__).resolve().parents[2] / 'deploy/server'
    lifecycle = (server / 'native-lifecycle.sh').read_text()
    source = (server / 'native-recovery.sh').read_text()
    assert lifecycle.index('flock -n 8') < lifecycle.index('source "$SCRIPT_DIR/native-recovery.sh"')
    # Standalone recovery branch has no call sites until the shared lifecycle
    # owner is combined. When present, require pre-mutation dispatch fencing.
    if 'independent_recovery_before_retirement' in lifecycle:
        assert 'bootstrap activation fenced pending independent recovery' in lifecycle
        assert 'Bundled install activation fenced pending independent recovery' in lifecycle
    model = source.split('independent_recovery_model() {', 1)[1].split('independent_recovery_proof() (', 1)[0]
    assert model.index('flock -n 8') < model.index('observe &&')
    assert 'compose.native-recovery-operator.yml' in model
    assert 'config --services' in model and 'config --volumes' in model
    before = source.split('independent_recovery_before_retirement() (', 1)[1].split(
        'independent_recovery_after_retirement() (',
        1,
    )[0]
    assert before.index('independent_recovery_model') < before.index('read -r -s')
    assert before.index('enroll-installer-stdin') < before.rindex('unset recovery_password recovery_confirmation')
    assert before.index('enroll-installer-stdin') < before.index('independent_recovery_proof')
    assert 'revoke-self' not in before and 'operator init' not in before
    assert 'export recovery_password' not in before


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'guided',
        'technical',
        'target-drift',
        'cluster-drift',
        'extra-service',
        'volume-present',
        'inventory-failure',
    ],
)
def test_independent_recovery_model_checks_locked_identity(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
source "$1"
KAORI_STATE_DIR="$2"
scenario="$3"
project=kaori-app-fixture
KAORI_NETWORK_NAME="$project"
KAORI_COMPOSE_PROJECT="$project"
image=fixture/image@sha256:fixture
KAORI_IMAGE="$image"
cluster=12345678-1234-4234-9234-123456789abc
ROOT_DIR=/fixture
SCRIPT_DIR=/fixture/deploy/server
deploy_env=/fixture/deploy.env
unset COMPOSE_REMOVE_ORPHANS COMPOSE_FILE COMPOSE_ENV_FILES COMPOSE_PROFILES
exec 8<>"$KAORI_STATE_DIR/native-lifecycle.lock"
flock -n 8
fail() { echo "$*" >&2; exit 1; }
observe() {
  initialized=true sealed=false observed_cluster="$cluster"
  if [[ "$scenario" = cluster-drift ]]; then observed_cluster=other; fi
}
docker() {
  case "${*: -2}" in
    'config --quiet') return 0 ;;
    'config --services')
      echo native-recovery-operator
      if [[ "$scenario" = extra-service ]]; then echo unexpected; fi
      return 0 ;;
    'config --volumes')
      if [[ "$scenario" = volume-present ]]; then echo unexpected; fi
      if [[ "$scenario" = inventory-failure ]]; then return 1; fi
      return 0 ;;
    *) return 99 ;;
  esac
}
if [[ "$scenario" = target-drift ]]; then KAORI_NETWORK_NAME=other; fi
fresh_install_authorized=false
KAORI_TECHNICAL_OUTPUT=0
if [[ "$scenario" = guided || "$scenario" = technical ]]; then fresh_install_authorized=true; fi
if [[ "$scenario" = technical ]]; then KAORI_TECHNICAL_OUTPUT=1; fi
independent_recovery_model
if [[ "$scenario" = guided ]]; then
  [[ "${recovery_operator[*]}" = 'env COMPOSE_IGNORE_ORPHANS=true COMPOSE_REMOVE_ORPHANS=false docker compose '* ]]
  [[ "${recovery_presentation[*]}" = '-e KAORI_TECHNICAL_OUTPUT=0' ]]
else
  [[ "${recovery_operator[0]}" = docker && ${#recovery_presentation[@]} = 0 ]]
fi
echo MODEL_OK
""",
            'fixture',
            str(source),
            str(tmp_path),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if scenario in ('valid', 'guided', 'technical'):
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == 'MODEL_OK'
    else:
        assert result.returncode != 0
        assert 'MODEL_OK' not in result.stdout


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'wrong-mode',
        'legacy-mount',
        'legacy-key',
        'legacy-policy',
        'missing-envelope',
        'extra-envelope',
        'comparison-failure',
    ],
)
def test_startup_recovery_reuses_existing_delivery_and_exact_compare(monkeypatch, tmp_path, capsys, scenario):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_checkpoint
    from scripts.devcontainer import provision_native_startup as startup

    cluster = '12345678-1234-4234-9234-123456789abc'
    root = 'synthetic-root'
    refs = ['synthetic-reference']
    versions = {
        'flask-signing': 1,
        'integration-keyring': 1,
        'resolver-signing': 1,
        'postgresql-runtime': 1,
        'redis-clients': 1,
    }
    transport = Mock()
    transport._request.side_effect = [
        (200 if scenario == 'legacy-key' else 404, {}),
        (200 if scenario == 'legacy-policy' else 404, {}),
    ]
    monkeypatch.setattr(recovery, 'startup_recovery_preflight', Mock())
    monkeypatch.setattr(recovery, '_require_current_cluster', Mock())
    monkeypatch.setattr(recovery, 'root_authority', Mock())
    mounts = {native_checkpoint.MOUNT + '/': {'type': 'cert'}}
    if scenario == 'wrong-mode':
        mounts.clear()
    if scenario == 'legacy-mount':
        mounts[startup.CHECKPOINT_MOUNT + '/'] = {'type': 'jwt'}
    monkeypatch.setattr(recovery, '_read_metadata', Mock(return_value=mounts))
    monkeypatch.setattr(startup, 'OUTPUT', tmp_path)
    monkeypatch.setattr(startup, '_recovery_versions', Mock(return_value=versions))

    def deliver(cluster_id, token, references, *, server, compare_only=False):
        assert (cluster_id, token, references, server) == (cluster, root, refs, True)
        print('synthetic intermediate success marker')
        if compare_only:
            if scenario == 'comparison-failure':
                raise ValueError('synthetic mismatch')
            return
        for scope in versions:
            if scenario == 'missing-envelope' and scope == 'redis-clients':
                continue
            (tmp_path / f'{scope}.json').touch()
        if scenario == 'extra-envelope':
            (tmp_path / 'unexpected.json').touch()

    delivery = Mock(side_effect=deliver)
    monkeypatch.setattr(startup, 'recover', delivery)
    if scenario == 'valid':
        recovery.recover_startup_material(transport, cluster, root, refs)
        assert delivery.call_count == 2
        assert delivery.call_args.kwargs['compare_only'] is True
    else:
        with pytest.raises(ValueError):
            recovery.recover_startup_material(transport, cluster, root, refs)
        expected = (
            2
            if scenario == 'comparison-failure'
            else 1
            if scenario
            in (
                'missing-envelope',
                'extra-envelope',
            )
            else 0
        )
        assert delivery.call_count == expected
    assert not capsys.readouterr().out


@pytest.mark.parametrize('scenario', ['valid', 'nonempty', 'bad-mode', 'version-drift', 'bad-db-input'])
def test_startup_recovery_preflight_precedes_root_issuance(monkeypatch, tmp_path, scenario):
    from scripts.devcontainer import provision_native_startup as startup

    tmp_path.chmod(0o755 if scenario == 'bad-mode' else 0o700)
    if scenario == 'nonempty':
        (tmp_path / 'existing.json').touch()
    monkeypatch.setattr(startup, 'OUTPUT', tmp_path)
    monkeypatch.setattr(startup, '_server_target', Mock())
    monkeypatch.setattr(
        startup,
        '_recovery_versions',
        Mock(side_effect=ValueError('version drift') if scenario == 'version-drift' else None),
    )
    db = Mock(
        return_value='KAORI_RUNTIME_PASSWORD=' + 'p' * 40 if scenario != 'bad-db-input' else 'POSTGRES_PASSWORD=wrong'
    )
    redis = Mock()
    monkeypatch.setattr(startup, '_private_file', db)
    monkeypatch.setattr(startup, '_server_redis_password', redis)
    if scenario == 'valid':
        recovery.startup_recovery_preflight(['synthetic'])
        db.assert_called_once_with(startup.DB_ROOT)
        redis.assert_called_once()
    else:
        transport = Mock()
        with pytest.raises(ValueError):
            recovery.prove_quorum(
                transport,
                'synthetic-cluster',
                'synthetic-operator',
                Mock(),
                verify_identity=True,
                startup_references=['synthetic'],
            )
        transport._request.assert_not_called()
        if scenario == 'bad-db-input':
            db.assert_called_once_with(startup.DB_ROOT)
        else:
            db.assert_not_called()
        redis.assert_not_called()


def test_startup_candidate_stays_in_existing_fenced_restore_boundary():
    from pathlib import Path

    server = Path(__file__).resolve().parents[2] / 'deploy/server'
    source = (server / 'native-recovery.sh').read_text()
    helper = source.split('independent_recover_startup_candidate() (', 1)[1].split(
        'native_proxy_fingerprints() {',
        1,
    )[0]
    assert helper.index('native-restore-data-ready') < helper.index('assert_no_writers')
    assert helper.index('native-restore-material-attempted') < helper.index('assert_no_writers')
    assert helper.index('native-recovery-fence') < helper.index('assert_no_writers')
    assert helper.index('flock -n 9') < helper.index('private_checkpoint_file "$receipt"')
    assert helper.index('independent_recovery_model') < helper.index('assert_no_writers')
    assert helper.index('assert_no_writers') < helper.index('native-startup-recover')
    assert 'recovery source inventory unavailable' in helper
    assert 'External startup recovery requires' in helper
    assert 'recover-startup "$cluster" "${refs[@]}"' in helper
    assert helper.index('recover-startup "$cluster"') < helper.index('native-restore-material-recovered')
    assert source.count('independent_recover_startup_candidate') == 2
    finish = source.split('finish_native_recovery() {', 1)[1]
    assert 'independent_restore_material_and_certificates_candidate' in finish
    assert 'native-startup-recover --server-recover' not in finish
    assert 'restore runtime admission fenced pending old-credential denial' in finish


@pytest.mark.parametrize(
    'scenario',
    ['valid', 'missing-lock', 'stale-receipt', 'insecure-receipt', 'source-running', 'inventory-failure', 'external'],
)
def test_startup_candidate_denies_unqualified_restore_boundary(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
umask 077
source "$1"
KAORI_STATE_DIR="$2"
scenario="$3"
project=kaori-app-target
source_project=kaori-app-source
cluster=12345678-1234-4234-9234-123456789abc
checkpoint_hash=fixture-hash
recovery_binding=fixture-binding
source_state="$KAORI_STATE_DIR/source"
mkdir "$source_state"
pending="$KAORI_STATE_DIR/pending"
qualified="$KAORI_STATE_DIR/qualified"
printf '%s\n' "$recovery_binding" > "$pending"
printf '%s\n' "$recovery_binding" > "$KAORI_STATE_DIR/native-restore-data-ready"
printf '%s\n' "$recovery_binding" > "$KAORI_STATE_DIR/native-restore-material-attempted"
printf '%s\n' "$project $cluster $checkpoint_hash" > "$source_state/native-recovery-fence"
if [[ "$scenario" != missing-lock ]]; then
  exec 9<>"$source_state/native-lifecycle.lock"
  flock -n 9
fi
if [[ "$scenario" = stale-receipt ]]; then echo stale > "$pending"; fi
if [[ "$scenario" = insecure-receipt ]]; then chmod 644 "$pending"; fi
external_postgres=false
if [[ "$scenario" = external ]]; then external_postgres=true; fi
refs=(one two three four five)
compose=(fixture_compose)
fail() { echo "$*" >&2; exit 1; }
independent_recovery_model() { :; }
assert_no_writers() { :; }
docker() {
  if [[ "$scenario" = source-running ]]; then echo running; fi
  if [[ "$scenario" = inventory-failure ]]; then return 1; fi
  return 0
}
fixture_compose() {
  [[ "$*" = "run --rm --no-deps --pull never --entrypoint python native-startup-recover -m scripts.openbao_native_recovery recover-startup $cluster one two three four five" ]] || return 1
  echo RECOVERY_DISPATCH
}
record() { (set -o noclobber; printf '%s\n' "$2" > "$1"); }
independent_recover_startup_candidate
""",
            'fixture',
            str(source),
            str(tmp_path),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if scenario == 'valid':
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == 'RECOVERY_DISPATCH'
    else:
        assert result.returncode != 0
        assert 'RECOVERY_DISPATCH' not in result.stdout


@pytest.mark.parametrize('previous', [[], ['a' * 64], ['a' * 64] * 2, ['a' * 64, 'invalid']])
def test_certificate_recovery_denies_unbound_previous_leaves(previous):
    with pytest.raises(ValueError):
        recovery.certificate_recovery_inputs(previous)


def test_certificate_recovery_overlay_delivers_only_public_leaves():
    from pathlib import Path

    import yaml

    server = Path(__file__).resolve().parents[2] / 'deploy/server/secret-store'
    model = yaml.safe_load((server / 'compose.native-recovery-certificates.yml').read_text())
    assert set(model) == {'services'}
    assert set(model['services']) == {'native-recovery-operator'}
    service = model['services']['native-recovery-operator']
    assert set(service) == {'volumes'}
    assert {entry['target'] for entry in service['volumes']} == {
        '/run/kaori/checkpoint-public/client.crt',
        '/run/kaori/registration-public/client.crt',
    }
    assert all(
        entry['read_only'] and entry['bind']['create_host_path'] is False and entry['source'].endswith('/client.crt')
        for entry in service['volumes']
    )


@pytest.mark.parametrize('scenario', ['success', 'failure'])
def test_certificate_operation_reuses_native_quorum_without_export(monkeypatch, scenario):
    # Test the fixed operation boundary before any native request.
    transport = Mock()
    preflight = Mock(side_effect=ValueError('invalid previous leaves') if scenario == 'failure' else None)
    monkeypatch.setattr(recovery, 'certificate_recovery_inputs', preflight)
    cluster = '12345678-1234-4234-9234-123456789abc'
    verify = Mock(side_effect=ValueError('stop before native generation'))
    monkeypatch.setattr(recovery, '_require_current_cluster', verify)
    previous = ['a' * 64, 'b' * 64, 'c' * 64, 'd' * 64]
    with pytest.raises(ValueError):
        recovery.prove_quorum(
            transport, cluster, 'operator', Mock(), verify_identity=True, certificate_fingerprints=previous
        )
    preflight.assert_called_once_with(previous)
    if scenario == 'success':
        verify.assert_called_once_with(transport, cluster_id=cluster)
    else:
        verify.assert_not_called()
    transport._request.assert_not_called()


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'expired-old',
        'second-fingerprint-drift',
        'second-policy-drift',
        'additional-role',
        'binding-disabled',
        'shared-key',
        'role-constraint',
        'first-write-failure',
        'readback-drift',
        'lease-residue',
        'lease-list-failure',
    ],
)
def test_certificate_replacement_plans_both_exact_roles_before_mutation(monkeypatch, scenario):
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    from app.integrations.secrets_management.secrets_pki.providers.openbao import (
        bootstrap,
        native_checkpoint,
        native_registration,
    )
    from scripts.devcontainer import provision_native_startup as startup

    def leaf(key, name, *, expired=False):
        now = datetime.now(UTC)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=4))
            .not_valid_after(now + timedelta(days=-1 if expired else 4))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(key, hashes.SHA256())
        )
        return certificate.public_bytes(serialization.Encoding.PEM).decode('ascii'), certificate.fingerprint(
            hashes.SHA256(),
        ).hex()

    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(4)]
    original = [leaf(keys[i], f'old-{i}', expired=scenario == 'expired-old') for i in range(2)]
    replacements = [
        leaf(keys[0] if scenario == 'shared-key' and i == 1 else keys[i + 2], f'new-{i}')[0] for i in range(2)
    ]
    previous = [fingerprint for _, fingerprint in original]
    if scenario == 'second-fingerprint-drift':
        previous[1] = 'f' * 64
    previous.extend(
        native_registration.exact_registration_leaf(pem).fingerprint(hashes.SHA256()).hex() for pem in replacements
    )
    monkeypatch.setattr(recovery, 'certificate_recovery_inputs', Mock(return_value=tuple(replacements)))
    monkeypatch.setattr(recovery, '_require_current_cluster', Mock())
    monkeypatch.setattr(recovery, 'root_authority', Mock())
    cluster = '12345678-1234-4234-9234-123456789abc'
    token = 'synthetic-root'
    rules = [('auth/token/lookup-self', ('read',)), ('auth/token/renew-self', ('update',))]
    checkpoint_rules = list(rules)
    for scope, _ in startup._startup_read_scopes(server=True).values():
        checkpoint_rules.extend([(scope.replace('/data/', '/metadata/'), ('read',)), (scope, ('read',))])
    specs = [
        (
            native_checkpoint.MOUNT,
            native_checkpoint.ROLE,
            native_checkpoint.POLICY,
            bootstrap._policy(*checkpoint_rules),
        ),
        (
            native_registration.REGISTRATION_AUTH_MOUNT,
            native_registration.REGISTRATION_ROLE,
            native_registration.REGISTRATION_POLICY,
            bootstrap._policy(*rules),
        ),
    ]
    mounts = {mount + '/': {'type': 'cert'} for mount, _, _, _ in specs}
    monkeypatch.setattr(recovery, '_read_metadata', Mock(return_value=mounts))
    reads = {}
    writes = []
    role_paths = []
    revoke_paths = []
    list_paths = []
    for i, (mount, role, policy, policy_text) in enumerate(specs):
        prefix = f'/v1/auth/{mount}'
        role_path = prefix + '/certs/' + role
        role_paths.append(role_path)
        revoke_paths.append(f'/v1/sys/leases/revoke-prefix/auth/{mount}/')
        list_paths.append(f'/v1/sys/leases/lookup/auth/{mount}/')
        reads['/v1/sys/policies/acl/' + policy] = {
            'policy': 'drift' if scenario == 'second-policy-drift' and i == 1 else policy_text,
        }
        reads[prefix + '/certs'] = {
            'keys': [role, 'unexpected'] if scenario == 'additional-role' and i == 1 else [role],
        }
        reads[prefix + '/config'] = {'disable_binding': scenario == 'binding-disabled' and i == 1}
        payload = bootstrap._native_registration_role_payload(original[i][0])
        payload['token_policies'] = [policy]
        if scenario == 'role-constraint' and i == 1:
            payload['allowed_common_names'] = ['existing-constraint']
        reads[role_path] = payload

    def request(path, *, method='GET', token=None, payload=None):
        assert token == 'synthetic-root'
        if method == 'POST':
            writes.append(path)
            if path in role_paths:
                if scenario == 'first-write-failure':
                    return 500, {}
                if scenario != 'readback-drift':
                    reads[path] = dict(payload)
            else:
                assert path in revoke_paths and payload == {'sync': True}
            return 204, {}
        if path in list_paths:
            assert method == 'LIST'
            if scenario == 'lease-list-failure':
                return 403, {}
            return 200, {'data': {'keys': ['unretired'] if scenario == 'lease-residue' else []}}
        assert method in ('GET', 'LIST')
        return 200, {'data': reads[path]}

    transport = Mock()
    transport._request.side_effect = request
    if scenario in ('valid', 'expired-old'):
        recovery.replace_native_certificate_roles(transport, cluster, token, previous)
        assert writes == [role_paths[0], revoke_paths[0], role_paths[1], revoke_paths[1]]
        assert [reads[path]['certificate'] for path in role_paths] == replacements
    else:
        with pytest.raises(ValueError):
            recovery.replace_native_certificate_roles(transport, cluster, token, previous)
        if scenario in ('first-write-failure', 'readback-drift'):
            assert writes == [role_paths[0]]
        elif scenario in ('lease-residue', 'lease-list-failure'):
            assert writes == [role_paths[0], revoke_paths[0]]
        else:
            assert writes == []


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'wrong-source',
        'wrong-cluster',
        'wrong-hash',
        'duplicate',
        'invalid-fingerprint',
        'extra-line',
        'insecure',
        'missing',
        'symlink',
    ],
)
def test_checkpoint_certificate_evidence_exact_binding(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    evidence = tmp_path / 'evidence'
    project = 'kaori-app-source'
    cluster = '12345678-1234-4234-9234-123456789abc'
    digest = 'a' * 64
    fields = [project, cluster, digest, 'b' * 64, 'c' * 64]
    if scenario == 'wrong-source':
        fields[0] = 'kaori-app-other'
    elif scenario == 'wrong-cluster':
        fields[1] = '12345678-1234-4234-9234-123456789abd'
    elif scenario == 'wrong-hash':
        fields[2] = 'd' * 64
    elif scenario == 'duplicate':
        fields[4] = fields[3]
    elif scenario == 'invalid-fingerprint':
        fields[4] = 'invalid'
    if scenario != 'missing':
        path = tmp_path / 'actual' if scenario == 'symlink' else evidence
        path.write_text(' '.join(fields) + ('\n\n' if scenario == 'extra-line' else '\n'))
        path.chmod(0o644 if scenario == 'insecure' else 0o600)
        if scenario == 'symlink':
            evidence.symlink_to(path)
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
source "$1"
fail() { echo "$*" >&2; exit 1; }
native_checkpoint_certificate_evidence "$2" "$3" "$4" "$5"
""",
            'fixture',
            str(source),
            str(evidence),
            project,
            cluster,
            digest,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if scenario == 'valid':
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == 'b' * 64 + ' ' + 'c' * 64
    else:
        assert result.returncode != 0
        assert not result.stdout


@pytest.mark.parametrize(
    'scenario', ['valid', 'prior-leaf-reuse', 'missing-evidence', 'material-failure', 'certificate-failure']
)
def test_ordered_candidate_preflights_certificate_plan_before_material(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
umask 077
source "$1"
source_state="$2"
scenario="$3"
source_project=kaori-app-source
project=kaori-app-target
cluster=12345678-1234-4234-9234-123456789abc
checkpoint_hash=$(printf '%064d' 1)
KAORI_NATIVE_PROVIDER_USER=1000:1000
fixture_old_checkpoint=$(printf '%064d' 2)
fixture_old_registration=$(printf '%064d' 3)
fixture_new_checkpoint=$(printf '%064d' 4)
fixture_new_registration=$(printf '%064d' 5)
if [[ "$scenario" = prior-leaf-reuse ]]; then fixture_new_registration="$fixture_old_checkpoint"; fi
if [[ "$scenario" != missing-evidence ]]; then
  printf '%s\n' "$source_project $cluster $checkpoint_hash $fixture_old_checkpoint $fixture_old_registration" > \
    "$source_state/native-checkpoint-certificates-$checkpoint_hash"
fi
exec 9<>"$source_state/native-lifecycle.lock"
flock -n 9
fail() { echo "$*" >&2; exit 1; }
independent_recovery_model() { :; }
native_proxy_fingerprints() { printf '%s %s\n' "$fixture_new_checkpoint" "$fixture_new_registration"; }
independent_recover_startup_candidate() {
  echo MATERIAL
  if [[ "$scenario" = material-failure ]]; then return 1; fi
  return 0
}
independent_recover_certificates_candidate() {
  [[ "$restore_certificate_plan" = "$fixture_old_checkpoint $fixture_old_registration $fixture_new_checkpoint $fixture_new_registration" ]]
  echo CERTIFICATES
  if [[ "$scenario" = certificate-failure ]]; then return 1; fi
  return 0
}
independent_restore_material_and_certificates_candidate
echo COMPLETE
""",
            'fixture',
            str(source),
            str(tmp_path),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    expected = {
        'valid': ['MATERIAL', 'CERTIFICATES', 'COMPLETE'],
        'prior-leaf-reuse': [],
        'missing-evidence': [],
        'material-failure': ['MATERIAL'],
        'certificate-failure': ['MATERIAL', 'CERTIFICATES'],
    }
    assert result.stdout.splitlines() == expected[scenario]
    assert (result.returncode == 0) is (scenario == 'valid')

    if scenario == 'prior-leaf-reuse':
        assert 'previous certificate reuse refused' in result.stderr
    elif scenario == 'missing-evidence':
        assert 'checkpoint file is incomplete or not private' in result.stderr


def test_checkpoint_capture_binds_public_evidence_before_eligibility_pointer():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh').read_text()
    capture = source.split('capture_native_checkpoint() {', 1)[1].split('validate_native_checkpoint() {', 1)[0]
    assert capture.index('native_proxy_fingerprints') < capture.index('compare_startup_material')
    assert capture.count('native_proxy_fingerprints') == 2
    assert capture.index('source not fully stopped') < capture.index('native-checkpoint-certificates-')
    assert capture.index('native-checkpoint-certificates-') < capture.index('mv -T -- "$pointer"')
    payload = source.split('write_native_checkpoint_payload() {', 1)[1].split('capture_native_checkpoint() {', 1)[0]
    assert 'native-server-v2' in payload
    assert capture.index('write_native_checkpoint_payload') < capture.index('source not fully stopped')
    assert 'native-restore-certificates-attempted' in source
    assert 'native-restore-certificates-replaced' in source


@pytest.mark.parametrize('scenario', ['valid', 'wrong-leaf', 'swapped-leaves', 'duplicate-plan', 'shared-key'])
def test_certificate_input_matches_exact_host_fingerprint_plan(monkeypatch, scenario):
    from datetime import UTC, datetime, timedelta

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    from app.integrations.secrets_management.secrets_pki.providers.openbao import native_registration

    def make_leaf(key, name):
        now = datetime.now(UTC)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
            .sign(key, hashes.SHA256())
        )
        return cert.public_bytes(serialization.Encoding.PEM).decode('ascii'), cert.fingerprint(hashes.SHA256()).hex()

    first = ec.generate_private_key(ec.SECP256R1())
    second = first if scenario == 'shared-key' else ec.generate_private_key(ec.SECP256R1())
    checkpoint, cp_digest = make_leaf(first, 'checkpoint')
    registration, reg_digest = make_leaf(second, 'registration')
    plan = ['a' * 64, 'b' * 64, cp_digest, reg_digest]
    if scenario == 'wrong-leaf':
        plan[3] = 'c' * 64
    elif scenario == 'swapped-leaves':
        plan[2:] = reversed(plan[2:])
    elif scenario == 'duplicate-plan':
        plan[0] = cp_digest
    monkeypatch.setattr(native_registration, 'read_public_leaf', Mock(return_value=checkpoint))
    monkeypatch.setattr(native_registration, 'registration_leaf', Mock(return_value=registration))
    if scenario == 'valid':
        assert recovery.certificate_recovery_inputs(plan) == (checkpoint, registration)
    else:
        with pytest.raises(ValueError):
            recovery.certificate_recovery_inputs(plan)


def test_certificate_host_dispatch_carries_both_original_and_replacement_fingerprints():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh').read_text()
    helper = source.split('independent_recover_certificates_candidate() (', 1)[1].split(
        'independent_restore_material_and_certificates_candidate() (',
        1,
    )[0]
    assert (
        'recover-certificates "$cluster" "$old_checkpoint" "$old_registration" "$new_checkpoint" "$new_registration"'
        in helper
    )
    assert helper.index('plan" = "$restore_certificate_plan') < helper.index('recover-certificates "$cluster"')


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'root-retained',
        'missing-pre',
        'stale-pre',
        'insecure-pre',
        'missing-attempt',
        'wrong-pending',
        'missing-marker',
        'duplicate-marker',
        'wrong-auth',
        'already-proved',
        'proof-failure',
        'writer-running',
    ],
)
def test_post_retirement_requires_exact_prior_receipts_and_native_proof(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
umask 077
source "$1"
KAORI_STATE_DIR="$2"
scenario="$3"
binding='kaori-app-fixture source image profile'
cluster=12345678-1234-4234-9234-123456789abc
pending="$KAORI_STATE_DIR/pending"
qualified="$KAORI_STATE_DIR/qualified"
unset bootstrap_root
printf '%s\n' "$binding" > "$pending"
for name in native-operator-enrollment-attempted native-operator-pre-retirement; do
  printf '%s\n' "$binding $cluster" > "$KAORI_STATE_DIR/$name"
done
registration_result=$'REGISTRATION_AUTH_METHOD=native_proxy\nROOT_TOKEN_RETIREMENT=PASS'
case "$scenario" in
  root-retained) bootstrap_root=synthetic;;
  missing-pre) rm "$KAORI_STATE_DIR/native-operator-pre-retirement";;
  stale-pre) echo stale > "$KAORI_STATE_DIR/native-operator-pre-retirement";;
  insecure-pre) chmod 644 "$KAORI_STATE_DIR/native-operator-pre-retirement";;
  missing-attempt) rm "$KAORI_STATE_DIR/native-operator-enrollment-attempted";;
  wrong-pending) echo stale > "$pending";;
  missing-marker) registration_result=none;;
  duplicate-marker) registration_result+=$'\nROOT_TOKEN_RETIREMENT=PASS';;
  wrong-auth) registration_result=$'REGISTRATION_AUTH_METHOD=approle\nROOT_TOKEN_RETIREMENT=PASS';;
  already-proved) touch "$KAORI_STATE_DIR/native-operator-post-retirement";;
esac
fail() { echo "$*" >&2; exit 1; }
independent_recovery_model() { :; }
assert_no_writers() { [[ "$scenario" != writer-running ]] || fail 'writer running'; }
independent_recovery_proof() {
  echo QUORUM
  [[ "$scenario" != proof-failure ]] || fail 'proof failure'
}
record() { (set -o noclobber; printf '%s\n' "$2" > "$1"); }
independent_recovery_after_retirement "$registration_result"
""",
            'fixture',
            str(source),
            str(tmp_path),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    receipt = tmp_path / 'native-operator-post-retirement'
    if scenario == 'valid':
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [
            'Recovery verification 2/2: independently prove access after retiring initial authority.',
            'QUORUM',
        ]
        assert receipt.read_text() == 'kaori-app-fixture source image profile 12345678-1234-4234-9234-123456789abc\n'
    else:
        assert result.returncode != 0
        expected = (
            [
                'Recovery verification 2/2: independently prove access after retiring initial authority.',
                'QUORUM',
            ]
            if scenario == 'proof-failure'
            else []
        )
        assert result.stdout.splitlines() == expected, result.stderr
        assert receipt.exists() is (scenario == 'already-proved')


def test_pre_retirement_attempt_and_proof_are_ordered_before_receipt():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh').read_text()
    before = source.split('independent_recovery_before_retirement() (', 1)[1].split(
        'independent_recovery_after_retirement() (',
        1,
    )[0]
    assert before.index('independent_retirement_binding') < before.index('read -r -s')
    assert before.index('record "$KAORI_STATE_DIR/native-operator-enrollment-attempted"') < before.index(
        'enroll-installer-stdin'
    )
    assert before.index('independent_recovery_proof') < before.index(
        'record "$KAORI_STATE_DIR/native-operator-pre-retirement"'
    )


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'missing-material',
        'wrong-material',
        'wrong-fence',
        'missing-replacement',
        'wrong-replacement',
        'source-running',
        'inventory-failure',
        'writer-running',
        'registration-failure',
        'comparison-failure',
        'plan-drift',
        'already-verified',
        'external',
    ],
)
def test_restore_proxy_admission_preserves_exact_positive_evidence(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
umask 077
source "$1"
KAORI_STATE_DIR="$2"
scenario="$3"
project=kaori-app-target
source_project=kaori-app-source
cluster=12345678-1234-4234-9234-123456789abc
checkpoint_hash=fixture-hash
recovery_binding=fixture-binding
source_state="$KAORI_STATE_DIR/source"
mkdir "$source_state"
pending="$KAORI_STATE_DIR/pending"
qualified="$KAORI_STATE_DIR/qualified"
fixture_certificate_plan='old-checkpoint old-registration new-checkpoint new-registration'
for receipt in "$pending" "$KAORI_STATE_DIR/native-restore-data-ready" \
  "$KAORI_STATE_DIR/native-restore-material-attempted" "$KAORI_STATE_DIR/native-restore-material-recovered"; do
  printf '%s\n' "$recovery_binding" > "$receipt"
done
for receipt in native-restore-certificates-attempted native-restore-certificates-replaced; do
  printf '%s\n' "$recovery_binding $fixture_certificate_plan" > "$KAORI_STATE_DIR/$receipt"
done
printf '%s\n' "$project $cluster $checkpoint_hash" > "$source_state/native-recovery-fence"
exec 9<>"$source_state/native-lifecycle.lock"
flock -n 9
external_postgres=false
case "$scenario" in
  missing-material) rm "$KAORI_STATE_DIR/native-restore-material-recovered";;
  wrong-material) echo stale > "$KAORI_STATE_DIR/native-restore-material-recovered";;
  wrong-fence) echo stale > "$source_state/native-recovery-fence";;
  missing-replacement) rm "$KAORI_STATE_DIR/native-restore-certificates-replaced";;
  wrong-replacement) echo stale > "$KAORI_STATE_DIR/native-restore-certificates-replaced";;
  already-verified) touch "$KAORI_STATE_DIR/native-restore-proxy-verified";;
  external) external_postgres=true;;
esac
fail() { echo "$*" >&2; exit 1; }
independent_recovery_model() { :; }
assert_no_writers() { [[ "$scenario" != writer-running ]] || fail 'writer running'; }
docker() {
  if [[ "$scenario" = source-running ]]; then echo running; fi
  if [[ "$scenario" = inventory-failure ]]; then return 1; fi
  return 0
}
native_restore_certificate_plan() {
  if [[ "$scenario" = plan-drift && -e "$KAORI_STATE_DIR/compared" ]]; then echo stale; else echo "$fixture_certificate_plan"; fi
}
verify_registration() {
  echo REGISTRATION
  [[ "$scenario" != registration-failure ]] || fail 'registration failed'
}
compare_startup_material() {
  echo COMPARISON
  [[ "$scenario" != comparison-failure ]] || fail 'comparison failed'
  touch "$KAORI_STATE_DIR/compared"
}
record() { (set -o noclobber; printf '%s\n' "$2" > "$1"); }
independent_restore_proxy_admission_candidate
""",
            'fixture',
            str(source),
            str(tmp_path),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    receipt = tmp_path / 'native-restore-proxy-verified'
    if scenario == 'valid':
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == ['REGISTRATION', 'COMPARISON']
        assert (
            receipt.read_text() == 'fixture-binding old-checkpoint old-registration new-checkpoint new-registration\n'
        )
    else:
        assert result.returncode != 0
        assert receipt.exists() is (scenario == 'already-verified')
        expected = {
            'registration-failure': ['REGISTRATION'],
            'comparison-failure': ['REGISTRATION', 'COMPARISON'],
            'plan-drift': ['REGISTRATION', 'COMPARISON'],
        }
        assert result.stdout.splitlines() == expected.get(scenario, [])

    denied = {
        'missing-material': 'checkpoint file is incomplete or not private',
        'wrong-material': 'restore material admission binding differs',
        'wrong-fence': 'restore source fence differs',
        'missing-replacement': 'checkpoint file is incomplete or not private',
        'wrong-replacement': 'restore certificate evidence differs',
        'source-running': 'recovery source is not stopped',
        'inventory-failure': 'recovery source inventory unavailable',
        'writer-running': 'writer running',
        'registration-failure': 'registration failed',
        'comparison-failure': 'comparison failed',
        'plan-drift': 'restore certificate plan changed',
        'already-verified': 'restore Proxy admission already attempted',
        'external': 'External restore authority not qualified',
    }

    if scenario != 'valid':
        assert denied[scenario] in result.stderr


def test_restore_dispatch_fenced_before_mutation_and_no_legacy_root_path():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh').read_text()
    restore = source.split('restore_native_checkpoint() {', 1)[1].split('resume_native_checkpoint() {', 1)[0]
    resume = source.split('resume_native_checkpoint() {', 1)[1].split('finish_native_recovery() {', 1)[0]
    finish = source.split('finish_native_recovery() {', 1)[1]
    assert restore.index('restore activation fenced') < restore.index('check_virgin')
    assert restore.index('native_restore_certificate_plan') < restore.index('set -o noclobber')
    assert resume.index('restore resume fenced') < resume.index('validate_native_checkpoint')
    steps = (
        'unseal',
        'native-restore-material-attempted',
        'independent_restore_material_and_certificates_candidate',
        'server_database_boundary grant',
        'db-verify',
        'independent_restore_proxy_admission_candidate',
        'restore runtime admission fenced',
        'up -d --no-deps --pull never --wait web',
        'verify_before_beat',
        'record "$qualified"',
    )
    # The attempt receipt is also checked at entry; require its create-only write.
    steps = tuple(
        'record "$KAORI_STATE_DIR/native-restore-material-attempted"'
        if step == 'native-restore-material-attempted'
        else step
        for step in steps
    )
    positions = [finish.index(step) for step in steps]
    assert positions == sorted(positions)
    assert 'native-startup-recover --server-recover' not in finish


@pytest.mark.parametrize(
    'scenario',
    [
        'valid',
        'missing-positive-proof',
        'stale-positive-proof',
        'attempt-exists',
        'source-running',
        'stop-failure',
        'not-stopped',
        'start-failure',
        'unsealed-restart',
        'container-drift',
        'quorum-failure',
        'registration-failure',
        'comparison-failure',
    ],
)
def test_restore_continuity_requires_same_sealed_provider_and_fresh_proofs(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run(
        [
            'bash',
            '-c',
            r"""
set -Eeuo pipefail
umask 077
source "$1"
KAORI_STATE_DIR="$2"
scenario="$3"
project=kaori-app-target
source_project=kaori-app-source
cluster=12345678-1234-4234-9234-123456789abc
checkpoint_hash=fixture-hash
recovery_binding=fixture-binding
source_state="$KAORI_STATE_DIR/source"
mkdir "$source_state"
pending="$KAORI_STATE_DIR/pending"
qualified="$KAORI_STATE_DIR/qualified"
fixture_certificate_plan='old-checkpoint old-registration new-checkpoint new-registration'
cid=aaaaaaaaaaaa
for receipt in "$pending" "$KAORI_STATE_DIR/native-restore-data-ready" "$KAORI_STATE_DIR/native-restore-material-recovered"; do
  printf '%s\n' "$recovery_binding" > "$receipt"
done
for receipt in native-restore-certificates-replaced native-restore-proxy-verified; do
  printf '%s\n' "$recovery_binding $fixture_certificate_plan" > "$KAORI_STATE_DIR/$receipt"
done
printf '%s\n' "$project $cluster $checkpoint_hash" > "$source_state/native-recovery-fence"
exec 9<>"$source_state/native-lifecycle.lock"
flock -n 9
case "$scenario" in
  missing-positive-proof) rm "$KAORI_STATE_DIR/native-restore-proxy-verified";;
  stale-positive-proof) echo stale > "$KAORI_STATE_DIR/native-restore-proxy-verified";;
  attempt-exists) touch "$KAORI_STATE_DIR/native-restore-continuity-attempted";;
esac
fail() { echo "$*" >&2; exit 1; }
independent_recovery_model() { :; }
assert_no_writers() { :; }
native_restore_certificate_plan() { echo "$fixture_certificate_plan"; }
independent_restore_provider_id() {
  if [[ "$scenario" = container-drift && -e "$KAORI_STATE_DIR/started" ]]; then
    echo bbbbbbbbbbbb
  else
    echo "$cid"
  fi
}
docker() {
  if [[ "$1" = ps ]]; then
    if [[ "$scenario" = source-running ]]; then echo running; fi
  elif [[ "$scenario" = not-stopped ]]; then echo true; else echo false; fi
  return 0
}
fixture_compose() {
  echo "$1"
  if [[ "$scenario" = "$1-failure" ]]; then return 1; fi
  if [[ "$1" = start ]]; then touch "$KAORI_STATE_DIR/started"; fi
  return 0
}
compose=(fixture_compose)
confirm() { :; }
wait_provider() { initialized=true; sealed=true; if [[ "$scenario" = unsealed-restart ]]; then sealed=false; fi; }
unseal() { echo UNSEAL; sealed=false; }
independent_recovery_proof() { echo QUORUM; [[ "$scenario" != quorum-failure ]] || fail 'quorum failure'; }
verify_registration() { echo REGISTRATION; [[ "$scenario" != registration-failure ]] || fail 'registration failure'; }
compare_startup_material() { echo COMPARISON; [[ "$scenario" != comparison-failure ]] || fail 'comparison failure'; }
record() { (set -o noclobber; printf '%s\n' "$2" > "$1"); }
independent_restore_continuity_candidate
""",
            'fixture',
            str(source),
            str(tmp_path),
            scenario,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    receipt = tmp_path / 'native-restore-continuity-verified'
    expected = {
        'valid': ['stop', 'start', 'UNSEAL', 'QUORUM', 'REGISTRATION', 'COMPARISON'],
        'stop-failure': ['stop'],
        'not-stopped': ['stop'],
        'start-failure': ['stop', 'start'],
        'unsealed-restart': ['stop', 'start'],
        'container-drift': ['stop', 'start'],
        'quorum-failure': ['stop', 'start', 'UNSEAL', 'QUORUM'],
        'registration-failure': ['stop', 'start', 'UNSEAL', 'QUORUM', 'REGISTRATION'],
        'comparison-failure': ['stop', 'start', 'UNSEAL', 'QUORUM', 'REGISTRATION', 'COMPARISON'],
    }
    assert result.stdout.splitlines() == expected.get(scenario, [])
    assert (result.returncode == 0) is (scenario == 'valid')
    assert receipt.exists() is (scenario == 'valid')
    if scenario == 'valid':
        assert receipt.read_text().endswith(' aaaaaaaaaaaa\n')

    denied = {
        'missing-positive-proof': 'checkpoint file is incomplete or not private',
        'stale-positive-proof': 'restore positive identity evidence differs',
        'attempt-exists': 'restore continuity already attempted',
        'source-running': 'recovery source is not stopped',
        'stop-failure': 'restore provider stop failed',
        'not-stopped': 'restore provider stop not verified',
        'start-failure': 'restore provider start failed',
        'unsealed-restart': 'restore provider restart not sealed or identity changed',
        'container-drift': 'restore provider restart not sealed or identity changed',
        'quorum-failure': 'quorum failure',
        'registration-failure': 'registration failure',
        'comparison-failure': 'comparison failure',
    }

    if scenario != 'valid':
        assert denied[scenario] in result.stderr


def test_restore_continuity_does_not_recreate_provider_or_admit_application():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh').read_text()
    continuity = source.split('independent_restore_continuity_candidate() (', 1)[1].split(
        'private_checkpoint_file() {',
        1,
    )[0]
    steps = (
        'native-restore-proxy-verified',
        'assert_no_writers',
        'record "$KAORI_STATE_DIR/native-restore-continuity-attempted"',
        'stop secret-store',
        'start secret-store',
        '"$sealed" = true',
        '\n  unseal\n',
        'independent_recovery_proof',
        'verify_registration',
        'compare_startup_material',
        'record "$KAORI_STATE_DIR/native-restore-continuity-verified"',
    )
    positions = [continuity.index(step) for step in steps]
    assert positions == sorted(positions)
    assert 'up -d' not in continuity and 'operator init' not in continuity
    finish = source.split('finish_native_recovery() {', 1)[1]
    assert (
        finish.index('independent_restore_proxy_admission_candidate')
        < finish.index('independent_restore_continuity_candidate')
        < finish.index('restore runtime admission fenced')
    )


@pytest.mark.parametrize('scenario', ['valid', 'scope-failure', 'sql-failure', 'nonempty'])
def test_external_startup_preflight_requires_committed_sql_admission(monkeypatch, tmp_path, scenario):
    from unittest.mock import Mock

    from scripts import server_database_boundary as boundary
    from scripts.devcontainer import provision_native_startup as startup

    cluster, source = '12345678-1234-4234-9234-123456789abc', 'a' * 40
    tmp_path.chmod(0o700)
    if scenario == 'nonempty':
        (tmp_path / 'unexpected').touch()
    monkeypatch.setattr(startup, 'OUTPUT', tmp_path)
    monkeypatch.setattr(startup, '_server_target', Mock())
    monkeypatch.setattr(startup, '_recovery_versions', Mock())
    scopes = Mock(side_effect=RuntimeError('scope denied') if scenario == 'scope-failure' else None)
    sql = Mock(side_effect=RuntimeError('SQL denied') if scenario == 'sql-failure' else None)
    monkeypatch.setattr(startup, 'external_recovery_read_scopes', scopes)
    monkeypatch.setattr(boundary, 'external_committed_recovery_database_admission', sql)
    if scenario == 'valid':
        recovery.startup_recovery_preflight(['synthetic'], external_source=source, cluster_id=cluster)
        scopes.assert_called_once_with(cluster, source)
        sql.assert_called_once_with(cluster, source)
    else:
        with pytest.raises((RuntimeError, recovery.SecretProviderError)):
            recovery.startup_recovery_preflight(['synthetic'], external_source=source, cluster_id=cluster)
        if scenario in ('nonempty', 'scope-failure'):
            sql.assert_not_called()


@pytest.mark.parametrize(
    'code,body,kind,expected',
    [
        (400, {'errors': ['invalid certificate or no client certificate supplied']}, 'certificate', True),
        (
            400,
            {'errors': ['no chain matching all constraints could be found for this login certificate']},
            'certificate',
            True,
        ),
        (400, {'errors': ['generic failure']}, 'certificate', False),
        (403, {'errors': ['permission denied']}, 'token', True),
        (503, {'errors': ['permission denied']}, 'token', False),
        (403, {}, 'token', False),
        (400, {'errors': ['invalid accessor']}, 'accessor', True),
        (400, {'errors': ['generic failure']}, 'accessor', False),
    ],
)
def test_restored_credential_rejection_requires_exact_provider_response(code, body, kind, expected):
    assert recovery.retired_credential_response(code, body, kind=kind) is expected


@pytest.mark.parametrize(
    'ttl,elapsed,expected',
    [(300, 20, True), (300, 295, False), (15, 0, False), (True, 0, False), (301, 0, False), (60, -1, False)],
)
def test_restored_previous_token_requires_unexpired_positive_control(ttl, elapsed, expected):
    assert recovery.previous_token_live(ttl, elapsed) is expected


@pytest.mark.parametrize(
    'scenario', ['valid', 'old-leaf-accepted', 'expired', 'accessor-live', 'replacement-denied', 'transport-failure']
)
def test_native_role_retirement_requires_same_invocation_proof(monkeypatch, scenario):
    mount, role, policy = 'kaori-checkpoint-cert', 'checkpoint', 'kaori-checkpoint-native'
    old_pair, new_pair = ('old-cert', 'old-key'), ('new-cert', 'new-key')
    live = {}
    state = {'replaced': False, 'serial': 0}
    events = []

    def login(_mount, _role, pair):
        assert (_mount, _role) == (mount, role)
        if pair == old_pair and state['replaced']:
            if scenario == 'transport-failure':
                raise recovery.SecretProviderError('synthetic transport failure')
            if scenario != 'old-leaf-accepted':
                return 400, {'errors': ['invalid certificate or no client certificate supplied']}
        if pair == new_pair and scenario == 'replacement-denied':
            return 400, {'errors': ['invalid certificate or no client certificate supplied']}
        state['serial'] += 1
        token, accessor = f'token-{state["serial"]}', f'accessor-{state["serial"]}'
        live[token] = accessor
        events.append(('login', pair))
        return 200, {'auth': {'client_token': token, 'accessor': accessor}}

    def request(path, *, method='GET', token=None, payload=None):
        if path == recovery.LOOKUP:
            if token not in live:
                return 403, {'errors': ['permission denied']}
            return 200, {
                'data': {
                    'accessor': live[token],
                    'path': f'auth/{mount}/login',
                    'policies': [policy],
                    'type': 'service',
                    'renewable': True,
                    'creation_ttl': 300,
                    'explicit_max_ttl': 900,
                    'ttl': 300,
                }
            }
        if path == '/v1/auth/token/lookup-accessor':
            return (200, {'data': {}}) if scenario == 'accessor-live' else (400, {'errors': ['invalid accessor']})
        if path == '/v1/auth/token/revoke-accessor':
            for key in list(live):
                if live[key] == payload['accessor']:
                    del live[key]
            return 204, {}
        raise AssertionError(path)

    def replace():
        assert not state['replaced'] and len(live) == 1
        state['replaced'] = True
        live.clear()
        events.append(('replace', None))

    monkeypatch.setattr(recovery, 'negative_certificate_login', login)
    clock = iter((0.0, 296.0 if scenario == 'expired' else 1.0))
    monkeypatch.setattr(recovery.time, 'monotonic', lambda: next(clock))
    transport = Mock()
    transport._request.side_effect = request
    args = (transport, 'synthetic-root', mount, role, policy, old_pair, new_pair, replace)
    if scenario == 'valid':
        recovery.prove_native_role_retirement(*args)
        assert events == [('login', old_pair), ('replace', None), ('login', new_pair)]
    else:
        with pytest.raises(ValueError):
            recovery.prove_native_role_retirement(*args)
    assert not live


def test_recovery_stage_never_exposes_exception_contents():
    with pytest.raises(recovery.RecoveryStageError, match='recovery policy creation') as error:
        with recovery.recovery_stage('recovery policy creation'):
            raise ValueError('synthetic confidential provider response')
    assert 'synthetic confidential' not in str(error.value)


@pytest.mark.parametrize('expected', ['REHEARSE', 'RECOVER', 'REPLACE', 'kaori-app-isolated'])
def test_recovery_confirmation_retries_without_echoing_input(monkeypatch, capsys, expected):
    mistaken_input = 'synthetic-confidential-value'
    prompt = Mock(side_effect=[mistaken_input, '', expected])
    monkeypatch.setattr(recovery, 'hidden', prompt)
    recovery.confirm_recovery_input(expected, 'Prepare the required confirmation.')
    output = capsys.readouterr()
    assert prompt.call_count == 3
    assert all(expected in call.args[0] for call in prompt.call_args_list)
    assert output.err.count('Confirmation did not match.') == 2
    assert mistaken_input not in output.out + output.err


def test_recovery_confirmation_interrupt_is_not_retried(monkeypatch):
    prompt = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(recovery, 'hidden', prompt)
    with pytest.raises(KeyboardInterrupt):
        recovery.confirm_recovery_input('REHEARSE', 'Prepare recovery shares.')
    prompt.assert_called_once()


def test_enrollment_failure_identifies_stage_without_echoing_input(monkeypatch):
    monkeypatch.setattr(
        recovery, '_require_current_cluster', Mock(side_effect=ValueError('synthetic confidential input'))
    )
    with pytest.raises(
        recovery.RecoveryStageError, match='provider identity and initial authority verification'
    ) as error:
        recovery.enroll(Mock(), 'synthetic-cluster', 'R' * 24, 'P' * 40)
    assert 'synthetic confidential' not in str(error.value)


def test_collect_shares_retries_format_and_duplicates_without_echo(capsys):
    first = '01' * 32
    prompt = Mock(side_effect=['bad!', first, base64.b64encode(bytes.fromhex(first)).decode(), '02' * 32, '03' * 32])
    assert recovery.collect_recovery_shares(prompt) == tuple(bytes.fromhex(x) for x in (first, '02' * 32, '03' * 32))
    captured = capsys.readouterr()
    assert 'Invalid share format' in captured.err and 'already entered' in captured.err
    assert first not in captured.out + captured.err
    assert prompt.call_count == 5


def test_collect_shares_rejects_provider_oversized_share_before_recovery(capsys):
    valid = tuple(bytes([n]) * 33 for n in (1, 2, 3))
    oversized = base64.b64encode(bytes([4]) * 34).decode()
    prompt = Mock(side_effect=[valid[0].hex(), oversized, valid[1].hex(), valid[2].hex()])
    assert recovery.collect_recovery_shares(prompt) == valid
    captured = capsys.readouterr()
    assert 'Invalid share format' in captured.err
    assert oversized not in captured.out + captured.err
    assert prompt.call_count == 4


@pytest.mark.parametrize(
    ('action', 'target', 'accepted', 'confirmation_count'),
    [
        ('verify-install-recovery', 'kaori-app-uat-example', True, 0),
        ('verify-recovery', 'kaori-app-uat-example', True, 2),
        ('verify-install-recovery', 'kaori-app-cloud', True, 0),
        ('verify-recovery', 'kaori-app-cloud', True, 2),
        ('verify-install-recovery', 'kaori-app-cloud-other', False, 0),
        ('verify-install-recovery', 'kaori-app-example', False, 0),
        ('verify-install-recovery', 'kaori-production', False, 0),
    ],
)
def test_install_recovery_keeps_provider_proof_and_authentication(
    monkeypatch, capsys, action, target, accepted, confirmation_count
):
    from types import SimpleNamespace
    from uuid import UUID

    cluster = str(UUID(int=2))
    tty = Mock()
    tty.isatty.return_value = True
    monkeypatch.setattr(
        recovery, 'sys', SimpleNamespace(argv=['operator', action, cluster], stdin=tty, stdout=tty, stderr=tty)
    )
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setenv(recovery.OpenBaoClient.allowed_origins_env, 'https://secret-store:8200')
    monkeypatch.setenv(recovery.OpenBaoClient.ca_bundle_env, '/run/kaori/operator-ca.crt')
    for key in (
        'BAO_TOKEN',
        'VAULT_TOKEN',
        'DATABASE_URL',
        'KAORI_DB_MIGRATION_URL',
        'BAO_PG_CONNECTION_URL',
        'ADMIN_PASSWORD',
        'REDIS_PASSWORD',
    ):
        monkeypatch.delenv(key, raising=False)
    transport = Mock()
    confirms = Mock()
    shares = (b'a' * 32, b'b' * 32, b'c' * 32)
    collect = Mock(return_value=shares)
    login = Mock(return_value='synthetic-token')
    provider_identity = Mock()
    boundary = Mock()
    proof = Mock()
    revoke_token = Mock()
    for name, replacement in (
        ('confirm_recovery_input', confirms),
        ('KV2HTTPTransport', Mock(return_value=transport)),
        ('_require_current_cluster', provider_identity),
        ('collect_recovery_shares', collect),
        ('hidden', Mock(return_value='synthetic-password')),
        ('operator_login', login),
        ('verify_operator_boundary', boundary),
        ('prove_quorum', proof),
        ('revoke', revoke_token),
    ):
        monkeypatch.setattr(recovery, name, replacement)
    if accepted:
        recovery.main()
        provider_identity.assert_called_once_with(transport, cluster_id=cluster)
        collect.assert_called_once_with(recovery.hidden)
        login.assert_called_once_with(transport, 'synthetic-password')
        boundary.assert_called_once_with(transport, 'synthetic-token')
        proof.assert_called_once_with(
            transport,
            cluster,
            'synthetic-token',
            recovery.hidden,
            prepared_shares=shares,
            verify_identity=True,
            startup_references=None,
            certificate_fingerprints=None,
        )
        revoke_token.assert_called_once_with(transport, 'synthetic-token')
    else:
        with pytest.raises(SystemExit, match='ABORT: native recovery incomplete'):
            recovery.main()
        provider_identity.assert_not_called()
        collect.assert_not_called()
        login.assert_not_called()
        proof.assert_not_called()
    assert confirms.call_count == confirmation_count
    output = capsys.readouterr()
    assert 'synthetic-password' not in output.out + output.err
    if action == 'verify-install-recovery':
        assert 'kaori-app-uat-' not in output.out + output.err
        if target == 'kaori-app-cloud' and accepted:
            assert 'Installation recovery verification: kaori-app-cloud' in output.out


def test_collect_shares_interrupt_propagates():
    with pytest.raises(KeyboardInterrupt):
        recovery.collect_recovery_shares(Mock(side_effect=KeyboardInterrupt))


def test_local_install_retries_rejected_password_before_quorum(monkeypatch, capsys):
    transport = Mock()
    attempts = Mock(side_effect=[recovery.InvalidOperatorPassword(), 'test-token'])
    monkeypatch.setattr(recovery, 'operator_login', attempts)
    monkeypatch.setattr(recovery, 'hidden', Mock(side_effect=['wrong-local-test', 'correct-local-test']))
    assert recovery.install_operator_login(transport) == 'test-token'
    assert attempts.call_count == 2
    output = capsys.readouterr()
    assert 'try again' in output.err
    assert 'local-test' not in output.err


def test_local_install_retries_only_two_explicit_password_rejections(monkeypatch):
    transport = Mock()
    for error, count in [(recovery.InvalidOperatorPassword, 3), (recovery.SecretProviderError, 1)]:
        attempts = Mock(side_effect=error())
        monkeypatch.setattr(recovery, 'operator_login', attempts)
        monkeypatch.setattr(recovery, 'hidden', Mock(return_value='private-test-input'))
        with pytest.raises(error):
            recovery.install_operator_login(transport)
        assert attempts.call_count == count


@pytest.mark.parametrize(
    ('code', 'body', 'retryable'),
    [
        (400, {'errors': ['invalid credentials']}, True),
        (400, {'errors': ['invalid username or password']}, True),
        (403, {'errors': ['invalid credentials']}, False),
        (400, {'errors': ['user is locked out']}, False),
        (400, {'errors': ['invalid credentials'], 'auth': {'client_token': 'uncertain'}}, False),
        (500, {'errors': ['invalid credentials']}, False),
    ],
)
def test_retryable_password_rejection_requires_unambiguous_provider_response(code, body, retryable):
    transport = Mock()
    transport._request.return_value = (code, body)
    with pytest.raises(recovery.SecretProviderError) as result:
        recovery.operator_login(transport, 'private-test-input')
    assert isinstance(result.value, recovery.InvalidOperatorPassword) is retryable
    assert transport._request.call_count == 1


@pytest.mark.parametrize(
    ('error', 'expected'),
    [
        (recovery.InvalidOperatorPassword, 'OpenBao recovery password rejected (no authority issued)'),
        (recovery.SecretProviderError, 'independent operator authentication'),
    ],
)
def test_operator_authentication_abort_diagnostic_is_bounded(monkeypatch, error, expected):
    from types import SimpleNamespace

    tty = Mock()
    tty.isatty.return_value = True
    monkeypatch.setattr(
        recovery,
        'sys',
        SimpleNamespace(
            argv=['operator', 'verify', '00000000-0000-0000-0000-000000000002'], stdin=tty, stdout=tty, stderr=tty
        ),
    )
    monkeypatch.setattr(recovery, 'recovery_target', Mock(return_value='kaori-app-uat-example'))
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv(recovery.OpenBaoClient.allowed_origins_env, 'https://secret-store:8200')
    monkeypatch.setenv(recovery.OpenBaoClient.ca_bundle_env, '/run/kaori/operator-ca.crt')
    for key in (
        'BAO_TOKEN',
        'VAULT_TOKEN',
        'DATABASE_URL',
        'KAORI_DB_MIGRATION_URL',
        'BAO_PG_CONNECTION_URL',
        'ADMIN_PASSWORD',
        'REDIS_PASSWORD',
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(recovery, 'confirm_recovery_input', Mock())
    monkeypatch.setattr(recovery, 'KV2HTTPTransport', Mock())
    monkeypatch.setattr(recovery, '_require_current_cluster', Mock())
    monkeypatch.setattr(recovery, 'hidden', Mock(return_value='synthetic-password'))
    login = Mock(side_effect=error('synthetic-private-error'))
    proof = Mock()
    monkeypatch.setattr(recovery, 'operator_login', login)
    monkeypatch.setattr(recovery, 'prove_quorum', proof)
    with pytest.raises(SystemExit) as result:
        recovery.main()
    message = str(result.value)
    assert expected in message
    assert 'No automatic retry' in message
    assert 'synthetic-private-error' not in message
    assert 'synthetic-password' not in message
    login.assert_called_once()
    proof.assert_not_called()


def test_ssh_evidence_dispatch_collects_quorum_before_operator_login(monkeypatch):
    """Exercise the actual dispatch, not just the recovery target allowlist."""
    from types import SimpleNamespace

    from scripts import ssh_evidence_delegation

    tty = Mock()
    tty.isatty.return_value = True
    cluster = '00000000-0000-0000-0000-000000000002'
    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    monkeypatch.setattr(
        recovery,
        'sys',
        SimpleNamespace(
            argv=['operator', 'delegate-ssh-evidence', cluster, 'fixture.verified'],
            stdin=tty,
            stdout=tty,
            stderr=tty,
        ),
    )
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_LOCAL_RECOVERY_TARGET', project)
    monkeypatch.setenv('KAORI_LOCAL_SSH_RECOVERY', '1')
    monkeypatch.setenv('KAORI_NATIVE_SSH_RECOVERY', '1')
    monkeypatch.setenv('KAORI_LOCAL_SSH_EVIDENCE_RECOVERY', '1')
    monkeypatch.setenv(recovery.OpenBaoClient.allowed_origins_env, 'https://secret-store:8200')
    monkeypatch.setenv(recovery.OpenBaoClient.ca_bundle_env, '/run/kaori/operator-ca.crt')
    for key in (
        'KAORI_SERVER_NATIVE_TARGET',
        'BAO_TOKEN',
        'VAULT_TOKEN',
        'DATABASE_URL',
        'KAORI_DB_MIGRATION_URL',
        'BAO_PG_CONNECTION_URL',
        'ADMIN_PASSWORD',
        'REDIS_PASSWORD',
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(recovery.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(recovery, 'KV2HTTPTransport', Mock())
    monkeypatch.setattr(recovery, '_require_current_cluster', Mock())
    delegation = Mock(cluster=cluster)
    monkeypatch.setattr(ssh_evidence_delegation, 'read_intake', Mock(return_value=delegation))
    events = []
    monkeypatch.setattr(recovery, 'confirm_recovery_input', lambda confirmation, message: events.append(confirmation))
    shares = (b'fixture-share-1', b'fixture-share-2', b'fixture-share-3')
    monkeypatch.setattr(recovery, 'collect_recovery_shares', lambda prompt: events.append('shares') or shares)
    monkeypatch.setattr(recovery, 'hidden', lambda prompt: events.append('password') or 'fixture-only')
    monkeypatch.setattr(recovery, 'operator_login', lambda *args: events.append('operator') or 'fixture-token')
    monkeypatch.setattr(recovery, 'verify_operator_boundary', Mock())

    def proof(*args, **kwargs):
        events.append('proof')
        assert kwargs['prepared_shares'] == shares
        assert kwargs['ssh_evidence'] is delegation
        assert kwargs['verify_identity'] is True

    monkeypatch.setattr(recovery, 'prove_quorum', proof)
    monkeypatch.setattr(recovery, 'revoke', lambda *args: events.append('revoke'))
    delegation.write_handoff.side_effect = lambda: events.append('handoff')
    recovery.main()
    assert events == [project, 'PUBLISH-SSH-EVIDENCE', 'shares', 'password', 'operator', 'proof', 'revoke', 'handoff']
    delegation.retire.assert_not_called()
