"""Purpose-bound native custody port with synthetic transport; no real credentials."""

import base64
import json
from datetime import timedelta

import pytest
from test_combined_native_witness_producer_4800 import appointment
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    worker_custody_contract,
)
from scripts.devcontainer import combined_native_witness_custody as custody


@pytest.mark.parametrize(
    'case', ['good', 'wrong-statement', 'wrong-role', 'pin-drift', 'wrong-signature', 'approval-withdrawn']
)
def test_native_appointment_custodian_uses_exact_fixed_role_and_statement(prepared, monkeypatch, case):
    f = prepared
    role = 'appointment' if case != 'wrong-role' else 'witness:dns_resolution'
    pin = f['pins'][role].public_key
    purpose = 'technical-appointment' if role == 'appointment' else 'technical-dns'
    _, _, mount, key = worker_custody_contract(f['scope'].project, purpose)
    statement = canonical_statement(json.loads(appointment(f).wire)['payload'])
    approved = [statement]
    calls = []

    class Transport:
        def _request(self, path, **kw):
            calls.append(path)
            if path.endswith('/keys/' + key):
                raw = b'x' * 32 if case == 'pin-drift' else pin
                return 200, {
                    'data': {
                        'name': key,
                        'type': 'ed25519',
                        'supports_signing': True,
                        'derived': False,
                        'exportable': False,
                        'allow_plaintext_backup': False,
                        'deletion_allowed': False,
                        'auto_rotate_period': 0,
                        'latest_version': 1,
                        'min_decryption_version': 1,
                        'min_encryption_version': 0,
                        'keys': {'1': {'public_key': base64.b64encode(raw).decode()}},
                    }
                }
            assert path.endswith('/sign/' + key) and kw['payload']['key_version'] == 1
            assert base64.b64decode(kw['payload']['input']) == statement
            if case == 'approval-withdrawn':
                approved[0] = None
            sig = f['keys'][role].sign(statement) if case != 'wrong-signature' else b'x' * 64
            return 200, {'data': {'signature': 'vault:v1:' + base64.b64encode(sig).decode()}}

    def acquire(**kw):
        assert (
            kw['purpose'] == purpose
            and kw['project'] == f['scope'].project
            and kw['expected_public_sha256'] == '9' * 64
        )
        calls.append('login')
        return Transport(), 'synthetic-token'

    monkeypatch.setattr(custody, 'acquire_worker_custody_token', acquire)
    monkeypatch.setattr(custody, '_require_current_cluster', lambda *a, **kw: None)
    port = custody.NativeTechnicalCustodyPort(
        installation=f['installation'],
        role=role,
        workload_public_sha256='9' * 64,
        binding=f['binding'],
        not_before=_NOW,
        not_after=_END,
        read_current=lambda: f['installation'],
        read_authorized_statement=lambda: approved[0],
        clock=lambda: _NOW + timedelta(seconds=1),
    )
    if case == 'good':
        result = port.sign(statement)
        assert result == f['keys'][role].sign(statement)
        assert calls == ['login', f'/v1/{mount}/keys/{key}', f'/v1/{mount}/sign/{key}', f'/v1/{mount}/keys/{key}']
    else:
        with pytest.raises(AutomationPilotDenied):
            port.sign(statement + b' ' if case == 'wrong-statement' else statement)
        if case in ('wrong-statement', 'wrong-role'):
            assert not calls
        elif case == 'pin-drift':
            assert not any('/sign/' in path for path in calls)
