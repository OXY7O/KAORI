"""Distinct fixed v4 selected-EE launch contract and native observer capture.

Source-only contract: no registered dispatch, volume creation, credential
provision or live launcher. Native readbacks are only for the independently
qualified exact disposable namespace; no SSH or provider operation here.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_admission import verify_combined_attempt_admission
from app.infrastructure_automation.remote_combined_technical_binding import CombinedTechnicalResultBinding
from app.infrastructure_automation.remote_combined_technical_controller import (
    CombinedControllerAuthority,
    CombinedStagedAttempt,
    _record,
)
from app.infrastructure_automation.remote_combined_technical_lifecycle import (
    CombinedLaunchReservation,
    CombinedLifecycleObservation,
    lifecycle_statement,
    valid_reservation,
    verify_lifecycle_observation,
)
from app.infrastructure_automation.remote_combined_technical_session import (
    CombinedKeyOffer,
    combined_key_offer_statement,
)
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.platform_operations.jobs.fingerprint import payload_fingerprint
from scripts.devcontainer.portable_docker import VOLUME, private_subpath
from scripts.devcontainer.worker_authority_observation import selected_ee_release
from scripts.devcontainer.worker_authority_principals import PrincipalAppointment, appointment_fingerprint
from scripts.devcontainer.worker_result_launch import (
    WorkerLaunchContract,
    WorkerMount,
    create_args,
    launch_contract,
    qualify_container,
)
from scripts.devcontainer.worker_result_network import (
    GateBinding,
    ResultNetworkGate,
    _docker,
    matches_gate_container,
    matches_readback,
)

SOURCE_MOUNT = '/run/kaori/remote-combined-technical-source'
AUTHORITY_MOUNT = '/run/kaori/worker-combined-technical-authority'
_OPERATION = 'automation_kubespray_combined_technical_preflight'


def _deny() -> ValueError:
    return ValueError('Combined technical native launch observation refused')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedWorkerLaunchContract(WorkerLaunchContract):
    binding_fingerprint: str
    source_review_fingerprint: str
    split_receipt: bool = False
    split_collect: bool = False

    @property
    def command(self) -> tuple[str, ...]:
        return (
            '-B',
            '-m',
            'scripts.devcontainer.worker_combined_technical_runtime',
            self.project,
            str(self.connection_id),
            self.task_id,
            self.launch_nonce,
            self.broker_pin,
            *(['split-collect-v1'] if self.split_collect else ['split-receipt-v1'] if self.split_receipt else []),
        )

    @property
    def labels(self) -> dict[str, str]:
        return {
            'kaori.result.launch-nonce': self.launch_nonce,
            'kaori.result.task-id': self.task_id,
            'kaori.result.project': self.project,
            'kaori.result.operation': _OPERATION,
            'kaori.result.binding': self.binding_fingerprint,
        }


def combined_launch_contract(
    binding: CombinedTechnicalResultBinding,
    *,
    project: str,
    checkout: str,
    reservation: CombinedLaunchReservation,
    broker_pin: str,
    namespace: str,
    image_id: str,
    image_env: tuple[str, ...],
    split_receipt: bool = False,
    split_collect: bool = False,
) -> CombinedWorkerLaunchContract:
    release = selected_ee_release()
    if (
        type(binding) is not CombinedTechnicalResultBinding
        or not valid_reservation(reservation)
        or binding.ee_digest != release.manifest_digest
        or type(split_receipt) is not bool
        or type(split_collect) is not bool
        or (split_collect and not split_receipt)
    ):
        raise _deny()
    base = launch_contract(
        project=project,
        connection_id=binding.connection_id,
        checkout=checkout,
        task_id=reservation.task_id,
        launch_nonce=reservation.nonce,
        broker_pin=broker_pin,
        namespace=namespace,
        image_id=image_id,
        image_env=image_env,
    )
    mounts = tuple(
        WorkerMount('volume', project + '-remote-combined-technical-source', SOURCE_MOUNT)
        if m.target == '/run/kaori/remote-preflight-source'
        else m
        for m in base.mounts
    ) + (
        WorkerMount(
            'volume',
            VOLUME,
            AUTHORITY_MOUNT,
            private_subpath(project, 'worker-combined-technical/attempts/' + reservation.nonce + '/authority'),
        ),
        WorkerMount(
            'volume',
            VOLUME,
            '/run/kaori/runtime-authority-input/intake.json',
            private_subpath(project, 'runtime-authority-provision/intake.json'),
        ),
        WorkerMount(
            'volume',
            VOLUME,
            '/run/kaori/runtime-authority-input/public-pins.json',
            private_subpath(project, 'runtime-authority-provision/output/public-pins.json'),
        ),
    )
    # The new mount is public attempt authority scoped to this operation, never
    # a signing key or application DB. It must be separately prepared/qualified.
    values = {field.name: getattr(base, field.name) for field in fields(WorkerLaunchContract)}
    return CombinedWorkerLaunchContract(
        **{**values, 'mounts': mounts},
        binding_fingerprint=binding.statement()['parameter_fingerprint'],
        source_review_fingerprint=binding.source_review_fingerprint,
        split_receipt=split_receipt,
        split_collect=split_collect,
    )


def qualify_combined_container(spec: CombinedWorkerLaunchContract, row: dict, identifier: str, *, phase: str) -> bool:
    if type(spec) is not CombinedWorkerLaunchContract:
        return False
    if phase == 'running_closed':
        try:
            state = row['State']
            return (
                state['Status'] == 'running'
                and state['Running'] is True
                and type(state['Pid']) is int
                and state['Pid'] > 0
                and state['ExitCode'] == 0
                and not state['OOMKilled']
                and qualify_container(spec, row, identifier, phase='retire')
            )
        except Exception:
            return False
    return qualify_container(spec, row, identifier, phase=phase)


def _exact_spec(binding: CombinedTechnicalResultBinding, spec: CombinedWorkerLaunchContract) -> bool:
    try:
        return type(spec) is CombinedWorkerLaunchContract and spec == combined_launch_contract(
            binding,
            project=spec.project,
            checkout=spec.checkout,
            reservation=CombinedLaunchReservation(spec.task_id, spec.launch_nonce),
            broker_pin=spec.broker_pin,
            namespace=spec.namespace,
            image_id=spec.image_id,
            image_env=spec.image_env,
            split_receipt=spec.split_receipt,
            split_collect=spec.split_collect,
        )
    except Exception:
        return False


def combined_create_args(binding: CombinedTechnicalResultBinding, spec: CombinedWorkerLaunchContract) -> list[str]:
    if not _exact_spec(binding, spec):
        raise _deny()
    return create_args(spec)


def observer_authority_ref(appointment: PrincipalAppointment) -> str:
    return sha256(
        canonical_statement(
            {
                'schema': 'kaori.automation.combined_observer_authority.v1',
                'appointment': appointment_fingerprint(appointment),
                'role': 'observer',
            }
        )
    ).hexdigest()


def _native_scope(binding, authority, attempt, targets, appointment, spec, reservation):
    if (
        not _exact_spec(binding, spec)
        or not valid_reservation(reservation)
        or (spec.project, spec.connection_id) != (appointment.project, appointment.connection_id)
        or spec.connection_id != binding.connection_id
        or spec.binding_fingerprint != binding.statement()['parameter_fingerprint']
        or spec.source_review_fingerprint != binding.source_review_fingerprint
        or (spec.task_id, spec.launch_nonce) != (reservation.task_id, reservation.nonce)
        or spec.image_id not in (selected_ee_release().manifest_digest, selected_ee_release().config_digest)
        or authority.evidence.observer_key != appointment.observer_key
        or authority.evidence.observer_authority_ref != observer_authority_ref(appointment)
    ):
        raise _deny()
    consumed = verify_combined_attempt_admission(
        binding=binding, targets=targets, evidence=authority.evidence, consumed_at=attempt.consumed.consumed_at
    )
    if (
        consumed != attempt.consumed
        or attempt.job_public_id != binding.job_public_id
        or attempt.consumption_fingerprint != payload_fingerprint(_record(binding, consumed, authority))
        or attempt.execution_authorized is not False
        or attempt.mutation_authorized is not False
    ):
        raise _deny()


def _capture_ref(capture: dict) -> str:
    wire = canonical_statement(capture)
    if not 0 < len(wire) <= 262144:
        raise _deny()
    return sha256(wire).hexdigest()


def _closed_stamp(
    spec: CombinedWorkerLaunchContract,
    gate: GateBinding,
    identifier: str,
    capture: dict,
    *,
    now: datetime,
    max_age: int = 30,
    phase: str = 'created',
) -> datetime:
    if (
        type(capture) is not dict
        or set(capture) != {'schema', 'observed_at', 'binding', 'gate', 'worker_row', 'gate_row', 'rules'}
        or phase not in ('created', 'running_closed')
        or capture['schema']
        != (
            'kaori.automation.combined_closed_launch_capture.v1'
            if phase == 'created'
            else 'kaori.automation.combined_running_closed_capture.v1'
        )
        or capture['binding'] != spec.binding_fingerprint
        or capture['gate'] != asdict(gate)
        or (gate.project, gate.launch_nonce) != (spec.project, spec.launch_nonce)
        or not matches_gate_container(gate, capture['gate_row'], spec.namespace.removeprefix('container:'))
        or not matches_readback(capture['rules'], ())
        or not qualify_combined_container(spec, capture['worker_row'], identifier, phase=phase)
    ):
        raise _deny()
    stamp = _timestamp(capture['observed_at'])
    if not now - timedelta(seconds=max_age) <= stamp <= now:
        raise _deny()
    return stamp


def capture_combined_created(spec: CombinedWorkerLaunchContract, gate: ResultNetworkGate, identifier: str) -> dict:
    """On the trusted Docker host, read exact closed state twice, never open it."""
    if type(spec) is not CombinedWorkerLaunchContract or (gate.binding.project, gate.binding.launch_nonce) != (
        spec.project,
        spec.launch_nonce,
    ):
        raise _deny()
    if spec.namespace != 'container:' + str(gate.identifier):
        raise _deny()
    first, second = gate.capture_closed_pair(identifier)
    gate_row, rules, worker_row = second
    if not all(qualify_combined_container(spec, row[2], identifier, phase='created') for row in (first, second)):
        raise _deny()
    now = datetime.now(UTC)
    capture = {
        'schema': 'kaori.automation.combined_closed_launch_capture.v1',
        'observed_at': now.isoformat(),
        'binding': spec.binding_fingerprint,
        'gate': asdict(gate.binding),
        'worker_row': worker_row,
        'gate_row': gate_row,
        'rules': rules,
    }
    _closed_stamp(spec, gate.binding, identifier, capture, now=now)
    return capture


def capture_combined_opened(
    spec: CombinedWorkerLaunchContract, gate: ResultNetworkGate, identifier: str, *, created: dict
) -> dict:
    """Observe worker-local offer process running while the same gate stays closed."""
    if spec.namespace != 'container:' + str(gate.identifier):
        raise _deny()
    first, second = gate.capture_closed_pair(identifier)
    gate_row, rules, worker_row = second
    if not all(qualify_combined_container(spec, row[2], identifier, phase='running_closed') for row in (first, second)):
        raise _deny()
    now = datetime.now(UTC)
    running = {
        'schema': 'kaori.automation.combined_running_closed_capture.v1',
        'observed_at': now.isoformat(),
        'binding': spec.binding_fingerprint,
        'gate': asdict(gate.binding),
        'worker_row': worker_row,
        'gate_row': gate_row,
        'rules': rules,
    }
    capture = {'schema': 'kaori.automation.combined_closed_offer_capture.v1', 'created': created, 'running': running}
    _opened_stamps(spec, gate.binding, identifier, capture, now=now)
    return capture


def _opened_stamps(spec, gate, identifier, capture, *, now):
    if (
        type(capture) is not dict
        or set(capture) != {'schema', 'created', 'running'}
        or capture['schema'] != 'kaori.automation.combined_closed_offer_capture.v1'
    ):
        raise _deny()
    created = _closed_stamp(spec, gate, identifier, capture['created'], now=now, max_age=90)
    running = _closed_stamp(spec, gate, identifier, capture['running'], now=now, phase='running_closed')
    if not created <= running:
        raise _deny()
    return created, running


def capture_combined_removed(spec: CombinedWorkerLaunchContract, identifier: str) -> dict:
    """Fresh exact local absence; native command failure is not absence."""
    gate_id = spec.namespace.removeprefix('container:')
    if type(spec) is not CombinedWorkerLaunchContract or not _digest(identifier) or not _digest(gate_id):
        raise _deny()
    for target in (identifier, gate_id):
        if _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + target):
            raise _deny()
    return {
        'schema': 'kaori.automation.combined_removed_capture.v1',
        'observed_at': datetime.now(UTC).isoformat(),
        'binding': spec.binding_fingerprint,
        'worker_id': identifier,
        'gate_id': gate_id,
        'worker_rows': [],
        'gate_rows': [],
        'remote_cessation_verified': False,
    }


def sign_combined_created(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    authority: CombinedControllerAuthority,
    attempt: CombinedStagedAttempt,
    appointment: PrincipalAppointment,
    observer: Ed25519PrivateKey,
    spec: CombinedWorkerLaunchContract,
    gate: GateBinding,
    identifier: str,
    reservation: CombinedLaunchReservation,
    offer: CombinedKeyOffer,
    started_at: datetime,
    capture: dict,
    now: datetime,
) -> CombinedLifecycleObservation | None:
    """Independent native observer signs only the exact validated local capture."""
    try:
        _native_scope(binding, authority, attempt, targets, appointment, spec, reservation)
        if observer.public_key().public_bytes_raw() != appointment.observer_key:
            return None
        before, stamp = _opened_stamps(spec, gate, identifier, capture, now=now)
        if not attempt.consumed.consumed_at <= before <= started_at <= stamp <= now < attempt.consumed.expires_at:
            return None
        Ed25519PublicKey.from_public_bytes(offer.public_key).verify(
            offer.signature,
            combined_key_offer_statement(
                binding, reservation.task_id, offer.public_key, started_at, attempt.consumed.expires_at
            ),
        )
        observation = CombinedLifecycleObservation(
            'created',
            reservation,
            identifier,
            spec.image_id,
            _capture_ref(capture),
            offer.public_key,
            stamp,
            min(stamp + timedelta(seconds=60), attempt.consumed.expires_at),
            b'',
        )
        proof = replace(
            observation,
            signature=observer.sign(
                lifecycle_statement(
                    binding, attempt, observation, observer_ref=authority.evidence.observer_authority_ref
                )
            ),
        )
        return (
            proof
            if verify_lifecycle_observation(binding, attempt, proof, reservation, authority, phase='created', now=now)
            else None
        )
    except Exception:
        return None


def sign_combined_removed(
    *,
    binding: CombinedTechnicalResultBinding,
    targets: tuple[RemoteFactsTarget, ...],
    authority: CombinedControllerAuthority,
    attempt: CombinedStagedAttempt,
    appointment: PrincipalAppointment,
    observer: Ed25519PrivateKey,
    spec: CombinedWorkerLaunchContract,
    gate: GateBinding,
    created: CombinedLifecycleObservation,
    created_capture: dict,
    removed: dict,
    now: datetime,
) -> CombinedLifecycleObservation | None:
    """Sign a separately observed exact absence; may clean up after attempt expiry."""
    try:
        _native_scope(binding, authority, attempt, targets, appointment, spec, created.reservation)
        if observer.public_key().public_bytes_raw() != appointment.observer_key:
            return None
        before, stamp = _opened_stamps(spec, gate, created.container_id, created_capture, now=created.observed_at)
        observed = _timestamp(removed['observed_at'])
        if (
            stamp != created.observed_at
            or before < attempt.consumed.consumed_at
            or created.native_capture_ref != _capture_ref(created_capture)
            or not verify_lifecycle_observation(
                binding, attempt, created, created.reservation, authority, phase='created', now=created.observed_at
            )
            or not max(stamp, now - timedelta(seconds=30)) <= observed <= now
            or removed
            != {
                'schema': 'kaori.automation.combined_removed_capture.v1',
                'observed_at': observed.isoformat(),
                'binding': spec.binding_fingerprint,
                'worker_id': created.container_id,
                'gate_id': spec.namespace.removeprefix('container:'),
                'worker_rows': [],
                'gate_rows': [],
                'remote_cessation_verified': False,
            }
        ):
            return None
        observation = CombinedLifecycleObservation(
            'removed',
            created.reservation,
            created.container_id,
            spec.image_id,
            _capture_ref(removed),
            created.offer_key,
            observed,
            observed + timedelta(seconds=60),
            b'',
        )
        proof = replace(
            observation,
            signature=observer.sign(
                lifecycle_statement(
                    binding, attempt, observation, observer_ref=authority.evidence.observer_authority_ref
                )
            ),
        )
        return (
            proof
            if verify_lifecycle_observation(
                binding, attempt, proof, created.reservation, authority, phase='removed', now=now, original=created
            )
            else None
        )
    except Exception:
        return None
