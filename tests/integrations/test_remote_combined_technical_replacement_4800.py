"""Separate combined replacement/readback consumes no facts scope."""

from types import SimpleNamespace

from app.infrastructure_automation import remote_credential_readback as readback
from app.infrastructure_automation import remote_credential_transition as transition
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA, TECHNICAL_PLAYBOOK
from tests.integrations.test_remote_credential_readback_5562 import replaced as replaced
from tests.integrations.test_remote_credential_transition_5562 import pair as pair
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS


def _combined_member(pair):
    bundle = SimpleNamespace(
        actor_user_id=7, connection_id=31, assignment_id=1, access=pair.access, local=pair.local, remote=pair.remote
    )
    return transition._review_member(
        actor_id=7,
        checker_id=9,
        connection_id=31,
        member=_TARGETS[0],
        now=pair.now,
        _bundle=bundle,
        _combined_candidate=True,
    )


def test_combined_replacement_requires_v4_scope_and_distinct_bundle(pair):
    assert _combined_member(pair) is None
    pair.targets['remote'].source_revision = TECHNICAL_CANDIDATE_SHA
    pair.targets['remote'].operation_key = TECHNICAL_PLAYBOOK
    result = _combined_member(pair)
    assert result is not None
    assert (
        transition._review_member(actor_id=7, checker_id=9, connection_id=31, member=_TARGETS[0], now=pair.now) is None
    )
    assert (
        transition._review_member(
            actor_id=7, checker_id=9, connection_id=31, member=_TARGETS[0], now=pair.now, _combined_candidate=True
        )
        is None
    )


def test_combined_post_transition_readback_uses_v4_proof_only(replaced, monkeypatch):
    kwargs = dict(member=replaced.member, actor_id=7, checker_id=9, connection_id=31, now=replaced.pair.now)
    assert readback._review_replaced_member(**kwargs, _combined_candidate=True) is None
    replaced.pair.targets['remote'].source_revision = TECHNICAL_CANDIDATE_SHA
    replaced.pair.targets['remote'].operation_key = TECHNICAL_PLAYBOOK
    monkeypatch.setattr(
        readback, 'resolve_combined_remote_draft_credential_evidence', lambda *args, **kwargs: replaced.proof
    )
    assert readback._review_replaced_member(**kwargs) is None
    result = readback._review_replaced_member(**kwargs, _combined_candidate=True)
    assert result is not None and result.execution_authorized is False
    replaced.proof = None
    assert readback._review_replaced_member(**kwargs, _combined_candidate=True) is None
