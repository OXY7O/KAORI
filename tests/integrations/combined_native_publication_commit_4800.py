"""Native publication qualification with real protected TLS owner transactions.

Fixture-only upstream target/permission, paired registry metadata and
purpose key oracle. The actual native owner consumes one attempt, independently
re-reads it, and the actual root writer publishes only the authenticated
committed authority. A distinct native readonly role reads back exact files.
No provider, live authority, host, execution or worker is used.
"""

from __future__ import annotations

import json
import os
import stat
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MethodType
from uuid import uuid4

from app.bootstrap.combined_technical_owner_operator import admission_request_wire
from app.infrastructure_automation.remote_combined_technical_admission import combined_intent_role_statement
from scripts.devcontainer import worker_combined_technical_decisions as decisions
from scripts.devcontainer.worker_authority_observation import (
    ObservedDeploymentWorker,
    ObservedWorkerAndEE,
    VerifiedRegistryWorker,
    read_worker_release,
    selected_ee_release,
)
from scripts.devcontainer.worker_authority_principals import (
    RoleProof,
    observer_content_ref,
    registry_content_ref,
    role_statement,
)
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority
from scripts.devcontainer.worker_combined_technical_owner_transport import (
    invoke_combined_admission_owner,
    read_native_owner_pins,
)
from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role
from scripts.devcontainer.worker_combined_technical_publication_group import PreparedPublicationGroup
from scripts.devcontainer.worker_combined_technical_publication_role import publication_role_args
from scripts.devcontainer.worker_combined_technical_request_transport import collect_current_combined_request
from tests.integrations.combined_prepared_roles_native_4800 import docker, require
from tests.integrations.combined_publication_native_4800 import _REMAP

_ORACLE = Path('/fixture-oracle')
_NAMES = ('observer', 'provenance', 'admission', 'transition')


def read_oracle(p, pins, *, actual_signing=False):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    require(os.geteuid() == 0 and os.statvfs(_ORACLE).f_flag & os.ST_RDONLY)
    names = _NAMES[:2] if actual_signing else _NAMES
    require(set(path.name for path in _ORACLE.iterdir()) == {name + '.pem' for name in names})
    keys = {}
    publics = dict(
        zip(_NAMES, (p.observer_key, p.provenance_key, pins.admission_root, pins.transition_root), strict=True)
    )
    for name in names:
        path = _ORACLE / (name + '.pem')
        info = path.lstat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == 0
            and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_nlink == 1
        )
        raw = path.read_bytes()
        require(0 < len(raw) <= 512)
        key = serialization.load_pem_private_key(raw, password=None)
        require(type(key) is Ed25519PrivateKey or isinstance(key, Ed25519PrivateKey))
        require(key.public_key().public_bytes_raw() == publics[name])
        keys[name] = key
    return keys


