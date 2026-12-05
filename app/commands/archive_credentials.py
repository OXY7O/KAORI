"""Read-only operator verification of the Archive native runtime consumer."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import click
from flask import current_app
from flask.cli import with_appcontext

from app.artifact_storage.openbao_credentials import (
    resolve_runtime_credentials,
    selector,
)


@click.command('archive-credentials-store')
@click.option(
    '--action', type=click.Choice(['verify-runtime', 'verify-candidate', 'verify-active']), default='verify-runtime'
)
@with_appcontext
def archive_credentials_store(action: str) -> None:
    try:
        _, version = selector()
        if action in ('verify-candidate', 'verify-active'):
            from sqlalchemy import or_, select

            from app.artifact_storage.service import build_artifact_storage
            from app.extensions.db import db
            from app.models.archive import ArchiveArtifact

            if current_app.config.get('ARCHIVE_STORAGE_BACKEND') != 's3':
                raise ValueError('Archive S3 required')
            if action == 'verify-candidate':
                if (
                    os.getenv('KAORI_ARCHIVE_NATIVE_CANDIDATE') != 'true'
                    or db.session.scalar(
                        select(ArchiveArtifact.id)
                        .where(
                            or_(
                                ArchiveArtifact.storage_backend == 's3',
                                ArchiveArtifact.data_uri.like('s3:%'),
                                ArchiveArtifact.manifest_uri.like('s3:%'),
                            )
                        )
                        .limit(1)
                    )
                    is not None
                ):
                    raise ValueError('Virgin Archive candidate required')
            elif os.getenv('KAORI_ARCHIVE_NATIVE_ACTIVE') != 'true':
                raise ValueError('Admitted active Archive required')
            backend = build_artifact_storage('archive')
            with TemporaryDirectory() as directory:
                source = Path(directory) / 'verification.txt'
                source.write_bytes(b'kaori archive storage verification\n')
                artifact = backend.save_file(source, f'archive/storage-verification/{uuid4().hex}.txt')
                try:
                    if not backend.exists(artifact.object_key):
                        raise ValueError('Archive probe missing')
                finally:
                    backend.delete(artifact.object_key)
                if backend.exists(artifact.object_key):
                    raise ValueError('Archive probe cleanup not confirmed')
        else:
            resolve_runtime_credentials()
    except Exception:
        raise click.ClickException(
            'Archive credential runtime verification failed; check scoped access and exact version.'
        ) from None
    click.echo(f'Archive credential store {action}: PASS (version {version}; material not displayed).')
