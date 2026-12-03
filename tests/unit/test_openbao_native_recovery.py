"""Source regression for independent native operator authority; no live provider."""
import base64
import os
from io import StringIO
from unittest.mock import Mock

import pytest

from scripts import openbao_native_recovery as recovery


def test_operator_policy_is_exact_and_does_not_grant_root_or_workload_access():
    assert {path for path, _ in recovery.RULES} == {
        'auth/token/lookup-self', 'auth/token/revoke-self',
        'sys/generate-root-token/attempt', 'sys/generate-root-token/update',
    }
    assert '*' not in recovery.POLICY_TEXT and 'sudo' not in recovery.POLICY_TEXT
    assert recovery.USER_SETTINGS['token_no_default_policy'] is True
    assert recovery.USER_SETTINGS['token_explicit_max_ttl'] == recovery.MAX_TTL


@pytest.mark.parametrize('scenario', ['valid', 'wrong-length', 'invalid-base64', 'legacy-otp'])
def test_native_encoded_token_modern_format(scenario):
    token, otp = 'x' * 24, 'A' * 24
    encoded = base64.b64encode(bytes(a ^ b for a, b in zip(token.encode(), otp.encode(), strict=True))).decode().rstrip('=')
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


def test_revoke_requires_authoritative_denial():
    transport = Mock()
    transport._request.side_effect = [(204, {}), (200, {})]
    with pytest.raises(ValueError):
        recovery.revoke(transport, 'synthetic')


@pytest.mark.parametrize('scenario', ['success', 'duplicate', 'insufficient', 'early-complete', 'nonce-drift', 'legacy-open',
     'identity-success', 'identity-failure'])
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
            return 200, {'data': {**idle, 'started': state['started'], 'progress': state['progress'],
                                  'nonce': nonce if state['started'] else ''}}
        if path == recovery.UPDATE:
            updates.append(payload)
            state['progress'] += 1
            progress = state['progress']
            complete = progress == 3
            encoded = ''
            if complete:
                encoded = base64.b64encode(bytes(a ^ b for a, b in zip(
                    generated_root.encode(), state['otp'].encode(), strict=True,
                ))).decode().rstrip('=')
                state.update(started=False, progress=0)
            return 200, {'data': {
                'nonce': 'other' if scenario == 'nonce-drift' else nonce,
                'required': 3, 'progress': progress,
                'complete': complete or scenario == 'early-complete', 'encoded_token': encoded,
            }}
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
        shares[1] = base64.b64encode(bytes.fromhex(shares[0])).decode()
    if scenario == 'insufficient':
        shares[2] = ''
    transport = Mock()
    transport._request.side_effect = request
    prompt = Mock(side_effect=shares)
    verify_identity = scenario.startswith('identity-')
    if scenario in ('success', 'identity-success'):
        assert recovery.prove_quorum(
            transport, cluster, 'scoped-operator', prompt, verify_identity=verify_identity,
        ) is None
        assert state['revoked'] and len(updates) == 3
    else:
        with pytest.raises(ValueError):
            recovery.prove_quorum(
                transport, cluster, 'scoped-operator', prompt, verify_identity=verify_identity,
            )
        assert state['revoked'] is (scenario == 'identity-failure')
        assert (len(updates) == 3) is (scenario == 'identity-failure')
    if verify_identity:
        identity.assert_called_once_with(transport, cluster, generated_root)
    else:
        identity.assert_not_called()
    assert not state['started']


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

@pytest.mark.parametrize('scenario', [
    'valid', 'wrong-target', 'mismatch', 'same-secret', 'extra-field',
    'missing-newline', 'oversized-root', 'short-password', 'terminal',
])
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


@pytest.mark.parametrize('scenario', ['valid', 'wrong-target', 'regular-file'])
def test_installer_entrypoint_enrolls_only_from_valid_pipe(monkeypatch, capsys, tmp_path, scenario):
    from uuid import UUID

    target, cluster = 'kaori-app-isolated', str(UUID(int=2))
    root, password = 'R' * 24, 'P' * 40
    monkeypatch.setenv('APP_ENV', 'production')
    monkeypatch.setenv('KAORI_SERVER_NATIVE_TARGET', target)
    monkeypatch.setenv(recovery.OpenBaoClient.allowed_origins_env, 'https://secret-store:8200')
    monkeypatch.setenv(recovery.OpenBaoClient.ca_bundle_env, '/run/kaori/operator-ca.crt')
    for key in (
        'BAO_TOKEN', 'VAULT_TOKEN', 'DATABASE_URL', 'KAORI_DB_MIGRATION_URL',
        'BAO_PG_CONNECTION_URL', 'ADMIN_PASSWORD', 'REDIS_PASSWORD',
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
    assert ('root retirement not admitted' in output.out) is (scenario == 'valid')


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
    assert 'independent_recovery_before_retirement' not in lifecycle
    assert 'independent_recovery_proof' not in lifecycle
    model = source.split('independent_recovery_model() {', 1)[1].split('independent_recovery_proof() (', 1)[0]
    assert model.index('flock -n 8') < model.index('observe &&')
    assert 'compose.native-recovery-operator.yml' in model
    assert 'config --services' in model and 'config --volumes' in model
    before = source.split('independent_recovery_before_retirement() (', 1)[1].split(
        'private_checkpoint_file() {', 1,
    )[0]
    assert before.index('independent_recovery_model') < before.index('read -r -s')
    assert before.index('enroll-installer-stdin') < before.rindex('unset recovery_password recovery_confirmation')
    assert before.index('enroll-installer-stdin') < before.index('independent_recovery_proof')
    assert 'revoke-self' not in before and 'operator init' not in before
    assert 'export recovery_password' not in before


@pytest.mark.parametrize('scenario', [
    'valid', 'target-drift', 'cluster-drift', 'extra-service', 'volume-present', 'inventory-failure',
])
def test_independent_recovery_model_checks_locked_identity(tmp_path, scenario):
    import subprocess
    from pathlib import Path

    source = Path(__file__).resolve().parents[2] / 'deploy/server/native-recovery.sh'
    result = subprocess.run([
        'bash', '-c', r'''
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
independent_recovery_model
echo MODEL_OK
''', 'fixture', str(source), str(tmp_path), scenario,
    ], capture_output=True, text=True, check=False)
    if scenario == 'valid':
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == 'MODEL_OK'
    else:
        assert result.returncode != 0
        assert 'MODEL_OK' not in result.stdout
