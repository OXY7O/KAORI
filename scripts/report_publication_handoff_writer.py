"""Independently launched, single-connection Report writer candidate."""

from __future__ import annotations

import os
import socket
import stat
import sys
from datetime import UTC, datetime
from getpass import getpass
from pathlib import Path

from app.integrations.secrets_management.secrets_pki.providers.kv2_http import (
    KV2HTTPTransport,
    KV2TransportPolicy,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao import bootstrap
from app.reports.storage import publication_handoff as handoff
from scripts.report_native_publication import publish_as_native_workload, publish_as_operator, verify_policy


def _require_writer_socket_mode(path: Path) -> None:
    mode = path.lstat().st_mode
    if not stat.S_ISSOCK(mode) or stat.S_IMODE(mode) != 0o660:
        raise ValueError('Private writer socket required')


def main() -> None:
    bound = False
    try:
        if not all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)):
            raise ValueError('Private terminal required')
        legacy = sys.argv[1:] == ['--legacy-root']
        if sys.argv[1:] and not legacy:
            raise ValueError('Unsupported writer authority mode')
        approved = handoff.intent()
        if approved is None or os.geteuid() != approved.writer_uid:
            raise ValueError('Independent writer authority required')
        parent = handoff.SOCKET_PATH.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != approved.writer_uid or parent.st_mode & 0o027:
            raise ValueError('Private writer socket directory required')
        if not os.getenv('INTEGRATION_OPENBAO_CA_BUNDLE', '').strip():
            raise ValueError('Approved CA required')
        transport = KV2HTTPTransport(
            endpoint=bootstrap.ENDPOINT,
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )
        if input(f'Confirm isolated publication operation {approved.operation}: ') != approved.operation:
            raise ValueError('Operation not confirmed')
        if legacy:
            root = getpass('Transient independent operator root token: ')
            verify_policy(transport, root, approved.cluster)
        if handoff.intent() != approved:
            raise ValueError('Publication authority expired')
        # Exclusive durable attempt marker; the adapter must preserve this
        # writer-owned directory across one-shot process recreation.
        marker = handoff.SOCKET_PATH.parent / (approved.operation + '.attempted')
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as handle:
            handle.write('attempted\n')
            handle.flush()
            os.fsync(handle.fileno())
        dir_fd = os.open(handoff.SOCKET_PATH.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            os.umask(0o117)
            listener.bind(str(handoff.SOCKET_PATH))
            bound = True
            # Bind with the restrictive umask; never widen an existing path.
            _require_writer_socket_mode(handoff.SOCKET_PATH)
            listener.listen(1)
            listener.settimeout(min(120, max(1, (approved.expires - datetime.now(UTC)).total_seconds())))
            connection, _ = listener.accept()
            # Remove the endpoint immediately; only this accepted connection can continue.
            handoff.SOCKET_PATH.unlink()
            bound = False
            with connection:
                connection.settimeout(15)
                if handoff.peer_uid(connection) != approved.web_uid:
                    raise ValueError('Unqualified web peer')
                request = handoff.read_frame(connection)
                if (
                    set(request) != {'operation', 'actor', 'payload'}
                    or request['operation'] != approved.operation
                    or type(request['actor']) is not int
                    or request['actor'] != approved.actor
                    or handoff.intent() != approved
                ):
                    raise ValueError('Unqualified publication request')
                if legacy:
                    result = publish_as_operator(
                        transport, root=root, cluster_id=approved.cluster, payload=request['payload']
                    )
                else:
                    result = publish_as_native_workload(
                        transport, cluster_id=approved.cluster, payload=request['payload']
                    )
                handoff.send_frame(
                    connection,
                    {
                        'operation': approved.operation,
                        'cluster': result.cluster_id,
                        'version': result.version,
                        'status': 'published',
                    },
                )
        print('REPORT_UI_HANDOFF=PASS; writer retired; backend not activated')
    except Exception:
        raise SystemExit('ABORT: Report handoff incomplete; inspect native state before any retry.') from None
    finally:
        if bound:
            handoff.SOCKET_PATH.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
