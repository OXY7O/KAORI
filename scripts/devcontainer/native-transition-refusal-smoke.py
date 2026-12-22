"""Exercise the real local upgrade guard in a synthetic Git tree and HOME."""

import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "kaori-dev-fresh-upgrade-qa"
REFUSAL = "native upgrade changes deployment or startup authority; separate admission required"


def check_exact_portable_source_contract():
    installed = "1e4157df21d690cda219b921b8f5b3319ec2db05"
    candidate = "79dd969dbe47edd71a699e1f6392c940ad4c5f30"
    command = ["bash", "scripts/devcontainer/native-transition-check.sh", "--source-contract"]
    reviewed_auth = "3dd3c2aa050ed4dc9f6bcacf285805dd4fec117e"
    reviewed_observer = "d6aa1f9ef66a2825469c7ef8b5fa5ec73f5c9fb9"
    for old, new, valid in ((installed, candidate, True), (installed, reviewed_auth, True),
                            (installed, reviewed_observer, True), (candidate, installed, False),
                            (installed, "0" * 40, False)):
        check = subprocess.run(
            [*command, old, new], cwd=ROOT, capture_output=True, text=True, timeout=15, check=False,
        )
        if valid:
            assert check.returncode == 0, check.stderr
            assert "PORTABLE_TRANSITION_SOURCE_CONTRACT=PASS" in check.stdout
            assert "PORTABLE_TRANSITION_ACTIVATION_AUTHORIZED=false" in check.stdout
            assert "PORTABLE_TRANSITION_MIGRATION_PHASE_PRESENT=true" in check.stdout
        else:
            assert check.returncode != 0
            assert "PORTABLE_TRANSITION_SOURCE_CONTRACT=PASS" not in check.stdout
    print("PASS: exact portable source contract, reverse and unreviewed candidate refused")


def main():
    with TemporaryDirectory(prefix="kaori-transition-qa-") as directory:
        fixture = Path(directory).resolve()
        checkout = fixture / "checkout"
        checkout.mkdir()
        home = fixture / "home"
        state = home / ".kaori-dev" / "fresh" / PROJECT
        state.mkdir(parents=True, mode=0o700)
        wrappers = fixture / "bin"
        wrappers.mkdir()
        docker = wrappers / "docker"
        docker.write_text('#!/bin/sh\necho "unexpected Docker call" > "$HOME/docker-called"\nexit 99\n')
        docker.chmod(0o700)
        env = {"HOME": str(home), "PATH": f"{wrappers}:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"}

        def git(*args):
            return subprocess.check_output(
                ["git", "-c", "user.name=KAORI Test", "-c", "user.email=qa@example.invalid", *args],
                cwd=checkout,
                env=env,
                text=True,
                timeout=15,
            ).strip()

        for name in ("lifecycle.sh", "fresh-common.sh", "cli-presentation.sh", "local-recovery-bootstrap.sh"):
            relative = Path("scripts/devcontainer") / name
            destination = checkout / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)

        git("init", "-q")
        git("add", ".")
        git("commit", "-qm", "Synthetic installed source")
        original = git("rev-parse", "HEAD")
        for key, value in {
            "checkout": str(checkout),
            "install-mode": "native",
            "web-port": "5564",
            "installed-source": original,
            "cluster-id": "00000000-0000-4000-8000-000000000000",
        }.items():
            file = state / key
            file.write_text(value + "\n")
            file.chmod(0o600)

        (checkout / "Dockerfile").write_text("# Synthetic deployment change, never built\n")
        git("add", "Dockerfile")
        git("commit", "-qm", "Synthetic deployment candidate")
        candidate = git("rev-parse", "HEAD")
        git("switch", "--quiet", "--detach", original)
        before = {p.name: p.read_bytes() for p in state.iterdir()}
        command = shlex.join(["bash", "scripts/devcontainer/lifecycle.sh", "upgrade", PROJECT, candidate])
        result = subprocess.run(
            ["script", "-q", "-e", "-c", command, "/dev/null"],
            cwd=checkout,
            env=env,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 1 and REFUSAL in result.stdout, result.stdout
        assert not (home / "docker-called").exists()
        assert git("rev-parse", "HEAD") == original
        assert {p.name: p.read_bytes() for p in state.iterdir() if p.name != "lifecycle.lock"} == before
        print("PASS: real installer rejected deployment delta before Docker, checkout, or recovery receipt changes")


if __name__ == "__main__":
    main()
    if sys.argv[1:] == ["--exact-portable-source"]:
        check_exact_portable_source_contract()
