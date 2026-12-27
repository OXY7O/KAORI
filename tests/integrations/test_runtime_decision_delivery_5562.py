from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.infrastructure_automation import remote_activation_request as activation
from app.infrastructure_automation import remote_credential_admission as transition_reader
from app.infrastructure_automation.remote_credential_transition import (
    RemoteCredentialTransitionReview,
    _ReplacementMember,
)
from app.infrastructure_automation.remote_preflight_target import SourceOnlyActivationIntent
from app.infrastructure_automation.remote_runtime_measurement import RuntimeMeasurementEvidence, _time
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger, RemoteRuntimePreparation
from tests.integrations.test_remote_result_handoff_5555 import _TARGETS
from tests.integrations.test_worker_authority_controller_6460 import Harness
from tests.unit.test_worker_authority_principals_6460 import fixture


@pytest.fixture
def current():
    now = datetime.now(UTC)
    p, keys = fixture()
    h = Harness()
    target = h.deployment.current.target
    intent = SourceOnlyActivationIntent(
        p.connection_id,
        8,
        target.source_sha,
        target.ee_digest,
        target.inventory_fingerprint,
        target.host_registry_fingerprint,
        target.access_fingerprint,
        now + timedelta(minutes=2),
    )
    req = activation._record(intent, issued_at=now - timedelta(seconds=10), expires_at=now + timedelta(minutes=2))
    ack = activation._ack_record(req, checker_id=14, acknowledged_at=now - timedelta(seconds=5))
    req_exp, ack_exp = _time(req['expires_at']), _time(ack['expires_at'])
    assert req_exp and ack_exp
    ledger = RemoteRuntimeLedger(intent, req, ack, min(intent.expires_at, req_exp, ack_exp))
    measurement = RuntimeMeasurementEvidence('a' * 64, now - timedelta(seconds=1), now + timedelta(seconds=45))
    prep = RemoteRuntimePreparation('b' * 64, _TARGETS, measurement, measurement.expires_at)
    members = tuple(
        _ReplacementMember(
            t.asset_id, idx + 1, 'local-' + str(idx), 2, 'remote-' + str(idx), 1, str(idx + 1) * 64, prep.expires_at
        )
        for idx, t in enumerate(_TARGETS)
    )
    review = RemoteCredentialTransitionReview('c' * 64, prep.fingerprint, members, prep.expires_at)
    scope = {
        'worker_identity': 'automation@fixture',
        'runtime_identity': 'd' * 64,
        'request_fingerprint': req['request_fingerprint'],
        'measurement_fingerprint': measurement.fingerprint,
    }
    return p, keys, ledger, prep, review, scope, now, h


@pytest.mark.parametrize(
    'defect', [None, 'wrong-preparation', 'wrong-measurement', 'expired', 'wrong-connection', 'duplicate-target']
)
def test_pair_projection_requires_current_canonical_predecessor(current, defect):
    from app.bootstrap import runtime_decision_operator as svc

    p, keys, ledger, prep, review, scope, now, h = current
    if defect == 'wrong-preparation':
        review = replace(review, preparation_fingerprint='f' * 64)
    if defect == 'wrong-measurement':
        scope = {**scope, 'measurement_fingerprint': 'f' * 64}
    if defect == 'expired':
        now += timedelta(seconds=46)
    if defect == 'wrong-connection':
        ledger = replace(ledger, intent=replace(ledger.intent, connection_id=p.connection_id + 1))
    if defect == 'duplicate-target':
        review = replace(review, members=(review.members[0],) * 3)
    result = svc.project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    if defect:
        assert result is None
    else:
        assert result is not None
        assert result.admission_selector['measurement_fingerprint'] == prep.measurement.fingerprint
        assert result.transition_selector == transition_reader._selector(
            review,
            connection_id=p.connection_id,
            maker_id=8,
            checker_id=14,
            request_fingerprint=scope['request_fingerprint'],
            worker_identity=scope['worker_identity'],
            runtime_identity=scope['runtime_identity'],
        )
        wire = svc.encode_projection(result)
        assert svc.decode_projection(wire, p, scope, nonce='1' * 64, now=now) == result
        assert svc.decode_projection(wire, p, scope, nonce='2' * 64, now=now) is None


