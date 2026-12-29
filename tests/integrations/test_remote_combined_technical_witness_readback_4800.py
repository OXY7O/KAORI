"""Protected, bounded public witness readback; synthetic input only."""

from hashlib import sha256

import pytest
from test_remote_combined_technical_result_4800 import _binding

from app.bootstrap import combined_technical_witness_readback as service
from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied


def fixture_mount(monkeypatch, binding, appointment, bundle, result):
    prefix = 'attempt-' + binding.attempt_nonce
    base = service._AUTHORITY
    source = service._EVIDENCE
    data = {
        (base, 'root.pub'): appointment.root_public_key,
        (base, prefix + '.appointment'): appointment.wire,
        (base, prefix + '.json'): canonical_statement(
            {
                'schema': service._SCHEMA,
                'binding': binding.statement(),
                'result_fingerprint': result,
                'appointment_fingerprint': appointment.expected_fingerprint,
                'bundle_fingerprint': sha256(bundle).hexdigest(),
                'bundle_bytes': len(bundle),
                'execution_authorized': False,
                'mutation_authorized': False,
            }
        ),
        **{
            (source, f'{prefix}-part-{index:02d}.bin'): bundle[offset : offset + service._PART_BYTES]
            for index, offset in enumerate(range(0, len(bundle), service._PART_BYTES))
        },
    }
    present = {base, source}
    monkeypatch.setattr(service, '_mount_present', lambda path: path in present)
    monkeypatch.setattr(
        service,
        'list_authority_files',
        lambda path, name, max_matches: tuple(sorted(n for d, n in data if d == path and n.startswith(name))),
    )
    monkeypatch.setattr(
        service,
        'read_authority_file',
        lambda path, name, max_bytes=16384: (
            data.get((path, name)) if len(data.get((path, name), b'')) <= max_bytes else None
        ),
    )
    return data, present


@pytest.fixture
def mounted(monkeypatch):
    from test_remote_combined_technical_witness_4800 import make_appointment

    binding = _binding()
    appointment = make_appointment(binding, {}, {})
    bundle = b'x' * (service._PART_BYTES + 131)
    result = 'a' * 64
    data, present = fixture_mount(monkeypatch, binding, appointment, bundle, result)
    return binding, appointment, bundle, result, data, present


def test_exact_protected_bundle_is_reassembled_from_bounded_parts(mounted):
    binding, appointment, bundle, result, _data, _present = mounted
    value = service.read_protected_combined_witnesses(binding=binding, result_fingerprint=result)
    assert value.appointment == appointment and value.bundle_wire == bundle


@pytest.mark.parametrize('case', ['uninstalled', 'no_attempt'])
def test_only_complete_absence_is_optional(mounted, case):
    binding, _appointment, _bundle, result, data, present = mounted
    if case == 'uninstalled':
        present.clear()
    else:
        data.clear()
    assert service.read_protected_combined_witnesses(binding=binding, result_fingerprint=result) is None


@pytest.mark.parametrize(
    'case',
    [
        'one_mount',
        'orphan',
        'missing_part',
        'extra_part',
        'wrong_digest',
        'wrong_result',
        'foreign_binding',
        'extra_key',
        'oversized',
        'bad_appointment',
        'wrong_length',
        'root_missing',
        'wrong_flags',
        'pin_changes',
    ],
)
def test_incomplete_malformed_foreign_or_torn_readback_is_never_absence(mounted, monkeypatch, case):
    import json

    binding, _appointment, _bundle, result, data, present = mounted
    prefix = 'attempt-' + binding.attempt_nonce
    pin_name = (service._AUTHORITY, prefix + '.json')
    pin = json.loads(data[pin_name])
    first = (service._EVIDENCE, prefix + '-part-00.bin')
    second = (service._EVIDENCE, prefix + '-part-01.bin')
    if case == 'one_mount':
        present.remove(service._EVIDENCE)
    elif case == 'orphan':
        data.pop(pin_name)
    elif case == 'missing_part':
        data.pop(second)
    elif case == 'extra_part':
        data[service._EVIDENCE, prefix + '-part-02.bin'] = b'x'
    elif case == 'wrong_digest':
        data[first] = b'z' * service._PART_BYTES
    elif case == 'wrong_result':
        pin['result_fingerprint'] = 'b' * 64
    elif case == 'foreign_binding':
        pin['binding']['connection_id'] = 999
    elif case == 'extra_key':
        pin['key'] = 'e' * 64
    elif case == 'oversized':
        pin['bundle_bytes'] = service._MAX_BYTES + 1
    elif case == 'bad_appointment':
        data[service._AUTHORITY, prefix + '.appointment'] += b'x'
    elif case == 'wrong_length':
        data[second] = b'x'
    elif case == 'root_missing':
        data.pop((service._AUTHORITY, 'root.pub'))
    elif case == 'wrong_flags':
        pin['execution_authorized'] = True
    elif case == 'pin_changes':
        original = service.read_authority_file
        reads = []

        def changing(path, name, max_bytes=16384):
            value = original(path, name, max_bytes=max_bytes)
            if (path, name) == pin_name:
                reads.append(1)
                if len(reads) > 1:
                    return b'changed'
            return value

        monkeypatch.setattr(service, 'read_authority_file', changing)
    if pin_name in data:
        data[pin_name] = canonical_statement(pin)
    with pytest.raises(AutomationPilotDenied):
        service.read_protected_combined_witnesses(binding=binding, result_fingerprint=result)


def test_writable_or_symlink_mount_is_not_optional(tmp_path):
    path = tmp_path / 'mount'
    path.mkdir()
    with pytest.raises(AutomationPilotDenied):
        service._mount_present(path)
    link = tmp_path / 'link'
    link.symlink_to(path, target_is_directory=True)
    with pytest.raises(AutomationPilotDenied):
        service._mount_present(link)
    assert service._mount_present(tmp_path / 'absent') is False
