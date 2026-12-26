"""Networkless create-only installation of the deployment role identities.

The private portable operator holds both lifecycle locks and exact owner
approval. The job mounts only completed native public custody and the empty
new private compartment, with no Docker socket, provider or app credentials.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer.worker_attachment_install import _read_public, read_context
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    appointment_fingerprint,
    register_appointment,
)

OUTPUT = Path('/run/kaori/worker-deployment-principals')


def create_role_appointment(
    directory: Path,
    *,
    project: str,
    cluster: str,
    connection_id: int,
    source_revision: str,
    verified_native: tuple[str, str, bytes, bytes],
) -> PrincipalAppointment:
    info = directory.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
        or any(directory.iterdir())
    ):
        raise ValueError('Empty protected appointment compartment required.')
    public = {}
    for role in ('reviewer', 'observer', 'provenance'):
        folder = directory / role
        folder.mkdir(mode=0o700, exist_ok=False)
        key = Ed25519PrivateKey.generate()
        raw = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        fd = os.open(folder / 'identity.pem', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        public[role] = key.public_key().public_bytes_raw()
        del key, raw
    p = PrincipalAppointment(
        project,
        cluster,
        connection_id,
        source_revision,
        public['reviewer'],
        public['observer'],
        public['provenance'],
        *verified_native,
    )
    public_directory = directory / 'registration'
    public_directory.mkdir(mode=0o700, exist_ok=False)
    register_appointment(
        public_directory / 'appointment.json',
        p,
        verified_native=verified_native,
        approved_fingerprint=appointment_fingerprint(p),
    )
    return p


def main() -> None:
    if len(sys.argv) != 6 or os.geteuid() != 1000:
        raise ValueError('Exact protected appointment job required.')
    project, cluster, source, native_source, image, connection_id = (
        *sys.argv[1:],
        os.environ.get('KAORI_PRINCIPAL_CONNECTION', ''),
    )
    if not connection_id.isascii() or not connection_id.isdigit() or not 0 < int(connection_id) <= 999999999:
        raise ValueError('Exact connection required.')
    completed = read_context(project, cluster, native_source, image)
    intake = json.loads(_read_public('intake.json'))
    refs = []
    for purpose in ('review', 'measurement'):
        public = serialization.load_pem_public_key(intake[purpose + '_public_key'].encode('ascii'))
        refs.append(
            hashlib.sha256(
                public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
            ).hexdigest()
        )
    p = create_role_appointment(
        OUTPUT,
        project=project,
        cluster=cluster,
        connection_id=int(connection_id),
        source_revision=source,
        verified_native=(refs[0], refs[1], completed.review_root, completed.measurement_root),
    )
    print(
        'WORKER_PRINCIPAL_APPOINTMENT=PASS; fingerprint='
        + appointment_fingerprint(p)
        + '; no runtime or execution authority'
    )


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Principal appointment refused; preserve partial state. No automatic retry.') from None