@pytest.fixture
def authorized_pair(current):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.bootstrap import runtime_decision_operator as svc
    from scripts.devcontainer import runtime_decision_delivery as delivery
    from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins

    p, keys, ledger, prep, review, scope, now, h = current
    custody = tuple(Ed25519PrivateKey.generate() for _ in range(2))
    pins = RuntimeAuthorityPins(
        p.project,
        p.cluster,
        p.source_revision,
        'sha256:' + 'e' * 64,
        '1' * 64,
        '2' * 64,
        custody[0].public_key().public_bytes_raw(),
        custody[1].public_key().public_bytes_raw(),
        '8' * 64,
        '9' * 64,
    )
    projection = svc.project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None
    candidates = delivery.decision_candidates(p, pins, projection, h.deployment.current.source, issued=now, now=now)
    assert candidates is not None
    signatures = tuple(k.sign(c.statement) for k, c in zip(custody, candidates, strict=True))
    return p, keys, pins, projection, candidates, signatures, prep, review, now, h


def test_both_new_receipts_match_existing_canonical_readers(authorized_pair, monkeypatch):
    import json

    from app.common.credential_version_proof import canonical_statement
    from app.infrastructure_automation import remote_runtime_admission as admission_reader
    from scripts.devcontainer import runtime_decision_delivery as delivery

    p, keys, pins, projection, candidates, signatures, prep, review, now, h = authorized_pair
    records = {
        c.name: canonical_statement({'payload': json.loads(c.statement), 'signature': s.hex()})
        for c, s in zip(candidates, signatures, strict=True)
    }
    roots = {
        'runtime-root.pub': p.runtime_root.hex().encode(),
        'runtime-admission-root.pub': pins.admission_root.hex().encode(),
        'transition-root.pub': pins.transition_root.hex().encode(),
    }
    monkeypatch.setattr(admission_reader, '_read_preparation_pass', lambda *a, **kw: (None, None, prep))
    monkeypatch.setattr(admission_reader, 'read_authority_file', lambda d, n: roots.get(n, records.get(n)))
    monkeypatch.setattr(transition_reader, 'read_authority_file', lambda d, n: roots.get(n, records.get(n)))
    scope = {
        k: projection.admission_selector[k]
        for k in (
            'connection_id',
            'maker_id',
            'checker_id',
            'request_fingerprint',
            'worker_identity',
            'runtime_identity',
        )
    }
    admission = admission_reader.read_current_remote_runtime_admission(**scope)
    transition = transition_reader.read_transition_admission(review, **scope, now=now)
    assert admission is not None and transition is not None
    assert not admission.execution_authorized and not transition.execution_authorized
    assert json.loads(candidates[0].statement)['issuer_id'] != json.loads(candidates[1].statement)['issuer_id']
    for c in candidates:
        proof = delivery.authorize_decision(
            p, keys['reviewer'], c, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=now
        )
        assert delivery.verify_decision_authorization(
            p, c, proof, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=now
        )
        other = candidates[1] if c == candidates[0] else candidates[0]
        assert not delivery.verify_decision_authorization(
            p, other, proof, statement_nonce='5' * 64, delivery_nonce='6' * 64, now=now
        )
        assert not delivery.verify_decision_authorization(
            p, c, proof, statement_nonce='5' * 64, delivery_nonce='7' * 64, now=now
        )
    assert (
        delivery.decision_candidates(
            p,
            replace(pins, transition_root=pins.admission_root),
            projection,
            h.deployment.current.source,
            issued=now,
            now=now,
        )
        is None
    )


