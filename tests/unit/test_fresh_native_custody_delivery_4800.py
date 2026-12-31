from datetime import timedelta

import pytest
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup
from test_fresh_native_custody_ports_4800 import approved as approved

from scripts.devcontainer import fresh_native_custody_ports as ports


@pytest.fixture
def target(approved, tmp_path, monkeypatch):
    from scripts.devcontainer import fresh_native_custody_delivery as delivery

    prepared, key, payload, write, args, calls, state, read_key = approved
    # Existing fixture creates a correctly signed wire; capture it without exercising fixture provisioning.
    from app.common.credential_version_proof import canonical_statement

    wire = canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    directory = tmp_path / 'writer'
    directory.mkdir(mode=0o755)
    role = {'writer': True}

    def open_dir(value, *, readonly):
        if readonly == role['writer']:
            raise ValueError('unqualified fixture mount')
        return delivery.os.open(directory, delivery.os.O_RDONLY | delivery.os.O_DIRECTORY)

    monkeypatch.setattr(delivery, '_open_approval', open_dir)
    monkeypatch.setattr(delivery, 'read_installed_owner_pin', lambda binding: read_key['key'])
    monkeypatch.setattr(delivery, '_read_intakes', lambda binding: tuple(state['raws']))
    return delivery, prepared, wire, directory, role, state, read_key, args


def test_writer_and_reader_share_exact_generation_but_isolate_mutability(target):
    delivery, prepared, wire, directory, role, state, read_key, args = target
    write_mount = delivery.fresh_approval_writer_mount(prepared)
    read_mount = ports.fresh_approval_mount(prepared)
    assert 'readonly' not in write_mount and 'readonly' in read_mount
    assert ports._approval_subpath(prepared) in write_mount
    assert ports._approval_subpath(prepared) in read_mount
    result = delivery.publish_owner_approval(
        prepared.binding, wire, read_binding=args['read_binding'], clock=args['clock']
    )
    assert result == prepared.fingerprint
    assert (directory / ports.APPROVAL_FILE).read_bytes() == wire
    assert (directory / ports.APPROVAL_FILE).stat().st_mode & 0o777 == 0o444
    with pytest.raises(ValueError):
        delivery.publish_owner_approval(prepared.binding, wire, read_binding=args['read_binding'], clock=args['clock'])
    role['writer'] = False
    assert (
        delivery.read_delivered_approval(prepared.binding, read_binding=args['read_binding'], clock=args['clock'])
        == result
    )


@pytest.mark.parametrize('fault', ['wrong-key', 'expired', 'changed-intake', 'tamper', 'readonly-writer'])
def test_writer_refuses_before_receipt(target, fault):
    delivery, prepared, wire, directory, role, state, read_key, args = target
    if fault == 'wrong-key':
        read_key['key'] = bytes(32)
    elif fault == 'expired':
        state['now'] += timedelta(minutes=16)
    elif fault == 'changed-intake':
        state['raws'] = state['raws'][:2]
    elif fault == 'tamper':
        wire += b' '
    elif fault == 'readonly-writer':
        role['writer'] = False
    with pytest.raises(ValueError):
        delivery.publish_owner_approval(prepared.binding, wire, read_binding=args['read_binding'], clock=args['clock'])
    assert not list(directory.iterdir())


def test_readback_tamper_fails_closed(target):
    delivery, prepared, wire, directory, role, state, read_key, args = target
    delivery.publish_owner_approval(prepared.binding, wire, read_binding=args['read_binding'], clock=args['clock'])
    role['writer'] = False
    path = directory / ports.APPROVAL_FILE
    path.chmod(0o644)
    path.write_bytes(wire + b' ')
    path.chmod(0o444)
    with pytest.raises(ValueError):
        delivery.read_delivered_approval(prepared.binding, read_binding=args['read_binding'], clock=args['clock'])


def test_exact_generation_is_create_only_after_signature(target, monkeypatch):
    delivery, value, wire, directory, role, state, read_key, args = target
    monkeypatch.setattr(
        delivery,
        '_open_parent',
        lambda binding: delivery.os.open(directory, delivery.os.O_RDONLY | delivery.os.O_DIRECTORY),
        raising=False,
    )
    with pytest.raises(ValueError):
        delivery.prepare_approval_generation(
            value.binding, wire + b' ', read_binding=args['read_binding'], clock=args['clock']
        )
    assert not list(directory.iterdir())
    assert (
        delivery.prepare_approval_generation(
            value.binding, wire, read_binding=args['read_binding'], clock=args['clock']
        )
        == value.fingerprint
    )
    generation = directory / value.fingerprint
    assert generation.is_dir() and not list(generation.iterdir())
    with pytest.raises(ValueError):
        delivery.prepare_approval_generation(
            value.binding, wire, read_binding=args['read_binding'], clock=args['clock']
        )
