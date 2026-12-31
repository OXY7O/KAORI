"""Exact source-only host worker lifecycle for combined technical preflight.

The deployment owner must supply a separately qualified closed gate, lock,
immutable source and installed public broker pin. No entrypoint registers
live dispatch. Every worker is one-use, exact-label and selected-EE bound.
Only a committed read-back material marker opens the fixed four endpoints.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.infrastructure_automation.remote_combined_technical_lifecycle import valid_reservation
from app.infrastructure_automation.remote_combined_technical_source import TECHNICAL_CANDIDATE_SHA
from app.infrastructure_automation.remote_combined_technical_transport import MAX_COMBINED_FRAME
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.portable_docker import VOLUME
from scripts.devcontainer.worker_authority_observation import _inspect_selected_ee, selected_ee_release
from scripts.devcontainer.worker_authority_principals import parse_appointment
from scripts.devcontainer.worker_combined_technical_authority import MountedCombinedAuthority
from scripts.devcontainer.worker_combined_technical_launch import (
    capture_combined_created,
    capture_combined_opened,
    capture_combined_removed,
    combined_create_args,
    combined_launch_contract,
    qualify_combined_container,
)
from scripts.devcontainer.worker_combined_technical_worker_client import CombinedWorkerClient
from scripts.devcontainer.worker_result_identity import (
    identity_volume_name,
    prepare_identity_volume,
    read_identity_volume,
    remove_identity_volume,
)
from scripts.devcontainer.worker_result_network import ResultNetworkGate, _docker, _inspect
from scripts.devcontainer.worker_result_process import ResultPipe


def _deny():
    return ValueError('Protected combined native worker refused; preserve namespace')


def qualify_public_volumes(project, *, docker=_docker):
    """Check exact independently deployed local volumes; never implicit creation."""
    expected = {
        project + '-remote-combined-technical-source': {
            'org.kaori.remote-combined-technical-source.project': project,
            'org.kaori.remote-combined-technical-source.revision': TECHNICAL_CANDIDATE_SHA,
        },
        project + '-issuer-authority': {'org.kaori.issuer-authority.project': project},
        project + '-automation-worker-authority': {
            'org.kaori.automation-worker-authority.project': project,
            'org.kaori.automation-worker-authority.purpose': 'independent-review',
        },
        VOLUME: {},
    }
    try:
        rows = json.loads(docker('volume', 'inspect', *expected))
        if type(rows) is not list or len(rows) != len(expected):
            return False
        indexed = {row['Name']: row for row in rows}
        if set(indexed) != set(expected):
            return False
        for name, labels in expected.items():
            row = indexed[name]
            if (
                row['Name'] != name
                or row['Driver'] != 'local'
                or row['Scope'] != 'local'
                or row['Options'] not in (None, {})
                or any((row.get('Labels') or {}).get(k) != v for k, v in labels.items())
            ):
                return False
        return True
    except Exception:
        return False


class CombinedNativeWorker:
    def __init__(
        self,
        bound,
        gate,
        reservation,
        *,
        broker_pin,
        read_broker_pin,
        current,
        clock=lambda: datetime.now(UTC),
        split_receipt=False,
        split_collect=False,
    ):
        if (
            type(split_receipt) is not bool
            or type(split_collect) is not bool
            or (split_collect and not split_receipt)
            or type(gate) is not ResultNetworkGate
            or not valid_reservation(reservation)
            or not _digest(broker_pin)
            or gate.binding.project != bound.project
            or gate.binding.launch_nonce != reservation.nonce
        ):
            raise _deny()
        self.split_receipt = split_receipt
        self.split_collect = split_collect
        self.bound, self.gate, self.reservation = bound, gate, reservation
        self.p = parse_appointment(bound.appointment)
        if (self.p.project, self.p.connection_id, self.p.cluster) != (
            bound.project,
            bound.connection_id,
            bound.cluster,
        ):
            raise _deny()
        self.broker_pin, self.read_broker_pin, self.binding_current, self.clock = (
            broker_pin,
            read_broker_pin,
            current,
            clock,
        )
        self.spec = self.identifier = self.process = self.client = None
        self.image_id = self.image_env = None
        self.identity_ready = False
        self.create_attempted = False
        self.removal_attempted = False
        self.removed_proof = None
        self.material_opened = False
        self.prepared = False
        self.preparation_attempted = False

    def current(self):
        try:
            self.bound.require_current()
            return self.binding_current() and self.read_broker_pin() == self.broker_pin
        except Exception:
            return False

    def prepare(self):
        """Before fresh measurement, qualify fixed image, closed gate and public identity volume."""
        if self.preparation_attempted:
            raise _deny()
        self.preparation_attempted = True
        if not self.current() or not qualify_public_volumes(self.bound.project):
            raise _deny()
        release = selected_ee_release()
        image = _inspect_selected_ee(release)
        rows = json.loads(_docker('image', 'inspect', release.reference))
        if len(rows) != 1 or rows[0]['Id'] != image['Id']:
            raise _deny()
        self.image_id, self.image_env = image['Id'], tuple(rows[0]['Config']['Env'])
        namespace = self.gate.closed_namespace()
        if not namespace or _docker(
            'ps', '-aq', '--no-trunc', '--filter', 'label=kaori.result.launch-nonce=' + self.reservation.nonce
        ):
            raise _deny()
        prepare_identity_volume(self.bound.project, self.reservation.nonce, self.image_id, Path('/workspace/kaori'))
        self.identity_ready = True
        read_identity_volume(self.bound.project, self.reservation.nonce)
        if not self.current() or self.gate.closed_namespace() != namespace:
            raise _deny()
        self.prepared = True

    def open(self, value, observer):
        if (
            not self.prepared
            or self.create_attempted
            or not self.current()
            or type(value) is not MountedCombinedAuthority
            or value.reservation != self.reservation
        ):
            raise _deny()
        if self.clock() >= value.attempt.consumed.expires_at or not qualify_public_volumes(self.bound.project):
            raise _deny()
        self.spec = combined_launch_contract(
            value.binding,
            project=self.bound.project,
            checkout=self.bound.checkout,
            reservation=self.reservation,
            broker_pin=self.broker_pin,
            namespace=self.gate.closed_namespace(),
            image_id=self.image_id,
            image_env=self.image_env,
            split_receipt=self.split_receipt,
            split_collect=self.split_collect,
        )
        read_identity_volume(self.bound.project, self.reservation.nonce)
        if _docker('ps', '-aq', '--no-trunc', '--filter', 'label=kaori.result.launch-nonce=' + self.reservation.nonce):
            raise _deny()
        self.create_attempted = True
        ident = _docker(*combined_create_args(value.binding, self.spec))
        if not _digest(ident):
            raise _deny()
        self.identifier = ident
        created = capture_combined_created(self.spec, self.gate, ident)
        if not self.current():
            raise _deny()
        self.process = subprocess.Popen(
            ['docker', 'start', '-ai', ident],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        pipe = ResultPipe(self.process, frame_max=MAX_COMBINED_FRAME)
        self.client = CombinedWorkerClient(
            value,
            pipe,
            project=self.bound.project,
            broker_pin=self.broker_pin,
            binding_current=self.current,
            clock=self.clock,
            split_receipt=self.split_receipt,
            split_collect=self.split_collect,
        )
        self.client.ready()
        if self.gate.closed_namespace() != self.spec.namespace:
            raise _deny()
        started_at, offer = self.client.offer()
        captured = capture_combined_opened(self.spec, self.gate, ident, created=created)
        proof = observer.observe_created(value, self.spec, self.gate.binding, ident, offer, started_at, captured)
        if (
            proof is None
            or not self.current()
            or self.clock() >= min(value.attempt.consumed.expires_at, started_at + timedelta(seconds=5))
        ):
            raise _deny()
        return started_at, offer, proof

    def confirm_start(self, start, started):
        return self.client is not None and self.current() and self.client.confirm_start(start, started)

    def fresh_challenge(self, context, reservation, challenge):
        if (
            not self.split_receipt
            or self.client is None
            or not self.current()
            or self.gate.closed_namespace() != self.spec.namespace
        ):
            return None
        value = self.client.fresh_challenge(context, reservation, challenge)
        return value if self.current() and self.gate.closed_namespace() == self.spec.namespace else None

    def confirm_fresh_start(self, start, reservation, confirmation):
        return (
            self.split_receipt
            and self.client is not None
            and self.current()
            and self.gate.closed_namespace() == self.spec.namespace
            and self.client.confirm_fresh_start(start, reservation, confirmation)
            and self.current()
            and self.gate.closed_namespace() == self.spec.namespace
        )

    def _read_active_proof(self, hosts, nonce, read_proof):
        # Gate kernel/identity and deployment binding checks are independent
        # read-only observations. Complete both fresh checks on each side
        # of the signed owner roundtrip; no proof/approval is cached.
        from concurrent.futures import ThreadPoolExecutor

        def active_current():
            with ThreadPoolExecutor(max_workers=2) as pool:
                binding = pool.submit(self.current)
                gate = pool.submit(self.gate.verify_active, hosts)
                return binding.result() is True and gate.result() is True

        try:
            if not active_current():
                return None
            proof = read_proof(nonce)
            return proof if active_current() else None
        except Exception:
            return None

    def collect(self, plan, receipt, replacement, *, read_proof, clock_boundary=None):
        if self.material_opened or self.client is None or not self.current() or self.client.phase != 'started':
            return None
        self.material_opened = True
        try:
            if self.bound.full_native_preparation is not None:
                if not callable(clock_boundary):
                    raise _deny()
            elif clock_boundary is not None:
                raise _deny()
            self.gate.activate(plan.hosts, deadline=min(plan.expires_at, self.client.deadline))

            def current_proof(nonce):
                return self._read_active_proof(plan.hosts, nonce, read_proof)

            wire = self.client.collect(
                plan,
                receipt,
                replacement,
                read_proof=current_proof,
                **({'clock_boundary': clock_boundary} if clock_boundary is not None else {}),
            )
            if (
                wire is None
                or not self.client.finish()
                or not qualify_combined_container(self.spec, _inspect(self.identifier), self.identifier, phase='exited')
            ):
                return None
            return wire
        except Exception:
            return None

    def abandon_prepared(self):
        # A never-created worker has no lifecycle proof. The caller may only
        # claim exact local resource retirement after checking the exact IDs.
        if self.create_attempted or self.removal_attempted:
            return False
        self.removal_attempted = True
        try:
            if self.identity_ready:
                remove_identity_volume(self.bound.project, self.reservation.nonce)
                self.identity_ready = False
            if (
                identity_volume_name(self.bound.project, self.reservation.nonce)
                in _docker('volume', 'ls', '--format', '{{.Name}}').splitlines()
            ):
                return False
            gate_id = self.gate.identifier
            if gate_id is not None:
                self.gate.close()
                if _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + gate_id):
                    return False
            return not _docker(
                'ps', '-aq', '--no-trunc', '--filter', 'label=kaori.result.launch-nonce=' + self.reservation.nonce
            )
        except Exception:
            return False

    def remove(self, observer):
        """Remove only the exact independently qualified local namespace; no retry."""
        if self.removal_attempted:
            return None
        self.removal_attempted = True
        try:
            if self.create_attempted and self.identifier is None:
                # A lost Docker create response may have left an unknown
                # consumer; preserve the reservation and gate for reconciliation.
                return None
            if self.identifier is not None:
                row = _inspect(self.identifier)
                if not qualify_combined_container(self.spec, row, self.identifier, phase='retire'):
                    return None
                if _docker('rm', '-f', self.identifier) != self.identifier or _docker(
                    'ps', '-aq', '--no-trunc', '--filter', 'id=' + self.identifier
                ):
                    return None
            if self.identity_ready:
                remove_identity_volume(self.bound.project, self.reservation.nonce)
                self.identity_ready = False
            gate_id = self.gate.identifier
            if gate_id is not None:
                self.gate.close()
                if _docker('ps', '-aq', '--no-trunc', '--filter', 'id=' + gate_id):
                    return None
            if self.identifier is None or observer.created_proof is None:
                return None
            capture = capture_combined_removed(self.spec, self.identifier)
            self.removed_proof = observer.observe_removed(capture, self.clock() + timedelta(seconds=30))
            return self.removed_proof
        except Exception:
            return None
        finally:
            if self.process is not None:
                try:
                    # Kill only the exact private attach client; never infer
                    # worker absence from client termination.
                    if self.process.poll() is None:
                        self.process.kill()
                    self.process.wait(timeout=5)
                except Exception:
                    pass
