"""Readback must check one exact locked current cohort and six proof resolutions."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.unit.test_managed_ssh_evidence_plan import selection


@pytest.mark.parametrize(
    'failure', ['none', 'cohort', 'issuer', 'short', 'wrong-digest', 'wrong-expiry', 'missing', 'native']
)
@pytest.mark.parametrize('technical', [False, True])
def test_readback_requires_all_six_and_rolls_back(failure, monkeypatch, technical):
    from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_PLAYBOOK
    from app.infrastructure_automation.remote_preflight_source import REMOTE_PLAYBOOK
    from scripts.devcontainer import managed_ssh_evidence_readback as readback

    original, now = selection()
    rows = [
        (
            i,
            SimpleNamespace(operation_key=(TECHNICAL_PLAYBOOK if technical else REMOTE_PLAYBOOK) if i % 2 else 'local'),
            object(),
        )
        for i in range(6)
    ]
    fresh = original
    if failure == 'cohort':
        fresh = replace(fresh, cohort_ref='0' * 64)
    if failure == 'issuer':
        fresh = replace(fresh, issuer_evidence_ref='0' * 64)
    if failure == 'native':
        fresh = replace(fresh, native=replace(fresh.native, path='wrong'))
    if failure == 'short':
        rows.pop()
    monkeypatch.setattr(readback, 'qualify_current_publication_selection', lambda **kw: fresh)
    monkeypatch.setattr(readback, '_current_draft_rows', lambda **kw: (None, rows))
    monkeypatch.setattr(readback, 'cohort_reference', lambda *a, **k: original.cohort_ref)
    calls = []
    rollbacks = []

    def resolve(policy, target, **kw):
        calls.append(policy)
        if technical and policy % 2:
            assert target.operation_key == TECHNICAL_PLAYBOOK and 'remote_candidate' not in kw
        else:
            assert kw['remote_candidate'] == (policy % 2 == 1)
        if policy == 5 and failure == 'missing':
            return None
        return SimpleNamespace(
            evidence_ref='1' * 64 if policy == 5 and failure == 'wrong-digest' else 'a' * 64,
            expires_at=now if policy == 5 and failure == 'wrong-expiry' else original.expires_at,
        )

    monkeypatch.setattr(readback, 'resolve_source_only_credential_evidence', resolve)
    monkeypatch.setattr(readback, 'resolve_combined_remote_draft_credential_evidence', resolve)
    monkeypatch.setattr(
        readback, 'db', SimpleNamespace(session=SimpleNamespace(rollback=lambda: rollbacks.append(True)))
    )
    if failure == 'none':
        assert readback.readback_managed_evidence(original, connection_id=2, digest='a' * 64, now=now) == 6
        assert calls == list(range(6))
    else:
        with pytest.raises(Exception, match='Managed SSH'):
            readback.readback_managed_evidence(original, connection_id=2, digest='a' * 64, now=now)
    assert rollbacks == [True]