@pytest.mark.parametrize('fail_final', [False, True])
def test_pair_writer_atomic_failure_preserves_old_roots(authorized_pair, tmp_path, monkeypatch, fail_final):
    import os

    from scripts.devcontainer import runtime_decision_delivery as delivery

    p, _, pins, _, candidates, signatures, _, _, now, _ = authorized_pair
    originals = {
        'root.pub': p.review_root,
        'runtime-root.pub': p.runtime_root,
        'runtime-admission-root.pub': pins.admission_root,
        'transition-root.pub': pins.transition_root,
    }
    for name, value in originals.items():
        file = tmp_path / name
        file.write_bytes(value.hex().encode() + b'\n')
        file.chmod(0o444)
    monkeypatch.setattr(delivery, '_open_writer', lambda project: os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY))
    monkeypatch.setattr(delivery, '_writer_mount', lambda project: True)
    monkeypatch.setattr(delivery, '_DEST', tmp_path)
    calls = []

    def current():
        calls.append('fresh')
        if fail_final and len(calls) == 2:
            raise ValueError('fixture changed')
        return now

    if fail_final:
        with pytest.raises(ValueError):
            delivery.install_decision_pair(p, pins, candidates, signatures, verify_current=current)
        assert set(f.name for f in tmp_path.iterdir()) == set(originals)
    else:
        assert delivery.install_decision_pair(p, pins, candidates, signatures, verify_current=current)
        assert set(f.name for f in tmp_path.iterdir()) == set(originals) | {c.name for c in candidates}
    for name, raw in originals.items():
        assert (tmp_path / name).read_bytes() == raw.hex().encode() + b'\n'


def test_combined_decision_job_compartments_and_entrypoint():
    from scripts.devcontainer.runtime_decision_launcher import decision_job
    from scripts.devcontainer.worker_authority_ledger_launcher import LedgerJobScope, ledger_job
    from tests.unit.test_devcontainer_portable_adapter import HOST

    p, _ = fixture()
    common: dict[str, Any] = dict(
        project=p.project,
        cluster=p.cluster,
        source=p.source_revision,
        image='sha256:' + 'b' * 64,
        checkout='/workspace/source',
        connection_id=p.connection_id,
    )
    for role in ('reviewer', 'admission', 'transition', 'writer'):
        job = decision_job(**common, role=role)
        assert '--read-only' in job and not any('docker.sock' in v or 'postgresql-runtime.json' in v for v in job)
        assert job[job.index('--network') + 1] == (
            p.project + '_default' if role in ('admission', 'transition') else 'none'
        )
        assert job[job.index('--user') + 1] == ('0:0' if role == 'writer' else '1000:1000')
        if role == 'writer':
            assert not any('.pem' in v for v in job)
        elif role == 'reviewer':
            assert sum('identity.pem' in v for v in job) == 1
        else:
            assert any('identities/' + role + '.pem' in v for v in job) and not any(
                'principal-role/identity.pem' in v for v in job
            )
    scoped = LedgerJobScope(**common, native_source=p.source_revision, nonce='a' * 64)
    proof = ledger_job(**scoped, operation='decision-prove', db_version=None, review_scope=None)
    assert (
        '--interactive' in proof
        and any('reviewer/identity.pem' in v for v in proof)
        and not any('postgresql-runtime.json' in v for v in proof)
    )
    args = HOST['operator_args'](
        '/var/run/docker.sock', 'a' * 64, 'operator:sha', 'worker-runtime-evidence-deliver', '2'
    )
    assert args[-2:] == ['worker-runtime-evidence-deliver', '2'] and '--interactive' in args


