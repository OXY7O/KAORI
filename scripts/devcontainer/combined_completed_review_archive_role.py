"""Fixed post-attempt archive reviewer/owner role model.

No live launcher registration. The independent full-native installation
supplies the exact bound scope; reviewer is networkless and sees no archive
or DB, owner has no private signer. Only the exact archive writer has one
RW volume subpath and runs as UID1000 without capabilities. All other mounts
are read-only. The reader cannot accept a writer packet. No generic CLI.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import stat
import subprocess
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer import combined_terminal_review_archive_delivery as storage
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger, ledger_job
from scripts.devcontainer.worker_authority_principals import parse_appointment
from scripts.devcontainer.worker_combined_technical_prepared_launch import _qualify_fixed_role

ROLES = ('reviewer', 'reader', 'writer')
ROLE_LABEL = 'kaori.combined.archive-role'
NONCE_LABEL = 'kaori.combined.archive-nonce'


def _deny():
    return ValueError('Protected completed review archive role refused')


def archive_role_args(bound, nonce, role):
    from scripts.devcontainer.combined_native_full_preparation import QualifiedFullNativePreparation

    if (
        type(bound) is not BoundLedger
        or type(bound.full_native_preparation) is not QualifiedFullNativePreparation
        or bound.native_policy_reader_scope is not None
        or not _digest(nonce)
        or role not in ROLES
    ):
        raise _deny()
    p = parse_appointment(bound.appointment)
    if (p.project, p.cluster, p.source_revision, p.connection_id) != (
        bound.project,
        bound.cluster,
        bound.native_source,
        bound.connection_id,
    ):
        raise _deny()
    reviewer = role == 'reviewer'
    args = ledger_job(
        project=bound.project,
        cluster=bound.cluster,
        source=bound.source,
        native_source=bound.native_source,
        image=bound.image,
        checkout=bound.checkout,
        connection_id=bound.connection_id,
        nonce=nonce,
        operation='combined-post-prove' if reviewer else 'combined-post-run',
        db_version=None if reviewer else bound.db_version,
        review_scope=None if reviewer else bound.review_scope,
        full_native_preparation=bound.full_native_preparation,
    )
    args = args[: args.index(bound.image)]
    args[0] = 'create'
    args.remove('--rm')
    if not reviewer:
        args += ['--mount', storage.terminal_archive_mount(p, 'reader')]
    if role == 'writer':
        args += ['--mount', storage.terminal_archive_mount(p, 'writer')]
    args += [
        '--tmpfs',
        '/tmp:rw,nosuid,nodev,size=64m',
        '--no-healthcheck',
        '--pids-limit',
        '64',
        '--ipc',
        'none',
        '--label',
        ROLE_LABEL + '=' + role,
        '--label',
        NONCE_LABEL + '=' + nonce,
    ]
    return [
        *args,
        bound.image,
        '-B',
        '-m',
        'scripts.devcontainer.combined_completed_review_archive_role',
        role,
        bound.project,
        bound.cluster,
        bound.native_source,
        bound.image,
        str(bound.connection_id),
        nonce,
        '-' if reviewer else str(bound.db_version),
    ]


def qualify_archive_role(bound, nonce, role, identifier, image_env, row, *, phase):
    try:
        args = archive_role_args(bound, nonce, role)
        writer = (
            storage.terminal_archive_mount(parse_appointment(bound.appointment), 'writer') if role == 'writer' else None
        )
        return _qualify_fixed_role(
            bound.image, args, identifier, image_env, row, phase=phase, archive_writer_mount=writer
        )
    except Exception:
        return False


def prepare_archive_directory(bound):
    """Prepare only the exact installer-owned archive directory in private state.

    The prospective full controller calls this after independently qualified
    installation/selection and before registry/gate creation. Existing files
    remain intact; wrong scope, mount, ownership, mode or link is refusal,
    not repair. The separate role verifies actual mounted subpaths again.
    """
    from scripts.devcontainer.combined_native_full_preparation import QualifiedFullNativePreparation
    from scripts.devcontainer.portable_docker import PARENT, VOLUME

    fds = []
    try:
        if (
            os.geteuid() != 1000
            or os.getegid() != 1000
            or type(bound) is not BoundLedger
            or type(bound.full_native_preparation) is not QualifiedFullNativePreparation
            or PARENT.resolve(strict=True) != PARENT
        ):
            raise _deny()
        preparation = bound.full_native_preparation
        p = parse_appointment(bound.appointment)
        scope = preparation.scope
        if (
            (p.project, p.cluster, p.source_revision, p.connection_id)
            != (bound.project, bound.cluster, bound.native_source, bound.connection_id)
            or (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
            != (bound.project, bound.cluster, bound.source, bound.image, bound.connection_id)
            or preparation.execution_authorized is not False
            or preparation.mutation_authorized is not False
            or preparation.full_preflight_verified is not False
        ):
            raise _deny()
        # Reuse the exact full-native scope/mount contract, including the
        # independently registered four purposes and policy generation.
        archive_role_args(bound, '0' * 64, 'writer')
        bound.require_current()
        project = str(PARENT / p.project)
        target = project + '/combined-terminal-review'
        rows = [
            row
            for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
            if len(row := line.split()) > 8
            and (row[4] in (str(PARENT), project, target) or row[4].startswith(target + '/'))
        ]
        if (
            len(rows) != 1
            or rows[0][4] != str(PARENT)
            or not rows[0][3].endswith('/volumes/' + VOLUME + '/_data')
            or posixpath.normpath(rows[0][3]) != rows[0][3]
            or 'rw' not in rows[0][5].split(',')
            or 'ro' in rows[0][5].split(',')
        ):
            raise _deny()
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fds.append(os.open(PARENT, flags))
        root = os.fstat(fds[0])

        def private(fd, name=None, parent=None):
            info = os.fstat(fd)
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != 1000
                or info.st_gid != 1000
                or stat.S_IMODE(info.st_mode) != 0o700
                or info.st_dev != root.st_dev
                or os.fstatvfs(fd).f_flag & os.ST_RDONLY
            ):
                raise _deny()
            if parent is not None:
                current = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                    raise _deny()

        private(fds[0])
        fds.append(os.open(p.project, flags, dir_fd=fds[0]))
        private(fds[1], p.project, fds[0])
        for name in ('combined-terminal-review', str(p.connection_id)):
            parent = fds[-1]
            try:
                os.mkdir(name, mode=0o700, dir_fd=parent)
                os.fsync(parent)
            except FileExistsError:
                pass
            fds.append(os.open(name, flags, dir_fd=parent))
            private(fds[-1], name, parent)
        bound.require_current()
        for index, name in enumerate((p.project, 'combined-terminal-review', str(p.connection_id)), 1):
            private(fds[index], name, fds[index - 1])
    except Exception:
        raise _deny() from None
    finally:
        for fd in reversed(fds):
            os.close(fd)


def _archive_docker(*args):
    return subprocess.check_output(['docker', *args], text=True, timeout=20, stderr=subprocess.DEVNULL).strip()


def _archive_start(identifier, raw, timeout):
    return subprocess.run(
        ['docker', 'start', '--attach', '--interactive', identifier],
        input=raw,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
    )


def _run_archive_role(bound, nonce, role, raw, *, docker=_archive_docker, start=_archive_start):
    """One exact create/start/exit/cleanup, never retry or remove unknown roles."""
    from scripts.devcontainer.combined_completed_review_archive_transport import MAX_PACKET, MAX_RESPONSE

    identifier = None
    image_env = None
    output = None

    def listed():
        rows = docker('ps', '--all', '--quiet', '--no-trunc', '--filter', 'label=' + NONCE_LABEL + '=' + nonce)
        values = rows.splitlines() if rows else []
        if any(not _digest(value) for value in values) or len(set(values)) != len(values):
            raise _deny()
        return set(values)

    def row():
        values = json.loads(docker('inspect', '--type', 'container', identifier))
        if type(values) is not list or len(values) != 1 or values[0].get('Id') != identifier:
            raise _deny()
        return values[0]

    def qualify(value, phase):
        return qualify_archive_role(bound, nonce, role, identifier, image_env, value, phase=phase)

    try:
        if type(raw) is not bytes or not 0 < len(raw) <= MAX_PACKET:
            raise _deny()
        args = archive_role_args(bound, nonce, role)
        bound.require_current()
        if listed():
            raise _deny()
        images = json.loads(docker('image', 'inspect', bound.image))
        if len(images) != 1 or images[0]['Id'] != bound.image or type(images[0]['Config']['Env']) is not list:
            raise _deny()
        image_env = tuple(images[0]['Config']['Env'])
        candidate = docker(*args)
        if not _digest(candidate):
            raise _deny()
        identifier = candidate
        if listed() != {identifier} or not qualify(row(), 'created'):
            raise _deny()
        bound.require_current()
        result = start(identifier, raw, 20 if role == 'reviewer' else 60)
        exited = row()
        limit = 16384 if role == 'reviewer' else MAX_RESPONSE
        if (
            listed() != {identifier}
            or not qualify(exited, 'exited')
            or exited['State'].get('ExitCode') != 0
            or result.returncode != 0
            or type(result.stdout) is not bytes
            or not 0 < len(result.stdout) <= limit
        ):
            raise _deny()
        bound.require_current()
        output = result.stdout
    except Exception:
        output = None
    finally:
        # A known, independently requalified created/exited role may be
        # removed without force. Never touch an unexpected or running role
        # (e.g. uncertain archive write); the recorded attempt is preserved.
        if identifier is not None:
            try:
                bound.require_current()
                observed = row()
                phase = observed['State']['Status']
                if listed() != {identifier} or phase not in ('created', 'exited') or not qualify(observed, phase):
                    raise _deny()
                if docker('rm', identifier) != identifier or listed():
                    raise _deny()
            except Exception:
                output = None
    return output


def invoke_archive_review(bound, captured, *, read_pins, clock):
    """Post-attempt review owner only; one reviewer, one writer, one reader.

    This is separate from the live worker/gate and does not alter a committed
    result. Missing storage or uncertain readback is review-pending, never an
    automatic second collection or writer retry.
    """
    from hashlib import sha256
    from secrets import token_hex

    from app.bootstrap import combined_technical_poststart_operator as owner
    from scripts.devcontainer import combined_completed_review_archive_transport as transport
    from scripts.devcontainer.combined_completed_review_archive import CapturedCompletedReview, CompletedReviewArchive
    from scripts.devcontainer.combined_native_full_preparation import QualifiedFullNativePreparation
    from scripts.devcontainer.worker_authority_principals import verify_role_proof
    from scripts.devcontainer.worker_ledger_transport import decode_read_proof

    pending = CompletedReviewArchive('review-pending')
    try:
        if type(bound) is not BoundLedger or type(captured) is not CapturedCompletedReview:
            raise _deny()
        preparation = bound.full_native_preparation
        if type(preparation) is not QualifiedFullNativePreparation:
            raise _deny()
        bound.require_current()
        p = parse_appointment(bound.appointment)
        request = owner.decode_poststart_request(
            captured.terminal_request, p, read_pins=read_pins, now=clock(), require_fresh=True
        )
        if (
            request is None
            or request.operation != 'read-result'
            or request.basis.admission.binding != captured.binding
            or sha256(request.result_wire).hexdigest() != captured.result_fingerprint
        ):
            raise _deny()
        preparation.require_binding(captured.binding, request.basis.admission.targets)
        nonce = token_hex(32)
        proof_wire = _run_archive_role(bound, nonce, 'reviewer', captured.terminal_request)
        proof = decode_read_proof(proof_wire, expected_nonce=nonce) if proof_wire is not None else None
        if proof is None or not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='reviewer',
            operation=owner.POST_ACTIONS['read-result'],
            content_ref=owner.poststart_ref(p, captured.terminal_request, 'read-result'),
            nonce=nonce,
            now=clock(),
        ):
            raise _deny()
        packet = transport.archive_owner_packet(captured.terminal_request, captured.source_wire, proof)
        recorded_wire = _run_archive_role(bound, nonce, 'writer', packet)
        recorded = transport.decode_archive_outcome(recorded_wire, p=p, nonce=nonce, packet=packet)
        if recorded is None or recorded.status != 'recorded':
            return recorded if recorded is not None else pending
        packet = transport.archive_reader_packet(captured.terminal_request, proof)
        read_wire = _run_archive_role(bound, nonce, 'reader', packet)
        observed = transport.decode_archive_outcome(read_wire, p=p, nonce=nonce, packet=packet)
        if observed != recorded:
            raise _deny()
        bound.require_current()
        return observed
    except Exception:
        return pending


def main():
    from app.bootstrap.combined_technical_request_operator import SOURCE_PATH
    from scripts.devcontainer import combined_completed_review_archive_transport as transport
    from scripts.devcontainer.worker_combined_technical_owner_transport import read_native_owner_pins
    from scripts.devcontainer.worker_ledger_transport import (
        _DB,
        _KEY,
        _context,
        _role_key,
        create_locked_ledger_app,
        encode_read_proof,
    )

    if len(sys.argv) != 9 or os.geteuid() != 1000 or os.getegid() != 1000:
        raise _deny()
    role, project, cluster, native_source, image, connection, nonce, version = sys.argv[1:]
    if role not in ROLES or re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None or not _digest(nonce):
        raise _deny()
    p, native = _context(project, cluster, native_source, image, int(connection))

    def read_pins():
        return read_native_owner_pins(p, image)

    def clock():
        return datetime.now(UTC)

    if role == 'reviewer':
        if (
            version != '-'
            or _DB.exists()
            or Path(SOURCE_PATH).exists()
            or storage.READER.exists()
            or storage.WRITER.exists()
        ):
            raise _deny()
        from app.bootstrap.combined_technical_poststart_operator import MAX_POST_REQUEST

        raw = sys.stdin.buffer.read(MAX_POST_REQUEST + 1)
        value = transport.prove_archive_owner(p, _role_key(), raw=raw, nonce=nonce, now=clock(), read_pins=read_pins)
        if value is None:
            raise _deny()
        sys.stdout.buffer.write(encode_read_proof(value))
        return
    if (
        _KEY.exists()
        or re.fullmatch(r'[1-9][0-9]{0,8}', version) is None
        or not os.statvfs(SOURCE_PATH).f_flag & os.ST_RDONLY
        or (role == 'reader' and storage.WRITER.exists())
    ):
        raise _deny()
    os.close(storage._directory(p, 'reader'))
    if role == 'writer':
        os.close(storage._directory(p, 'writer'))
    raw = sys.stdin.buffer.read(transport.MAX_PACKET + 1)
    if not 0 < len(raw) <= transport.MAX_PACKET:
        raise _deny()
    execute = transport.execute_archive_owner if role == 'writer' else transport.execute_archive_reader
    with redirect_stdout(sys.stderr):
        app = create_locked_ledger_app(int(version))
        with app.app_context():
            result = execute(p, native, nonce=nonce, raw=raw, read_pins=read_pins, clock=clock)
    if len(result) > transport.MAX_RESPONSE:
        raise _deny()
    sys.stdout.buffer.write(result)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Protected completed review archive refused; preserve recorded result.') from None
