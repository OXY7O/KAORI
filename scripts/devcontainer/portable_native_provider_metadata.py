"""Stock protected installer: prepare one separate metadata workload locally.

Only a current independently approved native source is eligible. Private RSA
material remains in the canonical protected role volume; caller receives only
public key and fingerprint. No provider login, key creation or grant is made.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from hashlib import sha256

from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer import managed_issuer_host_controller as issuer
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.managed_native_owner_registration import PURPOSES, provider_reference

SCHEMA = 'kaori.automation.native_provider_metadata_workload.v1'


def _deny():
    return ValueError('Protected metadata workload preparation refused; preserve target')


def _open_dir(path):
    if path.resolve(strict=True) != path:
        raise _deny()
    fd = issuer._directory_fd(path)
    if os.fstat(fd).st_gid != os.getegid():
        os.close(fd)
        raise _deny()
    return fd


def _public(fd):
    key = issuer._file_fd(fd, 'identity.pem', 8192)
    try:

        def run(fmt):
            check = subprocess.run(
                ['openssl', 'pkey', '-in', f'/proc/self/fd/{key}', '-pubout', '-outform', fmt],
                capture_output=True,
                check=False,
                timeout=15,
                pass_fds=(key,),
            )
            if check.returncode or not 0 < len(check.stdout) <= 4096:
                raise _deny()
            os.lseek(key, 0, os.SEEK_SET)
            return check.stdout

        return run('PEM'), sha256(run('DER')).hexdigest()
    finally:
        os.close(key)


def prepare_metadata_workload(expected, *, checkout, read_approved, allow_create=True, workload_kind='metadata'):
    """Prepare once, preserve completed workload for same-source catalog renewals."""
    if (
        workload_kind not in ('metadata', 'signer')
        or type(expected) is not dict
        or set(expected) != {'scope', 'purpose', 'catalog_fingerprint', 'source'}
        or expected['purpose'] not in PURPOSES
        or not host._hex(expected['catalog_fingerprint'])
        or type(expected['source']) is not dict
        or set(expected['source']) != {'state', 'public_key', 'authority_ref', 'source_fingerprint'}
        or expected['source']['state'] != 'registered'
        or not all(host._hex(expected['source'][k]) for k in ('public_key', 'authority_ref', 'source_fingerprint'))
        or expected['source']['authority_ref'] != provider_reference(expected['scope'], expected['purpose'])
        or type(allow_create) is not bool
        or not callable(read_approved)
        or os.geteuid() != 1000
    ):
        raise _deny()
    frozen = canonical(expected)
    state = host._require_host_context(expected['scope'], checkout)
    base = state / 'combined-independent-witness'
    role_directory = 'provider-' + workload_kind
    schema = SCHEMA if workload_kind == 'metadata' else 'kaori.automation.native_provider_signer_workload.v1'
    parent = base / role_directory
    leaf = parent / expected['purpose']
    basefd = parentfd = rolefd = None

    def current():
        host._locks(state)
        if canonical(expected) != frozen or canonical(read_approved()) != frozen:
            raise _deny()

    try:
        current()
        basefd = _open_dir(base)
        if allow_create:
            try:
                os.mkdir(role_directory, mode=0o700, dir_fd=basefd)
                os.fsync(basefd)
            except FileExistsError:
                pass
        parentfd = _open_dir(parent)
        created = False
        if allow_create:
            try:
                os.mkdir(expected['purpose'], mode=0o700, dir_fd=parentfd)
                os.fsync(parentfd)
                created = True
            except FileExistsError:
                pass
        rolefd = _open_dir(leaf)
        current()
        binding = dict(schema=schema, scope=expected['scope'], purpose=expected['purpose'], source=expected['source'])
        if created:
            claim = canonical(dict(binding, initial_catalog_fingerprint=expected['catalog_fingerprint']))
            journal._create(rolefd, 'pending', claim)
            current()
            keyfd = os.open('identity.pem', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=rolefd)
            try:
                generated = subprocess.run(
                    ['openssl', 'genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:3072'],
                    stdout=keyfd,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=60,
                )
                if generated.returncode:
                    raise _deny()
                os.fsync(keyfd)
            finally:
                os.close(keyfd)
            public, digest = _public(rolefd)
            journal._create(rolefd, 'identity.pub', public)
            current()
            journal._create(
                rolefd,
                'verified',
                canonical(
                    dict(
                        schema=schema,
                        claim_sha256=sha256(claim).hexdigest(),
                        workload_public_sha256=digest,
                        public_sha256=sha256(public).hexdigest(),
                    )
                ),
            )
        claim = issuer._read(rolefd, 'pending', 4096)
        record = json.loads(claim)
        if (
            type(record) is not dict
            or canonical(record) != claim
            or set(record) != set(binding) | {'initial_catalog_fingerprint'}
            or not host._hex(record['initial_catalog_fingerprint'])
            or {k: record[k] for k in binding} != binding
        ):
            raise _deny()
        public, digest = _public(rolefd)
        if (
            issuer._read(rolefd, 'identity.pub', 4096) != public
            or issuer._read(rolefd, 'verified', 4096)
            != canonical(
                dict(
                    schema=schema,
                    claim_sha256=sha256(claim).hexdigest(),
                    workload_public_sha256=digest,
                    public_sha256=sha256(public).hexdigest(),
                )
            )
            or set(os.listdir(rolefd)) != {'pending', 'identity.pem', 'identity.pub', 'verified'}
        ):
            raise _deny()
        current()
        for path, fd in ((base, basefd), (parent, parentfd), (leaf, rolefd)):
            info = path.lstat()
            if (info.st_dev, info.st_ino) != (os.fstat(fd).st_dev, os.fstat(fd).st_ino) or not stat.S_ISDIR(
                info.st_mode
            ):
                raise _deny()
        return dict(public_key=public.decode('ascii'), workload_public_sha256=digest)
    except Exception:
        raise _deny() from None
    finally:
        for fd in (rolefd, parentfd, basefd):
            if fd is not None:
                os.close(fd)
