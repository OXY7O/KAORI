"""Disposable real closed-worker lifecycle qualification, no material or SSH.

Only the synthetic fixture volume name is remapped in the controller and
independent observer. All canonical worker launch/identity and signed
lifecycle validations remain real. Stop after exact start readback, or
fail closed and retire the exact local generation.
"""

import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import MethodType

from scripts.devcontainer.worker_combined_technical_lifecycle_role import PreparedLifecycleObserver, lifecycle_role_args
from scripts.devcontainer.worker_combined_technical_material_transport import read_broker_public_pin
from scripts.devcontainer.worker_combined_technical_native_worker import CombinedNativeWorker
from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role
from scripts.devcontainer.worker_result_network import GateBinding, ResultNetworkGate
from tests.integrations.combined_prepared_roles_native_4800 import docker, require


def prepare_worker(q, b, reservation, owner, label):
    from scripts.devcontainer import worker_combined_technical_launch as launch
    from scripts.devcontainer import worker_combined_technical_native_worker as worker_module
    from scripts.devcontainer import worker_result_launch as result_launch

    require(q['worker_start'] is True and q['volume'].startswith('kaori-qa-prepared-'))
    for module in (launch, worker_module, result_launch):
        module.VOLUME = q['volume']
    gate = ResultNetworkGate(
        GateBinding(
            b.project, q['network_id'], q['provider_id'], q['provider_address'], q['gate_image'], reservation.nonce
        )
    )
    observer = PreparedLifecycleObserver(
        b,
        reservation,
        q['request_fp'],
        broker_pin=q['broker_pin'],
        gate_image=q['gate_image'],
        docker=lambda *args: docker(args[0], '--label', label, *args[1:]) if args[0] == 'create' else docker(*args),
    )
    # The isolated volume's exact name is derived from the test-owned
    # project; do not patch any mount qualification, signing or clock.
    code = """
import sys
from scripts.devcontainer import worker_combined_technical_launch as launch, worker_result_launch as result
volume=sys.argv.pop()
assert volume.startswith('kaori-qa-prepared-') and sys.argv[1].endswith(volume.rsplit('-',1)[-1])
launch.VOLUME=result.VOLUME=volume
from scripts.devcontainer.worker_combined_technical_lifecycle_role import main
main()
"""

    def role_args(self, role):
        require(role == 'observer')
        args = lifecycle_role_args(self.bound, self.reservation, broker_pin=self.broker_pin, gate_image=self.gate_image)
        pos = args.index(b.image)
        require(
            args[pos + 1 : pos + 4] == ['-B', '-m', 'scripts.devcontainer.worker_combined_technical_lifecycle_role']
        )
        return [*args[: pos + 2], '-c', code, *args[pos + 4 :], q['volume']]

    def qualified(self, role, row, phase):
        return _qualify_fixed_role(b.image, self._role_args(role), self.ids[role], self.image_env, row, phase=phase)

    observer._role_args = MethodType(role_args, observer)
    observer._qualified = MethodType(qualified, observer)
    worker = CombinedNativeWorker(
        b,
        gate,
        reservation,
        broker_pin=q['broker_pin'],
        read_broker_pin=read_broker_public_pin,
        current=owner.binding_current,
        split_receipt=q.get('split_start_only') is True,
        split_collect=q.get('split_start_only') is True and q.get('full_collect') is True,
    )
    try:
        gate.__enter__()
        worker.prepare()
        require(gate.closed_namespace())
        deadline = datetime.now(UTC) + timedelta(seconds=45)
        observer.create(deadline)
        observer.start(deadline)
        require(observer.binding_current())
        print('ACTUAL_NATIVE_FIXTURE_CLOSED_GATE_WORKER_PREPARED=PASS', flush=True)
        return worker, observer
    except Exception:
        if not worker.create_attempted:
            require(worker.abandon_prepared())
        if observer.attempted:
            require(observer.close(datetime.now(UTC) + timedelta(seconds=45)))
        raise


