"""Source-only broker intent: do not read material or mutate authority."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.integrations.test_remote_runtime_preparation_5562 import _SCOPE, preparation  # noqa: F401
from tests.integrations.test_ssh_material_broker_5204 import _selection


@pytest.mark.parametrize(
    'drift',
    [
        'none',
        'unqualified',
        'missing_member',
        'mixed_version',
        'expired',
        'changed_ack',
        'changed_policy',
        'changed_evidence',
    ],
)
def test_preparation_exact_and_read_only(monkeypatch, preparation, drift):  # noqa: F811
    from app.bootstrap import ssh_material_broker_preparation as service
    from app.infrastructure_automation import remote_runtime_preparation as runtime

    selected = _selection()
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    now = datetime.now(UTC)
    deadline = now + timedelta(seconds=20)
    selectors = {k: _SCOPE[k] for k in ('connection_id', 'maker_id', 'checker_id', 'request_fingerprint')}
    scope = preparation.scope
    ledger = runtime.RemoteRuntimeLedger(scope.intent, preparation.request, preparation.ack, deadline)
    monkeypatch.setattr(service, '_qualified_transaction', lambda: drift != 'unqualified')
    calls = 0

    def read_current(*_, **__):
        nonlocal calls
        calls += 1
        if drift == 'changed_ack' and calls > 1:
            return scope, replace(
                ledger, acknowledgement={**ledger.acknowledgement, 'acknowledgement_fingerprint': '9' * 64}
            )
        return scope, ledger

    monkeypatch.setattr(service, '_read_current_ledger', read_current)

    def member(**kw):
        alias = kw['member'].alias
        if drift == 'missing_member' and alias == scope.targets[0].alias:
            return None
        return SimpleNamespace(
            local_policy_id='l' + alias,
            remote_policy_id='r' + alias,
            remote_revision=1,
            fingerprint='9' * 64 if drift == 'changed_policy' and calls > 1 else alias,
            expires_at=deadline if drift != 'expired' else now,
        )

    monkeypatch.setattr(service, '_review_member', member)

    def get(model, identity, **kwargs):
        assert kwargs['with_for_update'] is True
        if model is service.ScopeAccessPolicy:
            return SimpleNamespace(principal_user_id=_SCOPE['maker_id'], current_revision=1, id=identity)
        if model is service.AutomationCredentialScopeTarget:
            return SimpleNamespace(secret_representation_id=identity)
        assert model is service.SecretProviderRepresentation
        return SimpleNamespace(path=selected.path, path_sha256=selected.selector.credential.path_sha256)

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=SimpleNamespace(get=get)))
    monkeypatch.setattr(
        service,
        'resolve_source_only_credential_evidence',
        lambda *_, **__: SimpleNamespace(
            expires_at=deadline,
            evidence_ref='evidence-changed' if drift == 'changed_evidence' and calls > 1 else 'evidence-1',
        ),
    )

    def qualified(policy, *_, **__):
        selector = selected.selector
        if drift == 'mixed_version' and policy.id == 'r' + scope.targets[0].alias:
            selector = replace(selector, credential=replace(selector.credential, version=99))
        return SimpleNamespace(selector=selector, deployment=selected.deployment)

    monkeypatch.setattr(service, '_qualify_credential_evidence_selection', qualified)
    intent = service.prepare_material_broker_install(
        **selectors, project='kaori-dev-fresh-vscode-' + 'a' * 16, public_key=key
    )
    assert (intent is not None) == (drift == 'none')
    if intent is not None:
        assert len(intent.install_fingerprint) == 64
        assert intent.expires_at == deadline
        assert len(intent.member_fingerprints) == 3
        assert intent.deployment_authorized is False
        assert intent.execution_authorized is False
        assert selected.path not in repr(intent)
        assert calls == 2


@pytest.mark.parametrize('scenario', ['valid', 'denied', 'stale_after_start', 'wrong_fingerprint'])
def test_guarded_install_uses_only_current_exact_intent(monkeypatch, scenario):
    from app.bootstrap import ssh_material_broker_preparation as service
    from app.bootstrap.ssh_material_broker import material_broker_install_fingerprint
    from app.common.secret_provider_contracts import SecretProviderError

    selection = _selection()
    project = 'kaori-dev-fresh-vscode-' + 'a' * 16
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072).public_key()
    fingerprint = material_broker_install_fingerprint(selection, project=project, public_key=key)
    intent = service.MaterialBrokerInstallIntent(
        fingerprint,
        'a' * 64,
        'b' * 64,
        'c' * 64,
        ('d' * 64, 'e' * 64, 'f' * 64),
        '1' * 64,
        datetime.now(UTC) + timedelta(seconds=20),
    )
    reads = 0
    writes = []

    def current(**kwargs):
        nonlocal reads
        reads += 1
        if scenario == 'stale_after_start' and reads > 2:
            return selection, replace(intent, source_evidence_sha256='2' * 64)
        return selection, intent

    def native(selected, **kwargs):
        assert selected == selection
        callback = kwargs['authority_current']
        for i in range(3):
            if not callback(fingerprint if scenario != 'wrong_fingerprint' else '0' * 64):
                raise SecretProviderError('refused')
            writes.append(i)
        return SimpleNamespace()

    monkeypatch.setattr(service, '_prepare_material_broker_install', current)
    monkeypatch.setattr(service, 'install_material_broker', native)
    result = service.install_prepared_material_broker(
        connection_id=1,
        maker_id=2,
        checker_id=3,
        request_fingerprint=intent.request_fingerprint,
        project=project,
        public_key=key,
        transport=cast(service.KV2HTTPTransport, SimpleNamespace()),
        bootstrap_root='synthetic-only',
        expected_intent=intent,
        installation_authority_current=lambda current: scenario != 'denied' and current == intent,
    )
    assert (result is not None) == (scenario == 'valid')
    assert len(writes) == (3 if scenario == 'valid' else 1 if scenario == 'stale_after_start' else 0)
