"""Validate a native checkpoint and record the internal transition fence."""

import argparse
import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

MANIFEST = (
    "kaori.dump", "openbao.dump", "instance.tar", "source-sha", "cluster-id",
    "source-project", "provider-image", "checkpoint-format", "startup-versions", "web-port",
)
BINDING = ("source-project", "source-sha", "cluster-id", "web-port", "provider-image")


class TransitionRefused(ValueError):
    """Checkpoint evidence is not safe to bind to this review."""


def _private(info, kind, mode):
    return (kind(info.st_mode) and stat.S_IMODE(info.st_mode) == mode
            and info.st_uid == os.getuid())


@contextmanager
def _member(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not _private(info, stat.S_ISREG, 0o600) or info.st_size == 0 or info.st_nlink != 1:
            raise TransitionRefused("checkpoint members must be private regular files")
        yield stream


def checkpoint_evidence(path, binding, pin, *, sync=False):
    """Validate an externally supplied manifest pin and exact checkpoint identity."""
    if set(binding) != set(BINDING) or not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise TransitionRefused("exact checkpoint identity and manifest pin required")
    try:
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise TransitionRefused("canonical absolute checkpoint directory required")
        directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not _private(os.fstat(directory), stat.S_ISDIR, 0o700):
                raise TransitionRefused("checkpoint directory must be private")
            if set(os.listdir(directory)) != set(MANIFEST) | {"SHA256SUMS"}:
                raise TransitionRefused("unexpected checkpoint members")
            with _member(directory, "SHA256SUMS") as stream:
                recorded = stream.read(2049)
                if sync:
                    os.fsync(stream.fileno())
            if len(recorded) > 2048 or hashlib.sha256(recorded).hexdigest() != pin:
                raise TransitionRefused("checkpoint manifest pin differs")
            expected = {**binding, "checkpoint-format": "native-v1"}
            checksums = []
            for name in MANIFEST:
                with _member(directory, name) as stream:
                    if name in expected:
                        data = stream.read(513)
                        if data != (expected[name] + "\n").encode("ascii"):
                            raise TransitionRefused("checkpoint identity differs")
                        digest = hashlib.sha256(data)
                    else:
                        digest = hashlib.file_digest(stream, "sha256")
                    if sync:
                        os.fsync(stream.fileno())
                checksums.append(f"{digest.hexdigest()}  {name}\n")
            if recorded != "".join(checksums).encode("ascii"):
                raise TransitionRefused("checkpoint member checksum differs")
            if sync:
                os.fsync(directory)
        finally:
            os.close(directory)
    except (OSError, UnicodeError) as exc:
        raise TransitionRefused("checkpoint unavailable or not private") from exc


def _consumed_record(approval_pin, authority_kind):
    formats = {'signed': 'native-transition-v1', 'local-dev': 'native-transition-local-dev-v1'}
    if authority_kind not in formats:
        raise TransitionRefused('unqualified authority kind')
    return f'{formats[authority_kind]} {approval_pin}\n'.encode('ascii')


def _verify_local_confirmation(directory, binding, operation, approval_pin, candidate, authority_kind):
    if authority_kind != 'local-dev':
        return
    with _member(directory, f'native-transition-{operation}.local-confirmed.json') as stream:
        raw = stream.read(4097)
        if not 0 < len(raw) <= 4096 or hashlib.sha256(raw).hexdigest() != approval_pin:
            raise TransitionRefused('local operator confirmation pin differs')
        statement = json.loads(raw)
        expected = {
            'schema': 'kaori-native-transition-local-dev-v1', 'project': binding['source-project'],
            'cluster': binding['cluster-id'], 'installed_source': binding['source-sha'],
            'candidate_source': candidate, 'operation': operation,
        }
        if (
            type(statement) is not dict or any(statement.get(k) != v for k, v in expected.items())
            or set(statement) != set(expected) | {
                'installed_image', 'candidate_image', 'worker_image', 'provider_image',
                'reviewed_checkpoint_sha256', 'issued_at',
            }
            or not all(isinstance(statement.get(k), str) and re.fullmatch(r'sha256:[a-f0-9]{64}', statement[k]) for k in (
                'installed_image', 'candidate_image', 'worker_image', 'provider_image',
            ))
            or not isinstance(statement.get('reviewed_checkpoint_sha256'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', statement['reviewed_checkpoint_sha256'])
            or statement['installed_image'] == statement['candidate_image']
            or json.dumps(statement, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii') != raw
        ):
            raise TransitionRefused('local operator confirmation binding differs')


def _fence_receipt(path, binding, pin, operation, approval_pin, candidate, authority_kind='signed'):
    receipt = {
        "format": "native-transition-pending-v1",
        "operation": operation,
        "approval_sha256": approval_pin,
        "checkpoint": path.name,
        "checkpoint_manifest_sha256": pin,
        "installed_sha": binding["source-sha"],
        "candidate_sha": candidate,
        "project": binding["source-project"],
    }
    if authority_kind != "signed":
        receipt["authority_kind"] = authority_kind
    return (json.dumps(receipt, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def verify_transition_fence(state, path, binding, pin, operation, approval_pin, candidate, *, authority_kind="signed"):
    """Requalify the spent packet and paired checkpoint before mutation under the installer locks."""
    try:
        identity = UUID(operation)
        if (
            str(identity) != operation or not identity.int
            or not re.fullmatch(r"[a-f0-9]{64}", approval_pin)
            or not re.fullmatch(r"[a-f0-9]{40}", candidate)
            or candidate == binding.get("source-sha")
            or not state.is_absolute() or state.resolve(strict=True) != state
            or state.name != binding.get("source-project")
            or path.parent != state / "backups"
            or not re.fullmatch(r"checkpoint\.[A-Za-z0-9]+", path.name)
        ):
            raise TransitionRefused("exact transition fence binding required")
        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not _private(os.fstat(directory), stat.S_ISDIR, 0o700):
                raise TransitionRefused("transition state must be private")
            with _member(directory, f"native-transition-{operation}.spent") as spent:
                if spent.read(128) != _consumed_record(approval_pin, authority_kind):
                    raise TransitionRefused("transition operation consumption differs")
            _verify_local_confirmation(directory, binding, operation, approval_pin, candidate, authority_kind)
            with _member(directory, "latest-checkpoint") as pointer:
                if pointer.read(4097) != (str(path) + "\n").encode("ascii"):
                    raise TransitionRefused("published checkpoint pointer differs")
            expected = _fence_receipt(path, binding, pin, operation, approval_pin, candidate, authority_kind)
            with _member(directory, "upgrade-pending") as marker:
                if marker.read(len(expected) + 1) != expected:
                    raise TransitionRefused("transition fence differs from expected operation")
            checkpoint_evidence(path, binding, pin)
        finally:
            os.close(directory)
    except TransitionRefused:
        raise
    except (OSError, UnicodeError, ValueError, KeyError) as exc:
        raise TransitionRefused("transition fence readback unavailable") from exc


def publish_transition_fence(
    state, path, binding, pin, previous, operation, approval_pin, candidate, *, authority_kind="signed",
):
    """Fence normal lifecycle commands after a fresh capture, under caller-owned locks.

    Deliberately not a legacy upgrade SHA or a portable recovery receipt.
    An incomplete marker still holds the old lifecycle. Never clear it here.
    """
    try:
        identity = UUID(operation)
        if (
            str(identity) != operation or not identity.int
            or not re.fullmatch(r"[a-f0-9]{64}", approval_pin)
            or not re.fullmatch(r"[a-f0-9]{40}", candidate)
            or candidate == binding.get("source-sha")
            or not state.is_absolute() or state.resolve(strict=True) != state
            or state.name != binding.get("source-project")
            or path.parent != state / "backups"
            or not re.fullmatch(r"checkpoint\.[A-Za-z0-9]+", path.name)
            or previous == str(path)
        ):
            raise TransitionRefused("fresh exact checkpoint and transition identity required")

        directory = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not _private(os.fstat(directory), stat.S_ISDIR, 0o700):
                raise TransitionRefused("transition state must be private")
            for pending in ("upgrade-pending", "native-restore-pending", "config-pending",
                            "portable-editor-rebuild-pending", "worker-recreate-pending"):
                try:
                    os.stat(pending, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                else:
                    raise TransitionRefused("another lifecycle transaction is pending")
            with _member(directory, f"native-transition-{operation}.spent") as spent:
                if spent.read(128) != _consumed_record(approval_pin, authority_kind):
                    raise TransitionRefused("transition operation consumption differs")
            _verify_local_confirmation(directory, binding, operation, approval_pin, candidate, authority_kind)
            with _member(directory, "latest-checkpoint") as pointer:
                if pointer.read(4097) != (str(path) + "\n").encode():
                    raise TransitionRefused("published checkpoint pointer differs")
            checkpoint_evidence(path, binding, pin)
            receipt = _fence_receipt(path, binding, pin, operation, approval_pin, candidate, authority_kind)
            fd = os.open("upgrade-pending", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
            with os.fdopen(fd, "wb") as stream:
                stream.write(receipt)
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(directory)
        finally:
            os.close(directory)
    except TransitionRefused:
        raise
    except (OSError, UnicodeError, ValueError) as exc:
        raise TransitionRefused("transition fence unavailable or durability unconfirmed") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--sync-capture", action="store_true", help="Sync verified installer capture before publication.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fence-transition-state", type=Path, help=argparse.SUPPRESS)
    mode.add_argument("--verify-transition-state", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--prior-checkpoint", help=argparse.SUPPRESS)
    parser.add_argument("--operation", help=argparse.SUPPRESS)
    parser.add_argument("--approval-sha256", help=argparse.SUPPRESS)
    parser.add_argument("--candidate-sha", help=argparse.SUPPRESS)
    parser.add_argument("--authority-kind", choices=("signed", "local-dev"), default="signed", help=argparse.SUPPRESS)
    for field in BINDING:
        parser.add_argument(f"--{field}", required=True)
    args = vars(parser.parse_args())
    binding = {field: args[field.replace("-", "_")] for field in BINDING}
    try:
        fields = ("prior_checkpoint", "operation", "approval_sha256", "candidate_sha")
        if args["fence_transition_state"] is not None:
            if args["sync_capture"] or any(args[field] is None for field in fields):
                raise TransitionRefused("complete internal fence parameters required")
            publish_transition_fence(args["fence_transition_state"], args["checkpoint"], binding,
                                     args["manifest_sha256"], *(args[field] for field in fields),
                                     authority_kind=args["authority_kind"])
            print("NATIVE_TRANSITION_FENCE=PASS; services not switched")
            return
        if args["verify_transition_state"] is not None:
            if args["sync_capture"] or args["prior_checkpoint"] is not None or any(
                args[field] is None for field in fields[1:]
            ):
                raise TransitionRefused("complete internal fence readback parameters required")
            verify_transition_fence(args["verify_transition_state"], args["checkpoint"], binding,
                                    args["manifest_sha256"], *(args[field] for field in fields[1:]),
                                    authority_kind=args["authority_kind"])
            print("NATIVE_TRANSITION_FENCE_READBACK=PASS; no services switched")
            return
        if any(args[field] is not None for field in fields) or args["authority_kind"] != "signed":
            raise TransitionRefused("fence state is required")
        checkpoint_evidence(args["checkpoint"], binding, args["manifest_sha256"], sync=args["sync_capture"])
    except TransitionRefused as exc:
        parser.exit(1, f"ABORT: {exc}\n")
    print("CHECKPOINT_EVIDENCE=PASS; reviewed identity and all ten member checksums; no deployment authority")


if __name__ == "__main__":
    main()