def test_locked_decision_reader_authentication_and_rollback(current, monkeypatch):
    from types import SimpleNamespace

    from app.bootstrap import runtime_decision_operator as svc
    from scripts.devcontainer.worker_authority_principals import role_statement

    p, keys, ledger, prep, review, scope, now, h = current
    native = (p.review_identity_ref, p.measurement_identity_ref, p.review_root, p.runtime_root)
    calls = []
    session = SimpleNamespace(
        in_transaction=lambda: False, new=set(), dirty=set(), deleted=set(), rollback=lambda: calls.append('rollback')
    )
    monkeypatch.setattr(svc, 'db', SimpleNamespace(session=lambda: session))
    monkeypatch.setattr(svc, 'begin_security_review_transaction', lambda: calls.append('begin'))
    monkeypatch.setattr(svc, 'read_protected_appointment', lambda **kw: p)
    monkeypatch.setattr(
        svc,
        '_discover_runtime_ledger_scope',
        lambda **kw: {
            'connection_id': p.connection_id,
            'maker_id': ledger.intent.actor_id,
            'checker_id': ledger.acknowledgement['acknowledged_by'],
            'request_fingerprint': scope['request_fingerprint'],
        },
    )
    monkeypatch.setattr(svc, '_read_preparation_pass', lambda *a, **kw: (None, ledger, prep))
    monkeypatch.setattr(svc, '_review_prepared_replacement_pass', lambda *a, **kw: review)
    nonce = '7' * 64
    proof = role_statement(
        p,
        role='reviewer',
        operation='read-decisions',
        content_ref=svc.decision_read_ref(p, scope),
        nonce=nonce,
        issued_at=now,
        expires_at=now + timedelta(seconds=30),
    )
    kwargs: dict[str, Any] = dict(
        p=p, verified_native=native, scope=scope, nonce=nonce, statement=proof, signature=keys['reviewer'].sign(proof)
    )
    failures = []
    kwargs['on_refusal'] = failures.append
    raw = svc.read_bound_decisions(**kwargs)
    assert raw is not None and calls == ['begin', 'rollback']
    assert not failures
    calls.clear()
    assert svc.read_bound_decisions(**{**kwargs, 'signature': keys['observer'].sign(proof)}) is None
    assert calls == []
    assert [str(stage) for stage in failures] == ['projection-owner-proof']
    failures.clear()
    monkeypatch.setattr(svc, '_review_prepared_replacement_pass', lambda *a, **kw: None)
    assert svc.read_bound_decisions(**kwargs) is None and calls == ['begin', 'rollback']
    assert [str(stage) for stage in failures] == ['projection-owner-replacement']
    failures.clear()
    calls.clear()
    monkeypatch.setattr(svc, '_review_prepared_replacement_pass', lambda *a, **kw: review)
    passes = iter(((None, ledger, prep), (None, ledger, replace(prep, fingerprint='9' * 64))))
    monkeypatch.setattr(svc, '_read_preparation_pass', lambda *a, **kw: next(passes))
    assert svc.read_bound_decisions(**kwargs) is None and calls == ['begin', 'rollback']
    assert [str(stage) for stage in failures] == ['projection-owner-readback']
    failures.clear()
    calls.clear()
    monkeypatch.setattr(svc, '_read_preparation_pass', lambda *a, **kw: (None, ledger, prep))
    replacements = iter((review, replace(review, fingerprint='8' * 64)))
    monkeypatch.setattr(svc, '_review_prepared_replacement_pass', lambda *a, **kw: next(replacements))
    assert svc.read_bound_decisions(**kwargs) is None and calls == ['begin', 'rollback']


def test_live_decision_projection_refusal_reports_specific_fixed_stage(monkeypatch, capsys):
    import json
    from types import SimpleNamespace

    from scripts.devcontainer import runtime_decision_launcher as launcher
    from scripts.devcontainer import worker_authority_observation as obs

    selector = {
        'worker_identity': 'automation@fixture',
        'runtime_identity': 'a' * 64,
        'request_fingerprint': 'b' * 64,
        'execution_environment_digest': 'sha256:' + 'c' * 64,
    }
    monkeypatch.setattr(obs, 'read_worker_release', lambda *_: object())
    monkeypatch.setattr(
        obs, 'selected_ee_release', lambda: SimpleNamespace(manifest_digest=selector['execution_environment_digest'])
    )
    monkeypatch.setattr(obs, 'observe_local_worker', lambda *_: None)
    with pytest.raises(ValueError):
        launcher.deliver_runtime_decisions(
            project='fixture',
            cluster='fixture',
            head='d' * 40,
            image='sha256:' + 'e' * 64,
            connection_id=1,
            measurement={'statement': json.dumps({'selector': selector}).encode().hex(), 'signature': 'f' * 128},
            current=lambda: True,
            producer_pool=object(),
        )
    out = capsys.readouterr().out.splitlines()
    assert out[0] == 'REMOTE_PREFLIGHT_STAGE_REFUSED=runtime-decision-projection'
    assert len(out) == 2 and out[1].startswith(
        'REMOTE_PREFLIGHT_STAGE_TIMING=runtime-decision-projection; status=error; elapsed_ms='
    )
    assert out[1].endswith('; remaining_ms=not-set')