@contextmanager
def profile_key_pair(started_at):
    """Report phase durations only; leave real operations and deadlines unchanged."""
    from scripts.devcontainer import worker_combined_technical_prepared_group as owner_module

    original = owner_module.run_prepared_key_pair

    def timed(name, call):
        def invoke(*args, **kwargs):
            before = time.monotonic()
            try:
                result = call(*args, **kwargs)
                print(
                    f'ACTUAL_NATIVE_FIXTURE_KEY_STAGE={name}; status={"ok" if result is not None and result is not False else "refused"}; seconds={time.monotonic() - before:.3f}; offer_age={(datetime.now(UTC) - started_at).total_seconds():.3f}',
                    flush=True,
                )
                return result
            except Exception:
                print(
                    f'ACTUAL_NATIVE_FIXTURE_KEY_STAGE={name}; status=error; seconds={time.monotonic() - before:.3f}; offer_age={(datetime.now(UTC) - started_at).total_seconds():.3f}',
                    flush=True,
                )
                raise

        return invoke

    def pair(*args, **kwargs):
        for name in ('read_owner', 'reviewer_exchange', 'binding_current'):
            kwargs[name] = timed(name, kwargs[name])
        reader = kwargs['custody_reader']
        writer = kwargs['custody_writer']

        class Reader:
            def readline(self, *a, **kw):
                return timed('custody-read', reader.readline)(*a, **kw)

        class Writer:
            def write(self, *a, **kw):
                return timed('custody-write', writer.write)(*a, **kw)

            def flush(self):
                return writer.flush()

        kwargs['custody_reader'] = Reader()
        kwargs['custody_writer'] = Writer()
        return original(*args, **kwargs)

    print(f'ACTUAL_NATIVE_FIXTURE_KEY_OFFER_AGE={(datetime.now(UTC) - started_at).total_seconds():.3f}', flush=True)
    owner_module.run_prepared_key_pair = pair
    try:
        yield
    finally:
        owner_module.run_prepared_key_pair = original


def open_split_receipt_only(value, worker, observer, owner, p):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from app.infrastructure_automation.remote_combined_technical_key import verify_combined_technical_key_receipt
    from scripts.devcontainer.worker_combined_technical_key_delivery import CombinedReceiptPreparationContext
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins

    def read_pins():
        return read_native_owner_pins(p, worker.bound.image)

    started_at, offer, observation = worker.open(value, observer)
    sleep = (started_at + timedelta(seconds=6) - datetime.now(UTC)).total_seconds()
    if sleep > 0:
        time.sleep(sleep)
    begin = time.monotonic()
    pins = read_pins()
    require(pins is not None)
    context = CombinedReceiptPreparationContext(value, offer, started_at, observation)
    receipt = owner.result_receipt(p, *pins, context, read_pins=read_pins)
    require(type(receipt) is bytes)
    verified = verify_combined_technical_key_receipt(
        receipt,
        binding=value.binding,
        root_key=Ed25519PublicKey.from_public_bytes(p.runtime_root),
        not_before=started_at,
        not_after=value.attempt.consumed.expires_at,
        now=datetime.now(UTC),
    )
    require(verified.result_key == offer.public_key and verified.issued_at >= started_at + timedelta(seconds=5))
    require(worker.gate.closed_namespace() and not worker.material_opened and worker.client.phase == 'offered')
    print('ACTUAL_NATIVE_FIXTURE_RESULT_KEY_CUSTODY=PASS; seconds=%.3f' % (time.monotonic() - begin), flush=True)
    print(
        f'ACTUAL_NATIVE_SPLIT_RECEIPT_ONLY=PASS; offer_age={(datetime.now(UTC) - started_at).total_seconds():.3f}s',
        flush=True,
    )


