"""Read-only checkpoint binding for review; never grants deployment authority."""

import argparse
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import stat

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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--sync-capture", action="store_true", help="Sync verified installer capture before publication.")
    for field in BINDING:
        parser.add_argument(f"--{field}", required=True)
    args = vars(parser.parse_args())
    binding = {field: args[field.replace("-", "_")] for field in BINDING}
    try:
        checkpoint_evidence(args["checkpoint"], binding, args["manifest_sha256"], sync=args["sync_capture"])
    except TransitionRefused as exc:
        parser.exit(1, f"ABORT: {exc}\n")
    print("CHECKPOINT_EVIDENCE=PASS; reviewed identity and all ten member checksums; no deployment authority")


if __name__ == "__main__":
    main()
