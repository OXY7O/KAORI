"""Local installer authority is separate from any signed deployment gate."""

from uuid import uuid4

import pytest

from scripts.devcontainer.native_transition_binding import Binding
from scripts.devcontainer.native_transition_local import LocalInstallerGate


def fixture_binding(project):
    return Binding(
        project, str(uuid4()), str(uuid4()), 'a' * 40, 'b' * 40,
        *('sha256:' + char * 64 for char in '1234'), '5' * 64,
    )


def fixture_state(tmp_path):
    parent = tmp_path / 'fresh'
    state = parent / 'kaori-dev-fresh-vscode-aaaaaaaaaaaaaaaa'
    parent.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    for path in (parent, state):
        (path / 'lifecycle.lock').touch(mode=0o600)
    return state


@pytest.mark.parametrize('answer,accepted', [('exact', True), ('wrong', False)])
def test_local_confirmation_requires_exact_target_and_source_then_consumes_distinct_marker(tmp_path, answer, accepted):
    state = fixture_state(tmp_path)
    binding = fixture_binding(state.name)
    gate = LocalInstallerGate(
        state=state, binding=binding, observe=lambda: binding,
        confirm=lambda expected: expected if answer == 'exact' else 'wrong',
    )
    assert gate.approve()
    gate.lock()
    try:
        with pytest.raises(ValueError):
            gate.locked_descriptors()
        if not accepted:
            with pytest.raises(ValueError):
                gate.recheck()
            assert not list(state.glob('*.spent'))
            return
        gate.recheck()
        gate.consume()
        marker = state / f'native-transition-{binding.operation}.spent'
        import hashlib

        receipt = state / f'native-transition-{binding.operation}.local-confirmed.json'
        assert receipt.read_bytes() == gate.payload
        assert receipt.stat().st_mode & 0o777 == 0o600
        assert marker.read_text() == f'native-transition-local-dev-v1 {hashlib.sha256(gate.payload).hexdigest()}\n'
        assert len(gate.locked_descriptors()) == 2
        with pytest.raises(ValueError):
            gate.consume()
    finally:
        gate.unlock()


def test_local_gate_refuses_changed_prepared_target_without_consuming(tmp_path):
    state = fixture_state(tmp_path)
    binding = fixture_binding(state.name)
    gate = LocalInstallerGate(
        state=state, binding=binding, observe=lambda: fixture_binding(state.name), confirm=lambda expected: expected,
    )
    gate.lock()
    try:
        with pytest.raises(ValueError):
            gate.recheck()
        assert not list(state.glob('*.spent'))
    finally:
        gate.unlock()


def test_local_fence_requalifies_exact_private_confirmation_and_cannot_pass_as_signed(tmp_path):
    import hashlib

    from scripts.devcontainer.native_transition_evidence import (
        MANIFEST,
        TransitionRefused,
        publish_transition_fence,
        verify_transition_fence,
    )

    state = fixture_state(tmp_path)
    binding = fixture_binding(state.name)
    gate = LocalInstallerGate(
        state=state, binding=binding, observe=lambda: binding, confirm=lambda expected: expected,
    )
    checkpoint = state / 'backups' / 'checkpoint.fixture'
    checkpoint.mkdir(mode=0o700, parents=True)
    fields = {
        'source-project': binding.project, 'source-sha': binding.installed_source,
        'cluster-id': binding.cluster, 'web-port': '5000', 'provider-image': 'provider-ref',
    }
    values = {**fields, 'checkpoint-format': 'native-v1'}
    for name in MANIFEST:
        target = checkpoint / name
        target.write_text(values.get(name, 'fixture') + '\n')
        target.chmod(0o600)
    manifest = checkpoint / 'SHA256SUMS'
    manifest.write_text(''.join(
        f'{hashlib.sha256((checkpoint / name).read_bytes()).hexdigest()}  {name}\n'
        for name in MANIFEST
    ))
    manifest.chmod(0o600)
    pointer = state / 'latest-checkpoint'
    pointer.write_text(str(checkpoint) + '\n')
    pointer.chmod(0o600)
    pin = hashlib.sha256(manifest.read_bytes()).hexdigest()
    approval_pin = hashlib.sha256(gate.payload).hexdigest()
    gate.lock()
    try:
        gate.recheck()
        gate.consume()
        publish_transition_fence(
            state, checkpoint, fields, pin, '', binding.operation, approval_pin, binding.candidate_source,
            authority_kind='local-dev',
        )
        verify_transition_fence(
            state, checkpoint, fields, pin, binding.operation, approval_pin, binding.candidate_source,
            authority_kind='local-dev',
        )
        with pytest.raises(TransitionRefused):
            verify_transition_fence(state, checkpoint, fields, pin, binding.operation, approval_pin, binding.candidate_source)
        (state / f'native-transition-{binding.operation}.local-confirmed.json').write_text('changed')
        with pytest.raises(TransitionRefused):
            verify_transition_fence(
                state, checkpoint, fields, pin, binding.operation, approval_pin, binding.candidate_source,
                authority_kind='local-dev',
            )
    finally:
        gate.unlock()