def open_split_fresh_start(value, worker, observer, owner, p, *, full_collect=False):
    import secrets

    from app.bootstrap.combined_technical_fresh_start_request import fresh_owner_request_wire
    from app.infrastructure_automation.remote_combined_technical_fresh_worker_wire import (
        decode_fresh_worker_challenge,
        decode_fresh_worker_confirmation,
    )
    from app.infrastructure_automation.remote_combined_technical_start_admission import CombinedFreshWorkerStart
    from app.infrastructure_automation.remote_combined_technical_start_proof import CombinedFreshStartContext
    from scripts.devcontainer.worker_combined_technical_fresh_owner_transport import (
        fresh_review_frame,
        invoke_fresh_owner,
    )
    from scripts.devcontainer.worker_combined_technical_key_delivery import CombinedReceiptPreparationContext
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins

    def read_pins():
        return read_native_owner_pins(p, worker.bound.image)

    started_at, offer, observation = worker.open(value, observer)
    sleep = (started_at + timedelta(seconds=6) - datetime.now(UTC)).total_seconds()
    if sleep > 0:
        time.sleep(sleep)
    begin = time.monotonic()
    pins = read_pins()
    require(pins is not None)
    receipt = owner.result_receipt(
        p, *pins, CombinedReceiptPreparationContext(value, offer, started_at, observation), read_pins=read_pins
    )
    require(type(receipt) is bytes)
    print('ACTUAL_NATIVE_FIXTURE_RESULT_KEY_CUSTODY=PASS; seconds=%.3f' % (time.monotonic() - begin), flush=True)
    context = CombinedFreshStartContext(
        value.binding, value.attempt, value.authority, value.reservation, offer, started_at, observation, receipt
    )
    captures = []
    body = fresh_owner_request_wire('reserve', context, value.targets, nonce=secrets.token_hex(32))
    owner.exchange_deadline = min(observation.expires_at, value.attempt.consumed.expires_at)
    reserved = invoke_fresh_owner(
        worker.bound,
        body,
        read_pins=read_pins,
        exchange=owner.exchange,
        capture_committed=lambda nonce, raw: captures.append((nonce, raw)),
    )
    require(reserved.status == 'committed' and len(captures) == 1)
    nonce, reply = captures.pop()
    print('ACTUAL_NATIVE_FIXTURE_FRESH_RESERVATION=PASS', flush=True)
    challenge_wire = owner.exchange(
        'combined-fresh-challenge-review',
        fresh_review_frame('challenge', body, nonce, reply),
        20,
        secrets.token_hex(32),
    )
    decoded = decode_fresh_worker_challenge(
        challenge_wire, mounted=value, offer=offer, offer_issued_at=started_at, now=datetime.now(UTC)
    )
    require(decoded is not None and decoded[1] == reserved.value)
    challenge = decoded[2]
    owner.exchange_deadline = challenge.expires_at
    try:
        proof = worker.fresh_challenge(context, reserved.value, challenge)
        require(proof is not None)
        body = fresh_owner_request_wire(
            'start', context, value.targets, nonce=reserved.value.nonce, reservation=reserved.value, proof=proof
        )
        started = invoke_fresh_owner(
            worker.bound,
            body,
            read_pins=read_pins,
            exchange=owner.exchange,
            capture_committed=lambda nonce, raw: captures.append((nonce, raw)),
        )
        print('ACTUAL_NATIVE_FIXTURE_FRESH_OWNER_OUTCOME=' + started.status, flush=True)
        require(started.status == 'committed' and len(captures) == 1)
        print(
            f'ACTUAL_NATIVE_FIXTURE_WORKER_START_COMMIT=PASS; seconds={(datetime.now(UTC) - challenge.issued_at).total_seconds():.3f}',
            flush=True,
        )
        nonce, reply = captures.pop()
        confirmation_wire = owner.exchange(
            'combined-fresh-confirm-review',
            fresh_review_frame('confirm', body, nonce, reply),
            20,
            secrets.token_hex(32),
        )
        start = CombinedFreshWorkerStart(context, proof)
        confirmation = decode_fresh_worker_confirmation(
            confirmation_wire, start=start, reservation=reserved.value, now=datetime.now(UTC)
        )
        require(confirmation is not None and confirmation.started == started.value)
        require(worker.confirm_fresh_start(start, reserved.value, confirmation))
        elapsed = (datetime.now(UTC) - challenge.issued_at).total_seconds()
        require(elapsed < 5 and worker.gate.closed_namespace() and not worker.material_opened)
        print(f'ACTUAL_NATIVE_FIXTURE_WORKER_START_READBACK=PASS; seconds={elapsed:.3f}', flush=True)
    finally:
        owner.exchange_deadline = None
    if not full_collect:
        return

    from app.bootstrap.combined_technical_poststart_operator import fresh_poststart_basis
    from app.infrastructure_automation.remote_combined_technical_confirmed_start import ConfirmedFreshWorkerStart
    from scripts.devcontainer.worker_combined_technical_parent import CombinedOpenedWorker
    from scripts.devcontainer.worker_combined_technical_poststart_client import CombinedPostStartClient

    acceptance = worker.client.fresh_acceptance
    require(acceptance is not None and worker.gate.closed_namespace() and not worker.material_opened)
    confirmed = ConfirmedFreshWorkerStart(start, reserved.value, confirmation, acceptance)
    body = fresh_owner_request_wire(
        'confirm',
        context,
        value.targets,
        nonce=reserved.value.nonce,
        reservation=reserved.value,
        proof=proof,
        confirmation=confirmation,
        acceptance=acceptance,
    )
    committed = invoke_fresh_owner(worker.bound, body, read_pins=read_pins, exchange=owner.exchange)
    require(committed.status == 'committed' and committed.value is not None)
    require(worker.gate.closed_namespace() and not worker.material_opened)
    print('ACTUAL_NATIVE_FIXTURE_FRESH_ACCEPTANCE_COMMITTED=PASS', flush=True)
    post = CombinedPostStartClient(
        worker.bound,
        fresh_poststart_basis(confirmed, value.targets),
        committed.value,
        read_pins=read_pins,
        exchange=owner.exchange,
    )
    opened = CombinedOpenedWorker(confirmed, observation)
    replacement = post.replace(opened, committed.value)
    require(replacement.status == 'committed' and post.read_replacement(opened) == replacement.value)
    print('ACTUAL_NATIVE_FIXTURE_REPLACEMENT_COMMITTED=PASS', flush=True)
    marked = post.material(opened, replacement.value)
    require(marked.status == 'committed')
    material = post.read_material(opened)
    require(material is not None and material[1] == marked.value)
    require(worker.gate.closed_namespace() and not worker.material_opened)
    print('ACTUAL_NATIVE_FIXTURE_MATERIAL_READBACK_CLOSED=PASS', flush=True)
    plan, receipt = material
    wire = worker.collect(
        plan,
        receipt,
        replacement.value,
        read_proof=lambda nonce: post.material_current_proof(
            opened, plan, receipt, replacement.value, broker_pin=worker.broker_pin, nonce=nonce
        ),
    )
    require(wire is not None)
    print('ACTUAL_NATIVE_FIXTURE_COMBINED_NATIVE_COLLECTION=PASS', flush=True)
    removal = worker.remove(observer)
    require(removal is not None)
    result = post.commit_result(opened, receipt, wire, removal)
    require(result.status == 'committed' and post.read_result(result.value).result_fingerprint == result.value)
    margin = (value.attempt.consumed.expires_at - datetime.now(UTC)).total_seconds()
    print(f'ACTUAL_NATIVE_FIXTURE_FRESH_FULL_RESULT=PASS; remaining_seconds={margin:.3f}', flush=True)


