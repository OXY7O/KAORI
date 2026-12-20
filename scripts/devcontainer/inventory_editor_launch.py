"""Entrypoints for the installed editor-mode receiver and independent reviewer."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sys
from pathlib import Path
from threading import Event

from app.infrastructure_automation.kubernetes.editor_inventory_publish_authority import DIRECTORY as INBOX
from app.infrastructure_automation.kubernetes.inventory_publication_handoff import PublicationDispatch, publisher_scope
from app.security.authority_files import read_authority_file
from scripts.devcontainer.inventory_editor_reviewer_identity import ReviewerBinding
from scripts.devcontainer.inventory_editor_reviewer_tls import _check
from scripts.devcontainer.inventory_editor_runtime import receiver_for_review, reviewer_for_review
from scripts.inventory_native_publish import create_publisher_app

CONFIG = Path('/run/kaori/editor-inventory-review')
CHANNEL = Path('/run/kaori/editor-inventory-channel')
CUSTODY = Path('/run/kaori/editor-inventory-custody')
REVIEWER_UID = 1202
REVIEWER_GID = 1202


def read_review() -> tuple[ReviewerBinding, PublicationDispatch, str]:
    raw = read_authority_file(CONFIG, 'review.json', max_bytes=1024)
    scope = publisher_scope()
    if raw is None or scope is None:
        raise ValueError('No isolated inventory review configuration.')
    record = json.loads(raw)
    ids = ('actor', 'review_event', 'reviewer_id', 'connection', 'provider_id')
    if (
        type(record) is not dict
        or set(record) != {*ids, 'schema', 'project', 'cluster', 'tls_sha256'}
        or record['schema'] != 'kaori.inventory.editor_runtime.v1'
        or any(type(record[key]) is not int or not 0 < record[key] < 2**63 for key in ids)
        or record['actor'] == record['reviewer_id']
        or (record['connection'], record['provider_id'], record['cluster'])
        != (scope.connection, scope.provider_id, scope.cluster)
        or REVIEWER_UID in (scope.web_uid, scope.writer_uid)
        or not isinstance(record['project'], str)
        or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', record['project'])
        or record['project'] != os.getenv('KAORI_LOCAL_INVENTORY_WRITER_TARGET')
        or not isinstance(record['tls_sha256'], str)
        or not re.fullmatch(r'[a-f0-9]{64}', record['tls_sha256'])
    ):
        raise ValueError('Protected inventory review configuration does not match the active target.')
    binding = ReviewerBinding(record['project'], scope.cluster, scope.connection, record['reviewer_id'])
    return binding, PublicationDispatch(scope, record['actor'], record['review_event']), record['tls_sha256']


def _serve_reviewer(app, certificate: Path, key: Path) -> None:
    from gunicorn.app.base import BaseApplication

    class ReviewerServer(BaseApplication):
        def load_config(self):
            for name, value in {
                'bind': '127.0.0.1:5444', 'workers': 1, 'threads': 1, 'worker_class': 'sync',
                'timeout': 20, 'graceful_timeout': 3, 'forwarded_allow_ips': '',
                'secure_scheme_headers': {}, 'accesslog': None,
                'certfile': str(certificate), 'keyfile': str(key), 'reload': False,
            }.items():
                self.cfg.set(name, value)

        def load(self):
            return app

    ReviewerServer().run()


def run(role: str) -> int:
    expected = {'receiver': (0, 0), 'reviewer': (REVIEWER_UID, REVIEWER_GID)}
    if role not in expected or (os.geteuid(), os.getegid()) != expected[role]:
        raise ValueError('Inventory service process identity refused.')
    binding, dispatch, tls_sha256 = read_review()
    db_app = create_publisher_app()
    if role == 'receiver':
        stopping = Event()

        def stop(_signal, _frame):
            stopping.set()

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
        try:
            return 0 if receiver_for_review(
                database_app=db_app, dispatch=dispatch, reviewer_id=binding.reviewer_id,
                reviewer_uid=REVIEWER_UID, reviewer_gid=REVIEWER_GID, socket_directory=CHANNEL,
                inbox=INBOX, stop_requested=stopping.is_set,
            ) else 2
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    certificate, key = (CUSTODY / 'reviewer-tls' / name for name in ('tls.crt', 'tls.key'))
    openssl = shutil.which('openssl')
    if openssl is None or _check(openssl, certificate, key) != tls_sha256:
        raise ValueError('Independent reviewer TLS pin was not qualified.')
    app = reviewer_for_review(
        database_app=db_app, custody=CUSTODY, binding=binding, dispatch=dispatch,
        installer_socket=CHANNEL / 'grant.sock',
    )
    _serve_reviewer(app, certificate, key)
    return 0


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise ValueError('One installed inventory service role is required.')
        raise SystemExit(run(sys.argv[1]))
    except (OSError, RuntimeError, ValueError, KeyError):
        raise SystemExit('Inventory approval service refused to start; preserve the installed target.') from None