def test_signed_pair_has_identical_bounded_attempt_intent(current):
    import json

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.bootstrap import runtime_decision_operator as svc
    from scripts.devcontainer import runtime_decision_delivery as delivery
    from scripts.devcontainer.runtime_authority_install import RuntimeAuthorityPins

    p, keys, ledger, prep, review, scope, now, h = current
    review = replace(review, members=tuple(replace(member, expires_at=ledger.expires_at) for member in review.members))
    projection = svc.project_current_decisions(p, ledger, prep, review, scope, nonce='1' * 64, now=now)
    assert projection is not None and projection.attempt_intent.not_after > projection.expires_at
    wire = svc.encode_projection(projection)
    assert svc.decode_projection(wire, p, scope, nonce='1' * 64, now=now) == projection
    doc = json.loads(wire)
    doc['attempt_intent']['max_seconds'] = 61
    from app.common.credential_version_proof import canonical_statement

    assert svc.decode_projection(canonical_statement(doc), p, scope, nonce='1' * 64, now=now) is None
    roots = [Ed25519PrivateKey.generate().public_key().public_bytes_raw() for _ in range(2)]
    pins = RuntimeAuthorityPins(
        p.project, p.cluster, p.source_revision, 'sha256:' + 'e' * 64, '1' * 64, '2' * 64, *roots, '8' * 64, '9' * 64
    )
    candidates = delivery.decision_candidates(p, pins, projection, h.deployment.current.source, issued=now, now=now)
    assert candidates is not None
    a, t = (json.loads(c.statement) for c in candidates)
    assert a['attempt_intent'] == t['attempt_intent'] == json.loads(wire)['attempt_intent']
    assert a['expires_at'] == t['expires_at'] == projection.expires_at.isoformat()
    assert 'v2' in a['schema'] and 'v2' in t['schema']


@pytest.mark.parametrize(
    'fault', ['none', 'changed-preparation', 'changed-transition', 'changed-measurement', 'missing-admission']
)
def test_nested_paired_recheck_reads_one_complete_independent_snapshot(current, monkeypatch, fault):
    from app.infrastructure_automation import remote_paired_activation as paired

    p, _, ledger, prep, review, scope, _, _ = current
    full_scope = {
        **{k: scope[k] for k in ('worker_identity', 'runtime_identity', 'request_fingerprint')},
        'connection_id': p.connection_id,
        'maker_id': ledger.intent.actor_id,
        'checker_id': ledger.acknowledgement['acknowledged_by'],
    }
    admission, transition, snapshot = object(), object(), object()
    expected = paired._PairedPredecessors(ledger, prep, review, admission, transition, snapshot)
    calls = []
    replacement = replace(prep, fingerprint='9' * 64) if fault == 'changed-preparation' else prep
    monkeypatch.setattr(
        paired,
        '_read_preparation_pass',
        lambda *a, **kw: calls.append('fresh-preparation') or (None, ledger, replacement),
    )
    monkeypatch.setattr(
        paired, '_review_prepared_replacement_pass', lambda *a, **kw: calls.append('fresh-replacement') or review
    )
    monkeypatch.setattr(
        paired, 'read_transition_admission', lambda *a, **kw: object() if fault == 'changed-transition' else transition
    )
    monkeypatch.setattr(paired, '_transition_measurement_current', lambda *_: fault != 'changed-measurement')
    monkeypatch.setattr(
        paired,
        '_read_bound_runtime_admission',
        lambda *a, **kw: admission if kw['current']() and fault != 'missing-admission' else None,
    )
    assert paired._recheck_paired_predecessors(full_scope, expected) is (fault == 'none')
    assert calls == ['fresh-preparation', 'fresh-replacement']