def open_and_start(value, worker, observer, owner, p, projection, publisher):
    from scripts.devcontainer.worker_combined_technical_key_delivery import CombinedKeyContext
    from scripts.devcontainer.worker_combined_technical_native_parent import CombinedNativePorts
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_combined_technical_parent import CombinedOpenedWorker

    b = worker.bound

    def read_pins():
        return read_native_owner_pins(p, b.image)

    begin = time.monotonic()
    started_at, offer, observation = worker.open(value, observer)
    print('ACTUAL_NATIVE_FIXTURE_WORKER_OFFER_OBSERVED=PASS; seconds=%.3f' % (time.monotonic() - begin), flush=True)
    pins = read_pins()
    require(pins is not None)
    with profile_key_pair(started_at):
        start = owner.result_key(
            p, *pins, CombinedKeyContext(value, offer, started_at, observation), read_pins=read_pins
        )
    require(start is not None and start.offer == offer and start.observation == observation)
    print(
        f'ACTUAL_NATIVE_FIXTURE_RESULT_KEY_CUSTODY=PASS; seconds={(datetime.now(UTC) - started_at).total_seconds():.3f}',
        flush=True,
    )
    ports = CombinedNativePorts(
        b,
        value.reservation,
        projection,
        value.binding,
        value.authority,
        owner,
        publisher,
        observer,
        worker,
        read_pins=read_pins,
        current=owner.binding_current,
        clock=lambda: datetime.now(UTC),
    )
    ports.attempt = value.attempt
    ports.opened = opened = CombinedOpenedWorker(start, observation)
    committed = ports.start(opened)
    require(committed.status == 'committed' and committed.value is not None)
    require(ports.read_started(opened) == committed.value and ports.start_confirmed)
    require(worker.gate.closed_namespace() and not worker.material_opened)
    print(
        f'ACTUAL_NATIVE_FIXTURE_WORKER_START_READBACK=PASS; seconds={(datetime.now(UTC) - started_at).total_seconds():.3f}',
        flush=True,
    )


