"""Review-only metadata bridge must bind one verified SSH enrollment version."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest

from app.common.secret_provider_contracts import SecretProviderError
from app.integrations.secrets_management.secrets_pki.providers.kv2_metadata import (
    KV2CollectionEvidence,
    KV2SecretEvidence,
    KV2VersionEvidence,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import ssh_inventory
from app.integrations.secrets_management.secrets_pki.providers.openbao.inventory_scope import LocalOpenBaoInventoryScope

CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
RECORD = '79358be5-ecf4-451f-9ccd-058af7b03e04'
STAMP = datetime(2026, 12, 19, 14, tzinfo=UTC)
SCOPE = LocalOpenBaoInventoryScope(1, 'kaori-automation', 'https://secret-store:8200', CLUSTER, 'internal')


def snapshot(**overrides):
    return KV2CollectionEvidence(
        mount=SCOPE.mount,
        observed_at=STAMP + timedelta(seconds=1),
        records=(
            replace(
                KV2SecretEvidence(
                    mount=SCOPE.mount,
                    path='ssh-enrollment/' + RECORD,
                    current_version=1,
                    oldest_version=1,
                    max_versions=1,
                    cas_required=False,
                    versions=(KV2VersionEvidence(1, STAMP.isoformat(), None, False),),
                ),
                **overrides,
            ),
        ),
    )


def test_exact_native_enrollment_version_matches_existing_collector():
    expected = ssh_inventory.EnrolledSSHVersion(CLUSTER, RECORD, STAMP)
    ssh_inventory.require_enrolled_record(SCOPE, snapshot(), expected)


@pytest.mark.parametrize(
    'record_change',
    [
        {'path': 'other'},
        {'current_version': 2},
        {'versions': (KV2VersionEvidence(1, STAMP.isoformat(), None, True),)},
        {'versions': (KV2VersionEvidence(1, STAMP.isoformat(), STAMP.isoformat(), False),)},
        {'versions': (KV2VersionEvidence(1, (STAMP + timedelta(seconds=1)).isoformat(), None, False),)},
    ],
)
def test_missing_rotated_deleted_or_recreated_record_denied(record_change):
    with pytest.raises(SecretProviderError):
        ssh_inventory.require_enrolled_record(
            SCOPE,
            snapshot(**record_change),
            ssh_inventory.EnrolledSSHVersion(CLUSTER, RECORD, STAMP),
        )


@pytest.mark.parametrize(
    'scope',
    [
        replace(SCOPE, ownership='external'),
        replace(SCOPE, mount='other'),
        replace(SCOPE, cluster_id=RECORD),
    ],
)
def test_foreign_provider_never_qualifies(scope):
    with pytest.raises(SecretProviderError):
        ssh_inventory.require_enrolled_scope(scope, ssh_inventory.EnrolledSSHVersion(CLUSTER, RECORD, STAMP))


def test_exact_metadata_policy_does_not_grant_secret_read():
    name, policy = ssh_inventory.enrolled_metadata_policy()
    assert 'kaori-automation/metadata/*' in policy
    assert '/data/' not in policy and 'update' in policy and 'auth/token/revoke-self' in policy
    transport = Mock()
    transport._request.side_effect = [
        (200, {'data': {'policies': [name], 'ttl': 120, 'renewable': False}}),
        (200, {'data': {'policy': policy}}),
    ]
    ssh_inventory.qualify_enrolled_metadata_identity(transport, 'synthetic-only')
    assert all('/data/' not in call.args[0] for call in transport._request.call_args_list)


@pytest.mark.parametrize('case', ['extra_policy', 'wrong_acl', 'expired', 'renewable'])
def test_excess_or_expired_metadata_identity_denied(case):
    name, policy = ssh_inventory.enrolled_metadata_policy()
    token = {'policies': [name], 'ttl': 120, 'renewable': False}
    if case == 'extra_policy':
        token['policies'].append('credential-reader')
    elif case == 'wrong_acl':
        policy += ' path "kaori-automation/data/*" { capabilities = ["read"] }'
    elif case == 'expired':
        token['ttl'] = 0
    elif case == 'renewable':
        token['renewable'] = True
    transport = Mock()
    transport._request.side_effect = [(200, {'data': token}), (200, {'data': {'policy': policy}})]
    with pytest.raises(SecretProviderError):
        ssh_inventory.qualify_enrolled_metadata_identity(transport, 'synthetic-only')


@pytest.mark.parametrize('retirement_fails', [False, True])
def test_existing_collector_commits_only_after_confirmed_token_retirement(monkeypatch, retirement_fails):
    from app.integrations.secrets_management.secrets_pki.providers.openbao import inventory

    calls = []
    transport = Mock()
    transport.endpoint = SCOPE.endpoint
    monkeypatch.setenv('INTEGRATION_OPENBAO_CA_BUNDLE', '/fixture-ca')
    monkeypatch.setattr(inventory, 'resolve_local_inventory_scope', lambda *_: SCOPE)
    monkeypatch.setattr(inventory, 'db', Mock())
    monkeypatch.setattr(inventory, 'KV2HTTPTransport', lambda **_: transport)
    monkeypatch.setattr(inventory, '_require_current_cluster', Mock())
    monkeypatch.setattr(inventory, '_require_mount', Mock())
    monkeypatch.setattr(inventory, 'qualify_enrolled_metadata_identity', Mock())
    monkeypatch.setattr(inventory, 'collect_kv2_metadata_with_token', lambda *_a, **_k: snapshot())
    monkeypatch.setattr(inventory, '_mark_failed', lambda *_: pytest.fail('prior metadata must be retained'))

    def retire(*_):
        calls.append('retire')
        if retirement_fails:
            raise SecretProviderError('synthetic retirement denied')

    def commit(scope, evidence):
        assert calls == ['retire'] and scope == SCOPE
        assert evidence == snapshot()
        calls.append('commit')

    monkeypatch.setattr(inventory, 'retire_enrolled_metadata_identity', retire)
    monkeypatch.setattr(inventory, 'commit_local_openbao_inventory', commit)
    expected = ssh_inventory.EnrolledSSHVersion(CLUSTER, RECORD, STAMP)
    if retirement_fails:
        with pytest.raises(SecretProviderError):
            inventory.collect_local_inventory(SCOPE, token='synthetic-only', expected_ssh=expected)
        assert calls == ['retire']
    else:
        inventory.collect_local_inventory(SCOPE, token='synthetic-only', expected_ssh=expected)
        assert calls == ['retire', 'commit']


def test_post_enrollment_command_uses_metadata_identity_and_exact_scope(monkeypatch):
    from types import SimpleNamespace

    from flask import Flask

    from app.commands import openbao

    app = Flask(__name__)
    app.cli.add_command(openbao.collect_enrolled_ssh_inventory)
    collect = Mock(return_value=SimpleNamespace(observed_secret_count=2))
    monkeypatch.setattr(openbao, 'collect_local_inventory', collect)
    monkeypatch.setattr(openbao, 'resolve_local_inventory_scope', lambda *_: SCOPE)
    monkeypatch.setattr(openbao, '_read_deployment_metadata_token', lambda: 'synthetic-only')
    args = [
        'collect-enrolled-openbao-ssh',
        '--instance-id',
        '1',
        '--cluster-id',
        CLUSTER,
        '--record-id',
        RECORD,
        '--created-at',
        STAMP.isoformat(),
    ]
    result = app.test_cli_runner().invoke(args=args)
    assert result.exit_code == 0, result.output
    assert 'synthetic-only' not in result.output
    collect.assert_called_once_with(
        SCOPE,
        token='synthetic-only',
        expected_ssh=ssh_inventory.EnrolledSSHVersion(CLUSTER, RECORD, STAMP),
    )

    collect.reset_mock()
    args[args.index('--cluster-id') + 1] = RECORD
    mismatched = app.test_cli_runner().invoke(args=args)
    assert mismatched.exit_code != 0
    collect.assert_not_called()


@pytest.mark.parametrize('case', ['valid', 'wrong_cluster', 'symlink', 'verify_only', 'mixed'])
def test_metadata_command_consumes_the_exact_local_installer_receipt(monkeypatch, tmp_path, case):
    from types import SimpleNamespace

    from flask import Flask

    from app.commands import openbao

    app = Flask(__name__)
    app.cli.add_command(openbao.collect_enrolled_ssh_inventory)
    collect = Mock(return_value=SimpleNamespace(observed_secret_count=1))
    read_token = Mock(return_value='synthetic-only')
    monkeypatch.setattr(openbao, 'collect_local_inventory', collect)
    monkeypatch.setattr(openbao, 'resolve_local_inventory_scope', lambda *_: SCOPE)
    monkeypatch.setattr(openbao, '_read_deployment_metadata_token', read_token)
    digest = 'd' * 64
    verified = tmp_path / f'local-ssh-enrollment-{RECORD}-{digest}.verified'
    target = verified if case != 'symlink' else tmp_path / 'other-file'
    cluster = RECORD if case == 'wrong_cluster' else CLUSTER
    mode = 'verify' if case == 'verify_only' else 'create'
    target.write_text(
        f"{'a' * 40} sha256:{'b' * 64} {cluster} {RECORD} {digest} {mode}"
        f" version=1 created_at={STAMP.isoformat(timespec='microseconds').replace('+00:00', 'Z')}\n",
        encoding='ascii',
    )
    target.chmod(0o600)
    if case == 'symlink':
        verified.symlink_to(target)
    args = ['collect-enrolled-openbao-ssh', '--instance-id', '1', '--installer-receipt', str(verified)]
    if case == 'mixed':
        args.extend(['--cluster-id', CLUSTER])
    result = app.test_cli_runner().invoke(args=args)
    if case == 'valid':
        assert result.exit_code == 0, result.output
        collect.assert_called_once_with(
            SCOPE, token='synthetic-only', expected_ssh=ssh_inventory.EnrolledSSHVersion(CLUSTER, RECORD, STAMP)
        )
        assert 'synthetic-only' not in result.output
    else:
        assert result.exit_code != 0
        read_token.assert_not_called()
        collect.assert_not_called()
