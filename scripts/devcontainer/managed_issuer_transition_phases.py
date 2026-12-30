"""Protected installer orchestration: issuer activation and SSH rebind are separate.

Both commands are finite, independent, and once-only. The SSH budget covers
installer requalification and immutable readback, not any proof/attempt TTL.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def activate_issuer_only(root: Path, *, run=subprocess.run) -> None:
    run(
        [
            sys.executable,
            '-I',
            '-B',
            str(root / 'scripts/devcontainer/managed_issuer_installer.py'),
            '--activate-issuer-only',
        ],
        cwd=root,
        check=True,
        timeout=180,
    )


def rebind_existing_ssh(root: Path, *, run=subprocess.run) -> None:
    """Ensure previously installed SSH custody is reconciled, without native recovery."""
    run(
        [
            sys.executable,
            '-I',
            '-B',
            str(root / 'scripts/devcontainer/managed_ssh_evidence_deployment.py'),
            '--rebind-if-present',
        ],
        cwd=root,
        check=True,
        timeout=600,
    )
