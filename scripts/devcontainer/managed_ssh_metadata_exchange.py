"""Private bounded collector protocol; no token returned or recorded."""

import re

from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write

START = 'kaori.local.managed_ssh_metadata.collect.v1'
CHILD = 'kaori.local.managed_ssh_metadata.child.v1'
ACK = 'kaori.local.managed_ssh_metadata.committed.v1'
RESULT = 'kaori.local.managed_ssh_metadata.retired.v1'


def _deny():
    return ValueError('Managed SSH metadata private exchange refused; preserve target.')


def _token(value):
    return type(value) is str and 0 < len(value) <= 4096 and all(33 <= ord(c) <= 126 for c in value)


def _count(value):
    return type(value) is int and 0 < value <= 200


def drive_collection(reader, writer, *, request, permit_ref, current, collect):
    """Exactly one child credential over controller-owned private pipes.

    A protected job controls minting/retirement; its process must have no
    logger and no terminal. The controller injects a fixed workspace collector
    that consumes the token in one shot and returns only its committed count.
    """
    try:
        if not re.fullmatch(r'[a-f0-9]{64}', permit_ref) or current() is not True:
            raise _deny()
        write(writer, request)
        child = frame(reader)
        if (
            type(child) is not dict
            or set(child) != {'schema', 'permit_ref', 'token'}
            or child['schema'] != CHILD
            or child['permit_ref'] != permit_ref
            or not _token(child['token'])
            or current() is not True
        ):
            raise _deny()
        count = collect(child['token'])
        del child
        if not _count(count) or current() is not True:
            raise _deny()
        write(writer, {'schema': ACK, 'permit_ref': permit_ref, 'count': count})
        result = frame(reader)
        if (
            result != {'schema': RESULT, 'permit_ref': permit_ref, 'count': count, 'retired': True}
            or frame(reader) is not None
            or current() is not True
        ):
            raise _deny()
        return count
    except Exception:
        raise _deny() from None


def child_exchange(reader, writer, *, permit_ref, child, current):
    """Only metadata child leaves the isolated identity job over private pipe."""
    try:
        if not _token(child) or current() is not True:
            raise _deny()
        write(writer, {'schema': CHILD, 'permit_ref': permit_ref, 'token': child})
        ack = frame(reader)
        if (
            type(ack) is not dict
            or set(ack) != {'schema', 'permit_ref', 'count'}
            or ack['schema'] != ACK
            or ack['permit_ref'] != permit_ref
            or not _count(ack['count'])
            or current() is not True
        ):
            raise _deny()
        return ack['count']
    except Exception:
        raise _deny() from None