def qualify_parent_start(
    intent,
    authority,
    read_pins,
    worker,
    observer,
    owner,
    projection,
    publisher,
    *,
    material_stage=False,
    full_collect=False,
    stress_bound=False,
):
    """Exercise the real native parent sequence; refuse at test-only material boundary."""
    from scripts.devcontainer.worker_combined_technical_native_parent import CombinedNativePorts
    from scripts.devcontainer.worker_combined_technical_parent import CombinedOwnerReply, run_combined_preflight

    class ClosedOnlyPorts(CombinedNativePorts):
        def open(self, reservation, attempt):
            if stress_bound and not self.split_receipt:
                original = owner.result_key

                def profiled_key(p, pins, roots, context, *, read_pins):
                    with profile_key_pair(context.started_at):
                        return original(p, pins, roots, context, read_pins=read_pins)

                owner.result_key = profiled_key
                try:
                    opened = super().open(reservation, attempt)
                finally:
                    owner.result_key = original
            else:
                opened = super().open(reservation, attempt)
            print(
                f'ACTUAL_NATIVE_FIXTURE_RESULT_KEY_CUSTODY=PASS; seconds={(datetime.now(UTC) - opened.start.started_at).total_seconds():.3f}',
                flush=True,
            )
            return opened

        def start(self, opened):
            before = time.monotonic()
            outcome = super().start(opened)
            if stress_bound:
                status = 'ok' if outcome.status == 'committed' else 'refused'
                print(
                    f'ACTUAL_NATIVE_FIXTURE_KEY_STAGE=worker-start; status={status}; seconds={time.monotonic() - before:.3f}; offer_age={(datetime.now(UTC) - opened.start.started_at).total_seconds():.3f}',
                    flush=True,
                )
            if outcome.status == 'committed':
                if self.split_receipt:
                    accepted = self.confirmed_opened.start
                    elapsed = (
                        accepted.acceptance.accepted_at - accepted.start.proof.challenge.issued_at
                    ).total_seconds()
                    require(0 <= elapsed < 5)
                    print(f'ACTUAL_NATIVE_FIXTURE_FRESH_ACCEPTANCE_COMMITTED=PASS; seconds={elapsed:.3f}', flush=True)
                print(
                    f'ACTUAL_NATIVE_FIXTURE_WORKER_START_COMMIT=PASS; seconds={(datetime.now(UTC) - opened.start.started_at).total_seconds():.3f}',
                    flush=True,
                )
            return outcome

        def read_started(self, opened):
            already = self.start_confirmed
            value = super().read_started(opened)
            if value is not None and self.start_confirmed and not already:
                print(
                    f'ACTUAL_NATIVE_FIXTURE_WORKER_START_READBACK=PASS; seconds={(datetime.now(UTC) - opened.start.started_at).total_seconds():.3f}',
                    flush=True,
                )
            return value

        def replace(self, opened, started):
            require(self.start_confirmed and self.started == started and worker.gate.closed_namespace())
            require(not worker.material_opened)
            if material_stage:
                result = super().replace(opened, started)
                if result.status == 'committed':
                    print('ACTUAL_NATIVE_FIXTURE_REPLACEMENT_COMMITTED=PASS', flush=True)
                return result
            print('ACTUAL_NATIVE_FIXTURE_PARENT_CLOSED_BOUNDARY=PASS', flush=True)
            return CombinedOwnerReply('refused')

        def material(self, opened, replacement):
            require(material_stage and worker.gate.closed_namespace() and not worker.material_opened)
            result = super().material(opened, replacement)
            if result.status == 'committed':
                print('ACTUAL_NATIVE_FIXTURE_MATERIAL_MARKER=PASS', flush=True)
            return result

        def collect(self, opened, plan, receipt, replacement):
            require(material_stage and worker.gate.closed_namespace() and not worker.material_opened)
            require(self.read_material(opened) == (plan, receipt))
            print('ACTUAL_NATIVE_FIXTURE_MATERIAL_READBACK_CLOSED=PASS', flush=True)
            if full_collect:
                original_collect = worker.client.collect
                original_activate = worker.gate.activate
                original_owner = self.post.material_current_proof
                proof_count = 0
                proof_seconds = 0.0
                owner_seconds = 0.0
                client_seconds = 0.0
                activation_seconds = 0.0

                def owner_timed(*args, **kw):
                    nonlocal owner_seconds
                    began = time.monotonic()
                    try:
                        return original_owner(*args, **kw)
                    finally:
                        owner_seconds += time.monotonic() - began

                def collect_timed(*args, read_proof, **kw):
                    nonlocal client_seconds

                    def proof_timed(nonce):
                        nonlocal proof_count, proof_seconds
                        proof_count += 1
                        began = time.monotonic()
                        try:
                            return read_proof(nonce)
                        finally:
                            proof_seconds += time.monotonic() - began

                    began = time.monotonic()
                    try:
                        return original_collect(*args, read_proof=proof_timed, **kw)
                    finally:
                        client_seconds += time.monotonic() - began

                def activate_timed(*args, **kw):
                    nonlocal activation_seconds
                    began = time.monotonic()
                    try:
                        return original_activate(*args, **kw)
                    finally:
                        activation_seconds += time.monotonic() - began

                worker.client.collect = collect_timed
                worker.gate.activate = activate_timed
                self.post.material_current_proof = owner_timed
                try:
                    wire = super().collect(opened, plan, receipt, replacement)
                finally:
                    worker.client.collect = original_collect
                    worker.gate.activate = original_activate
                    self.post.material_current_proof = original_owner
                    print(
                        f'ACTUAL_NATIVE_FIXTURE_COLLECTION_TIMING=proofs:{proof_count}; proof_seconds:{proof_seconds:.3f}; owner_seconds:{owner_seconds:.3f}; client_seconds:{client_seconds:.3f}; activation_seconds:{activation_seconds:.3f}',
                        flush=True,
                    )
                if wire is not None:
                    print('ACTUAL_NATIVE_FIXTURE_COMBINED_NATIVE_COLLECTION=PASS', flush=True)
                return wire
            return None

    # Measure the actual unchanged canonical call boundary, without logging
    # private bodies, signatures, credentials or host metadata.
    def measured(name, method):
        def call(self, *args, **kwargs):
            before = time.monotonic()
            try:
                value = method(self, *args, **kwargs)
                status = (
                    'ok'
                    if value is not None and getattr(value, 'status', 'current') in ('committed', 'current')
                    else 'refused'
                )
                return value
            except Exception:
                status = 'error'
                raise
            finally:
                left = (self.attempt.consumed.expires_at - datetime.now(UTC)).total_seconds() if self.attempt else -1
                print(
                    f'ACTUAL_NATIVE_FIXTURE_PARENT_TIMING={name}; status={status}; seconds={time.monotonic() - before:.3f}; remaining={left:.3f}',
                    flush=True,
                )

        return call

    if owner.split_receipt:
        for name in (
            'read_authority',
            'admit',
            'read_attempt',
            'open',
            'start',
            'read_started',
            'replace',
            'read_replacement',
            'material',
            'read_material',
            'collect',
            'remove',
            'commit_result',
            'read_result',
        ):
            setattr(ClosedOnlyPorts, name, measured(name, getattr(ClosedOnlyPorts, name)))

    ports = ClosedOnlyPorts(
        worker.bound,
        worker.reservation,
        projection,
        intent.binding,
        authority,
        owner,
        publisher,
        observer,
        worker,
        read_pins=read_pins,
        current=owner.binding_current,
        clock=lambda: datetime.now(UTC),
    )
    result = run_combined_preflight(
        intent.binding,
        projection.target.targets,
        worker.reservation,
        ports,
        worker_image_digest=worker.image_id,
    )
    print('ACTUAL_NATIVE_FIXTURE_PARENT_OUTCOME=' + result.status + '; stage=' + result.stage, flush=True)
    if full_collect:
        if ports.split_receipt and result.status == 'partial_recorded':
            remaining = (ports.attempt.consumed.expires_at - datetime.now(UTC)).total_seconds()
            print(f'ACTUAL_NATIVE_FIXTURE_FRESH_FULL_RESULT=PASS; remaining_seconds={remaining:.3f}', flush=True)
        require(
            result.status == 'partial_recorded'
            and result.stage == 'complete'
            and result.local_removed
            and result.result_fingerprint is not None
        )
    elif stress_bound:
        require(
            not material_stage
            and result.status == 'incomplete'
            and result.stage in ('worker-start', 'credential-replacement')
            and result.local_removed
        )
    else:
        require(
            result.status == 'incomplete'
            and result.stage == ('read-only-collection' if material_stage else 'credential-replacement')
            and result.local_removed
        )
    require(
        not result.execution_authorized
        and not result.full_preflight_verified
        and worker.material_opened is full_collect
    )
    print('ACTUAL_NATIVE_FIXTURE_PARENT_SEQUENCE=PASS', flush=True)


def close_worker(worker, observer):
    try:
        if worker.create_attempted:
            proof = worker.removed_proof if worker.removal_attempted else worker.remove(observer)
            if proof is not None:
                print('ACTUAL_NATIVE_FIXTURE_SIGNED_WORKER_REMOVAL=PASS', flush=True)
            # A refusal before an independent created proof cannot produce
            # signed removal evidence. Require exact local absence regardless.
            require(
                not worker.identifier or not docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + worker.identifier)
            )
            require(worker.gate.identifier is None and not worker.identity_ready)
            if observer.created_proof is not None:
                require(proof is not None)
        else:
            require(worker.abandon_prepared())
    finally:
        require(observer.close(datetime.now(UTC) + timedelta(seconds=45)))
