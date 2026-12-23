"""Materialize protected local publisher intake from an independently signed decision."""

import argparse
import json
import os
import re
import runpy
import sys
from contextlib import redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy.exc import SQLAlchemyError

from app.common.credential_version_proof import canonical_statement
from app.common.secret_provider_contracts import SecretProviderError
from app.security.authority_files import read_authority_file
from scripts.devcontainer.inventory_enrollment_candidate import prepare_candidate, prepare_pending_setup_candidate
from scripts.devcontainer.inventory_enrollment_decision import verify_local_enrollment_decision

_LIMIT = 8192
_FIELDS = {'connection', 'provider', 'requester', 'review_event', 'public_pem', 'decision'}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate publisher intake field.')
        result[key] = value
    return result


def materialize_intake(raw: bytes, *, target: str, source: str, image: str, cluster: str, now: datetime,
                       setup_only: bool = False) -> dict:
    if not 0 < len(raw) <= _LIMIT or not raw.isascii():
        raise ValueError('Invalid publisher intake packet.')
    packet = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(packet, dict) or set(packet) != _FIELDS:
        raise ValueError('Invalid publisher intake fields.')
    pin = read_authority_file(Path('/run/kaori/issuer-authority'), 'root.pub', max_bytes=65)
    if pin is None or re.fullmatch(rb'[a-f0-9]{64}\n?', pin) is None:
        raise ValueError('Deployment verification pin is unavailable.')
    target_args = dict(target=target, source=source, image=image, cluster=cluster, now=now)
    prepare = prepare_pending_setup_candidate if setup_only else prepare_candidate
    candidate = prepare(**target_args, **{name: packet[name] for name in _FIELDS - {'decision'}})
    return verify_local_enrollment_decision(
        candidate,
        packet['decision'],
        verification_key=Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin.decode('ascii'))),
        **target_args,
        **({'setup_only': True} if setup_only else {}),
    )



def create_setup_observation_app(version: int):
    """No web session, signer, provider credential, or mutable checkout is used."""
    from flask import Flask
    from sqlalchemy.engine import make_url

    from app.bootstrap.automation_operations import register_automation_provider_operations
    from app.extensions.db import db
    from app.infrastructure_automation.provider_operations import AUTOMATION_PROVIDER_OPERATIONS_EXTENSION
    from app.integrations.secrets_management.secrets_pki.providers.automation_inventory_store import (
        resolve_inventory_provider,
    )
    from app.security.protected_startup_material import read_protected_material
    from app.security.runtime_connection_contract import qualify_database_payload

    path = '/run/kaori/setup-db/postgresql-runtime.json'
    if os.geteuid() != 1000 or os.getenv('APP_ENV') != 'development' or not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise ValueError('Protected read-only setup observation required.')
    if any(os.getenv(key) for key in ('DATABASE_URL', 'SECRET_KEY', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD')):
        raise ValueError('Unexpected setup observation credential.')
    uri = make_url(qualify_database_payload(read_protected_material(path, version=version)))
    settings = {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
    if ((uri.username, uri.host, uri.port or 5432, uri.database) != ('kaori_runtime', 'db', 5432, 'kaori')
            or any(settings.get(name) != value for name, value in uri.query.items())):
        raise ValueError('Exact local database observation transport required.')
    # Like the local publisher, the observer pins TLS independently of the
    # ordinary native runtime URI. Conflicting parameters remain inadmissible.
    uri = uri.set(query=settings)
    app = Flask(__name__, static_folder=None)
    app.config.update(APP_ENV='development', SQLALCHEMY_DATABASE_URI=uri, SQLALCHEMY_TRACK_MODIFICATIONS=False,
                      SQLALCHEMY_ENGINE_OPTIONS={'isolation_level': 'REPEATABLE READ', 'connect_args': {
                          'connect_timeout': 5, 'options': '-c default_transaction_read_only=on',
                      }})
    db.init_app(app)
    register_automation_provider_operations(app)
    operations = app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION]
    app.extensions[AUTOMATION_PROVIDER_OPERATIONS_EXTENSION] = replace(
        operations, resolve_inventory_provider=partial(resolve_inventory_provider, metadata_only=True),
    )
    return app


def isolated_setup_intake(raw: bytes, *, target: str, source: str, image: str, cluster: str,
                          version: int, preview_connection: int | None = None) -> dict:
    from app.infrastructure_automation.kubernetes.inventory_publication_audit import _latest
    from app.models.openbao import OpenBaoInstance

    app = create_setup_observation_app(version)
    with app.app_context():
        provider = OpenBaoInstance.query.filter_by(
            cluster_id=cluster, ownership='internal', internal_slot='bundled', endpoint='https://secret-store:8200',
        ).one()
        os.environ.update(KAORI_LOCAL_INVENTORY_PROVIDER_ID=str(provider.integration_instance_id),
                          KAORI_LOCAL_INVENTORY_KV_MOUNT='kaori-automation')
        args = dict(target=target, source=source, image=image, cluster=cluster, now=datetime.now(UTC))
        if preview_connection is None:
            packet = json.loads(raw, object_pairs_hook=_unique)
            if packet.get('provider') != provider.integration_instance_id:
                raise ValueError('Protected setup provider differs.')
            return materialize_intake(raw, setup_only=True, **args)
        if not 0 < len(raw) <= 1024 or not raw.startswith(b'-----BEGIN PUBLIC KEY-----\n'):
            raise ValueError('Publisher public key required.')
        event = _latest(preview_connection, lock=False)
        data = event.metadata_json if event is not None else None
        if not isinstance(data, dict) or data.get('state') != 'pending':
            raise ValueError('No current pending setup request; request a review first.')
        candidate = prepare_pending_setup_candidate(
            **args, connection=preview_connection, provider=provider.integration_instance_id,
            requester=data['requester_id'], review_event=event.id, public_pem=raw.decode('ascii'),
        )
        return {'requester': data['requester_id'], 'candidate': candidate}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('target', 'source', 'image', 'cluster'):
        parser.add_argument('--' + arg, required=True)
    parser.add_argument('--setup-only', action='store_true')
    parser.add_argument('--db-version', type=int)
    parser.add_argument('--preview-connection', type=int)
    args = parser.parse_args()
    if os.environ.get('APP_ENV') != 'development' or os.geteuid() != 1000:
        raise SystemExit('Publisher intake requires the local workspace identity.')
    try:
        setup_only, version, preview = args.setup_only, args.db_version, args.preview_connection
        if setup_only:
            if type(version) is not int or not 0 < version < 2**31:
                raise ValueError('Exact database material version required.')
            result = isolated_setup_intake(sys.stdin.buffer.read(_LIMIT + 1), target=args.target,
                                           source=args.source, image=args.image, cluster=args.cluster,
                                           version=version, preview_connection=preview)
            sys.stdout.buffer.write(canonical_statement(result) + b'\n')
            return
        if version is not None or preview is not None:
            raise ValueError('Protected setup flags are not legacy intake.')
        launcher = Path(__file__).resolve().parents[2] / '.vscode' / 'automation-review.py'
        os.environ.update(runpy.run_path(str(launcher))['publisher_review_scope']())
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                result = materialize_intake(sys.stdin.buffer.read(_LIMIT + 1), target=args.target, source=args.source,
                                            image=args.image, cluster=args.cluster, now=datetime.now(UTC))
    except (ValueError, OSError, SQLAlchemyError, SecretProviderError, RecursionError):
        raise SystemExit('Current publisher admission could not be verified.') from None
    sys.stdout.buffer.write(canonical_statement(result) + b'\n')


if __name__ == '__main__':
    main()