def synthetic_observation(p, req, keys):
    from tests.integrations.test_worker_authority_controller_6460 import PROJECT, _fixture

    _, deployment, *_ = _fixture()
    # Explicit synthetic Docker metadata; not a capture of any live consumer.
    volume = json.loads(json.dumps(deployment.volume).replace(PROJECT, p.project))
    consumers = json.loads(json.dumps(deployment.consumers).replace(PROJECT, p.project))
    worker = read_worker_release(Path('/workspace/kaori'))
    ee = selected_ee_release()
    for row in consumers.values():
        row['Image'] = worker.config_digest
    now = datetime.now(UTC)
    wr = VerifiedRegistryWorker(worker, 'a' * 64, now - timedelta(seconds=1), now + timedelta(seconds=180))
    er = VerifiedRegistryWorker(ee, 'b' * 64, now - timedelta(seconds=1), now + timedelta(seconds=180))
    observed = ObservedDeploymentWorker(
        worker,
        p.project,
        deployment.current.worker_identity,
        deployment.current.runtime_id,
        worker.source_revision,
        now,
        volume,
        consumers,
    )
    paired = ObservedWorkerAndEE(
        observed,
        ee,
        er.evidence_ref,
        req.decision.request.request_fingerprint,
        req.decision.acknowledgement_fingerprint,
        now,
        'c' * 64,
    )
    selector = decisions.combined_observation_selector(req)

    def signed(role, operation, ref):
        nonce = uuid4().hex * 2
        statement = role_statement(
            p,
            role=role,
            operation=operation,
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        return RoleProof(statement, keys[role].sign(statement), nonce)

    op = signed('observer', 'observe-worker-ee', observer_content_ref(selector, paired))
    wp = signed('provenance', 'verify-registry', registry_content_ref(wr))
    ep = signed('provenance', 'verify-registry', registry_content_ref(er))
    return decisions.NativeCombinedObservation(paired, wr, er, op, op.nonce, (wp, ep), (wp.nonce, ep.nonce))


def fixture_publication_group(bound, reservation, request_fp, label):
    group = PreparedPublicationGroup(
        bound,
        reservation,
        request_fp,
        docker=lambda *a: docker(a[0], '--label', label, *a[1:]) if a[0] == 'create' else docker(*a),
    )

    def role_args(self, role):
        args = publication_role_args(self.bound, self.reservation, role)
        pos = args.index(self.bound.image)
        require(
            args[pos + 1 : pos + 4] == ['-B', '-m', 'scripts.devcontainer.worker_combined_technical_publication_role']
        )
        return [*args[: pos + 2], '-c', _REMAP, *args[pos + 4 :]]

    def qualified(self, role, row, phase):
        return _qualify_fixed_role(
            self.bound.image,
            self._role_args(role),
            self.ids[role],
            self.image_env,
            row,
            phase=phase,
            publication_writer=role == 'writer',
        )

    group._role_args = MethodType(role_args, group)
    group._qualified = MethodType(qualified, group)
    return group


def fixture_native_decisions(bound, reservation, request_fp, label):
    from scripts.devcontainer.worker_combined_technical_decision_group import PreparedNativeDecisionGroup
    from scripts.devcontainer.worker_combined_technical_decision_role import decision_role_args
    from scripts.devcontainer.worker_combined_technical_public_release import CombinedPublicRelease

    release = CombinedPublicRelease(bound, reservation)
    release.prepare()
    group = PreparedNativeDecisionGroup(
        bound,
        reservation,
        request_fp,
        public_release=release,
        docker=lambda *a: docker(a[0], '--label', label, *a[1:]) if a[0] == 'create' else docker(*a),
    )
    # The paired observation is explicitly synthetic, with the oracle's
    # appointed observer/provenance keys. Only for this fixture, the actual
    # measurement role skips the live daemon capture exchange and accepts
    # the already authenticated context. All current challenges and
    # purpose signer/reviewer entrypoints remain the production ones.
    code = """
from scripts.devcontainer import worker_combined_technical_decision_role as role
original=role.serve_measurement
def synthetic_pair(*a,**kw):
    assert kw.pop('require_pair') is True
    return original(*a,**kw,require_pair=False)
role.serve_measurement=synthetic_pair
role.main()
"""

    def args(self, role):
        value = decision_role_args(
            self.bound,
            self.reservation,
            self.request_fingerprint,
            role,
            release_digest=self.public_release.digest if role == 'measurement' else None,
        )
        if role == 'measurement':
            pos = value.index(self.bound.image)
            require(
                value[pos + 1 : pos + 4] == ['-B', '-m', 'scripts.devcontainer.worker_combined_technical_decision_role']
            )
            return [*value[: pos + 2], '-c', code, *value[pos + 4 :]]
        return value

    def qualified(self, role, row, phase):
        return _qualify_fixed_role(
            self.bound.image, self._role_args(role), self.ids[role], self.image_env, row, phase=phase
        )

    group._role_args = MethodType(args, group)
    group._qualified = MethodType(qualified, group)
    return group, release


def publish_from_current_projection(
    b, p, reservation, projection, owner, publisher, *, native_decisions=None, prepare_only=False
):
    scope = {'request_fingerprint': projection.decision.request.request_fingerprint}

    def read_pins():
        return read_native_owner_pins(p, b.image)

    pinset = read_pins()
    require(pinset is not None)
    pins, roots = pinset
    keys = read_oracle(p, pins, actual_signing=native_decisions is not None)
    req = decisions.CombinedNativeRequest(projection.source, projection.target, projection.decision)

    def current():
        value = collect_current_combined_request(b, scope, exchange=owner.exchange)
        if value is None or (value.source, value.target, value.decision) != (req.source, req.target, req.decision):
            return None
        return value.decision, value.target

    observation = synthetic_observation(p, req, keys)
    start = time.monotonic()
    if native_decisions is not None:
        native_decisions.captured_observation = observation
        result = native_decisions.run(owner, observation, read_pins=read_pins)
        require(result is not None)
        intent, authority = result
        print('ACTUAL_NATIVE_FIXTURE_PURPOSE_SIGNING=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)
    else:
        measured = decisions.prepare_combined_native_measurement(
            p,
            pins,
            roots,
            req,
            observation,
            keys['observer'],
            now=datetime.now(UTC),
            read_current=current,
        )
        require(measured is not None)
        intent = decisions.prepare_combined_native_intent(
            p,
            pins,
            roots,
            req,
            observation,
            measured,
            now=datetime.now(UTC),
            read_current=current,
        )
        require(intent is not None)
        wire = json.loads(intent.intent_wire)
        authority = decisions.assemble_combined_native_authority(
            p,
            pins,
            roots,
            req,
            observation,
            measured,
            intent,
            maker_signature=keys['admission'].sign(combined_intent_role_statement(wire, 'maker')),
            checker_signature=keys['transition'].sign(combined_intent_role_statement(wire, 'checker')),
            now=datetime.now(UTC),
            read_current=current,
        )
        require(authority is not None)
        print('ACTUAL_NATIVE_FIXTURE_SIGNED_AUTHORITY=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)

    if prepare_only:
        return intent, authority, read_pins

    # No repeated write: the native owner commits and independently re-reads.
    def call(operation):
        return invoke_combined_admission_owner(
            b,
            admission_request_wire(operation, intent.binding, req.target.targets, authority),
            read_pins=read_pins,
            clock=lambda: datetime.now(UTC),
            exchange=owner.exchange,
        )

    start = time.monotonic()
    staged = call('consume')
    require(staged.status == 'committed' and staged.value is not None)
    received = call('read')
    require(received.status == 'current' and received.value == staged.value)
    print('ACTUAL_NATIVE_FIXTURE_CONSUME_READBACK=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)
    value = MountedCombinedAuthority(authority, intent.binding, req.target.targets, staged.value, reservation)
    start = time.monotonic()
    outcome = publisher.run(owner, value, read_pins=read_pins)
    require(outcome.status == 'published' and outcome.files_fingerprint is not None)
    print('ACTUAL_NATIVE_FIXTURE_PUBLICATION_COMMITTED=PASS; seconds=%.3f' % (time.monotonic() - start), flush=True)
    require(datetime.now(UTC) < staged.value.consumed.expires_at)
    print('ACTUAL_NATIVE_FIXTURE_PUBLICATION_WITHIN_ATTEMPT=PASS', flush=True)
    return value
