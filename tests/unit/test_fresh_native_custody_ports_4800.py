from dataclasses import asdict, replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from app.common.credential_version_proof import canonical_statement
from scripts.devcontainer import fresh_native_custody_bootstrap as cohort
from scripts.devcontainer import fresh_native_custody_ports as native_ports


def test_exact_worker_runtime_and_technical_intake_mounts(setup):
    binding = setup[0]
    mounts = native_ports.fresh_intake_mounts(binding)
    assert len(mounts) == 3
    assert all('readonly' in item and 'identities' not in item and '.pem' not in item for item in mounts)
    assert all(binding.project in item for item in mounts)
    assert len(set(mounts)) == 3


@pytest.fixture
def approved(setup, tmp_path, monkeypatch):
    binding, raws, state, ports, transport, calls, _ = setup
    prepared = cohort.prepare_fresh_custody_cohort(binding=binding, ports=ports)
    key = Ed25519PrivateKey.generate()
    read_key = {'key': key.public_key().public_bytes_raw()}
    data = {'wire': None}
    payload = {
        'schema': native_ports.SCHEMA,
        'binding': asdict(binding),
        'cohort_fingerprint': prepared.fingerprint,
        'decision': 'approve',
        'operation': 'prepare_fresh_custody_cohort',
        'issued_at': prepared.preparation_time.isoformat(),
        'expires_at': min(row.expires_at for row in prepared.intakes).isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
        'provider_registration_authorized': False,
    }

    def write(body, signer=key):
        data['wire'] = canonical_statement({'payload': body, 'signature': signer.sign(canonical_statement(body)).hex()})

    write(payload)

    def read_intake(current, index):
        if current != binding:
            raise ValueError()
        return state['raws'][index]

    monkeypatch.setattr(native_ports, '_read_protected_intake', read_intake)
    from scripts.devcontainer import fresh_native_custody_records as records

    monkeypatch.setattr(
        native_ports,
        '_read_provision_claim',
        lambda value: records.provision_claim(asdict(value.binding), value.fingerprint),
        raising=False,
    )
    monkeypatch.setattr(native_ports, '_require_approval_mount', lambda value: tmp_path)
    monkeypatch.setattr(native_ports, 'read_authority_file', lambda *args, **kw: data['wire'])
    (tmp_path / native_ports.APPROVAL_FILE).write_text('fixture')
    args = dict(
        binding=binding,
        transport=transport,
        root='synthetic-root',
        read_binding=ports.read_binding,
        read_owner_key=lambda: read_key['key'],
        clock=ports.clock,
    )
    return prepared, key, payload, write, args, calls, state, read_key


@pytest.mark.parametrize(
    'fault',
    [
        None,
        'wrong-key',
        'foreign-source',
        'missing-intake',
        'wrong-cohort',
        'expired',
        'provider-flag',
        'key-drift',
        'missing-claim',
        'changed-claim',
    ],
)
def test_protected_cohort_ports_feed_actual_canonical_provisioner_only_on_pinned_approval(approved, fault, monkeypatch):
    prepared, key, payload, write, args, calls, state, read_key = approved
    if fault == 'wrong-key':
        read_key['key'] = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    elif fault == 'foreign-source':
        state['binding'] = replace(prepared.binding, source='f' * 40)
    elif fault == 'missing-intake':
        state['raws'] = state['raws'][:2]
    elif fault == 'wrong-cohort':
        write(dict(payload, cohort_fingerprint='f' * 64))
    elif fault == 'expired':
        state['now'] = min(row.expires_at for row in prepared.intakes)
    elif fault == 'provider-flag':
        write(dict(payload, provider_registration_authorized=True))
    elif fault == 'missing-claim':
        monkeypatch.setattr(native_ports, '_read_provision_claim', lambda value: None)
    elif fault == 'changed-claim':
        monkeypatch.setattr(native_ports, '_read_provision_claim', lambda value: b'foreign')
    elif fault == 'key-drift':
        keys = iter([read_key['key'], Ed25519PrivateKey.generate().public_key().public_bytes_raw()])
        args['read_owner_key'] = lambda: next(keys)
    if fault is None:
        pending = native_ports.provision_fresh_managed_custody_from_owner(**args)
        assert pending.cohort_fingerprint == prepared.fingerprint and len(calls) == 3
    else:
        with pytest.raises(ValueError):
            native_ports.provision_fresh_managed_custody_from_owner(**args)
        assert not calls
