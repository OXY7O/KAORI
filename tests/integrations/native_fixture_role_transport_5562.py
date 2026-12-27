"""Test-only separated owner/reviewer transport and genuine result-key pair.

The actual production reviewer container and both prewarmed result-key
containers use their unchanged fixed commands/mount qualifiers. The owner
container uses the same fixed private RoleSession/RoleClient transport with
a dedicated loopback PostgreSQL fixture and explicitly public fixture witness
adapters. The production owner startup credential/DB TLS path is not claimed.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta

from app.bootstrap.result_key_operator import decode_result_context
from app.bootstrap.result_transaction_operator import decode_request
from scripts.devcontainer.worker_authority_principals import RoleProof
from scripts.devcontainer.worker_result_connected import read_current_result
from scripts.devcontainer.worker_result_key_client import PrewarmedResultKeys
from scripts.devcontainer.worker_result_key_delivery import ResultKeyOffer
from scripts.devcontainer.worker_result_key_transport import deliver_result_key
from scripts.devcontainer.worker_result_role_client import (
    PrewarmedLedger,
    RoleClient,
    _docker,
    _qualified,
    qualify_role_row,
    role_job,
)
from scripts.devcontainer.worker_result_transaction_transport import call_owner_transport, outcome_wire


def require(ok):
    if not ok:
        raise ValueError('Fixture actual role transport refused')


class SeparateFixtureRoles:
    def __init__(self, controller, launch, workspace, public_volume):
        self.controller, self.launch, self.workspace, self.public_volume = controller, launch, workspace, public_volume
        self.tests_volume = controller.transport.project + '-fixture-owner-tests'
        for volume in (self.public_volume, self.tests_volume):
            row = json.loads(_docker('volume', 'inspect', volume))
            require(
                len(row) == 1
                and row[0]['Name'] == volume
                and row[0]['Labels']['org.kaori.qa.temporary'] == controller.transport.project
            )
        self.ledger = PrewarmedLedger(controller.transport, launch, current=controller.current)
        self.keys = PrewarmedResultKeys(controller.transport, launch, current=controller.current)
        self.owner_profile = tempfile.TemporaryFile()
        self.closed = False
        self.initial_bound = False
        self.activation_bound = False
        self.projections = 0

    def prepare(self):
        b = self.controller.transport
        print('FIXTURE_ROLE_PREWARM_STAGE=controller-current', flush=True)
        require(self.controller.current())
        # Only the test owner differs: dedicated synthetic PG loopback network,
        # test-public witness volume and fixed test module. The actual
        # reviewer keeps its exact production command/mounts and no database.
        for role in ('reviewer', 'owner'):
            print('FIXTURE_ROLE_PREWARM_STAGE=build-' + role, flush=True)
            args = role_job(b, self.launch, role)
            if role == 'owner':
                args[args.index('--network') + 1] = 'container:' + self.workspace
                i = args.index(b.image)
                args[i:i] = [
                    '--mount',
                    f'type=volume,source={self.tests_volume},target=/workspace/kaori/tests,volume-nocopy,readonly',
                    '--mount',
                    f'type=volume,source={self.public_volume},target=/fixture-owner-public,volume-nocopy,readonly',
                    '-e',
                    'KAORI_QA_FIXTURE_OWNER_ROLE=1',
                ]
                i = args.index('scripts.devcontainer.worker_result_ledger_session')
                args[i] = 'tests.integrations.native_fixture_owner_role_5562'
            args[1:1] = ['--label', 'org.kaori.qa.temporary=' + b.project]
            print('FIXTURE_ROLE_PREWARM_STAGE=create-' + role, flush=True)
            cid = _docker(*args)
            require(re.fullmatch(r'[a-f0-9]{64}', cid) is not None)
            self.ledger.ids[role] = cid
            print('FIXTURE_ROLE_PREWARM_STAGE=qualify-' + role, flush=True)
            if not _qualified(cid, args, self.launch, role, b.image):
                # Diagnostic only: line numbers in unchanged fixed qualifier,
                # never disclose container config, env, authority or mount data.
                rows = json.loads(_docker('inspect', '--type', 'container', cid))
                lines = []

                def trace(frame, event, arg):
                    if frame.f_code is qualify_role_row.__code__ and event == 'line':
                        lines.append(frame.f_lineno)
                    return trace

                old_trace = sys.gettrace()
                try:
                    sys.settrace(trace)
                    require(len(rows) == 1)
                    qualify_role_row(cid, args, self.launch, role, b.image, rows[0])
                finally:
                    sys.settrace(old_trace)
                    print(
                        'FIXTURE_ROLE_PREWARM_STAGE=qualifier-lines-' + role + ':' + ','.join(map(str, lines[-16:])),
                        flush=True,
                    )
                require(False)
        deadline = datetime.now(UTC) + timedelta(seconds=45)
        for role, cid in self.ledger.ids.items():
            process = subprocess.Popen(
                ['docker', 'start', '-ai', cid],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.owner_profile if role == 'owner' else subprocess.DEVNULL,
                bufsize=0,
            )
            self.ledger.processes[role] = process
            self.ledger.clients[role] = RoleClient(process, self.launch, role)
        for role, client in self.ledger.clients.items():
            print('FIXTURE_ROLE_PREWARM_STAGE=ready-' + role, flush=True)
            client.ready(deadline)
        print('FIXTURE_ROLE_PREWARM_STAGE=key-prepare', flush=True)
        self.keys.prepare()
        require(self.controller.current())
        print('ACTUAL_FIXTURE_SEPARATE_ROLE_PAIR_AND_NATIVE_RESULT_KEYS_PREWARM=PASS', flush=True)

    def bind_initial(self, raw, nonce):
        require(not self.initial_bound)
        self.ledger.bind_predecessor(self.controller.appointment, bytes.fromhex(raw), nonce)
        self.initial_bound = True

    def collect(self, deadline, decision=None):
        require(self.initial_bound and not self.activation_bound)
        value = self.ledger.collect_predecessor(deadline=deadline, decision=decision)
        if decision is not None:
            self.projections += 1
        return value

    def bind_activation(self, request):
        require(not self.activation_bound and self.initial_bound)
        raw = bytes.fromhex(request['wire'])
        decoded = decode_request(raw, self.controller.appointment, now=datetime.now(UTC))
        require(decoded is not None and decoded.launch == self.launch and decoded.operation == 'activate')
        from app.bootstrap.result_transaction_operator import _evidence

        projection = _evidence(decoded, self.controller.appointment, datetime.now(UTC))
        require(projection is not None)
        self.ledger.bind(raw, projection.expires_at)
        self.activation_bound = True
        return {'bound': True}

    def call_owner(self, request):
        require(self.activation_bound)
        p = self.controller.appointment
        raw = bytes.fromhex(request['wire'])
        decoded = decode_request(raw, p, now=datetime.now(UTC))
        require(decoded is not None and decoded.launch == self.launch)
        witness = request.get('observer')
        observer = None
        if witness is not None:
            require(set(witness) == {'statement', 'signature', 'nonce'})
            observer = RoleProof(
                bytes.fromhex(witness['statement']), bytes.fromhex(witness['signature']), witness['nonce']
            )
        out = call_owner_transport(
            p,
            self.controller.transport,
            decoded,
            current=self.controller.current,
            observer=observer,
            exchange=self.ledger.call,
        )
        return {'wire': outcome_wire(out, request['nonce']).hex()}

    def context(self, request):
        require(self.activation_bound)
        p = self.controller.appointment
        value = decode_result_context(bytes.fromhex(request['wire']), p, request['scope'], now=datetime.now(UTC))
        require(value is not None)
        actual = read_current_result(
            p, self.controller.transport, value, current=self.controller.current, exchange=self.ledger.call
        )
        require(actual == value)
        return {'current': True}

    def reviewer(self, request):
        require(self.activation_bound and request['operation'] in ('reviewer-start', 'reviewer-material'))
        deadline = datetime.fromisoformat(request['deadline'])
        require(datetime.now(UTC) < deadline)
        wire = self.ledger.call(request['operation'], request['nonce'], bytes.fromhex(request['wire']), deadline)
        return {'wire': wire.hex()}

    def deliver_key(self, request):
        require(self.activation_bound)
        p = self.controller.appointment
        context = decode_result_context(bytes.fromhex(request['wire']), p, request['scope'], now=datetime.now(UTC))
        require(context is not None and context.started_at is None)
        offer = ResultKeyOffer(bytes.fromhex(request['public_key']), bytes.fromhex(request['proof']))
        b = self.controller.transport
        delivered = deliver_result_key(
            p,
            context,
            offer,
            source=b.source,
            image=b.image,
            checkout=b.checkout,
            current_context=lambda: read_current_result(
                p, b, context, current=self.controller.current, exchange=self.ledger.call
            ),
            reviewer_exchange=self.ledger.call,
            guarded_exchange=self.keys.call,
        )
        require(delivered)
        print('ACTUAL_FIXTURE_NATIVE_RESULT_KEY_TRANSPORT=PASS', flush=True)
        return {'delivered': True}

    def close(self):
        if self.closed:
            return False
        self.closed = True
        clean = True
        try:
            # Exact EOF first, then actual labelled identity removal. No
            # authority retry or writer manipulation.
            for client in self.ledger.clients.values():
                try:
                    if not client.finish(datetime.now(UTC) + timedelta(seconds=5)):
                        clean = False
                except Exception:
                    clean = False
        finally:
            try:
                clean = self.ledger.close() and clean
            finally:
                clean = self.keys.close() and clean
        self.owner_profile.seek(0)
        for raw in self.owner_profile.read(65536).splitlines():
            if raw.startswith((b'FIXTURE_OWNER_PIPE_PROFILE=', b'FIXTURE_OWNER_PIPE_EXCEPTION=')):
                print(raw.decode('ascii', errors='replace')[:240], flush=True)
        self.owner_profile.close()
        return clean
