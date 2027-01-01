"""Development-only installer transition for an already qualified managed issuer.

Prepare from the exact approved descendant while the previous checkout is
still active, then activate after the separately approved checkout switch.
No native recovery, key rotation, new grants, possession or execution.
"""

from __future__ import annotations

import argparse
import os
import re
import runpy
import subprocess
import sys
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path

# The preparation adapter is streamed from the approved Git object because
# the live workspace must remain at the previous source until quiesced.
ROOT = Path.cwd().resolve() if __file__ == '<stdin>' else Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer.managed_issuer_host_controller import (  # noqa: E402
    InstallPermit,
    controller_activation_ready,
    install_controller_permit,
    read_controller_permit,
    read_existing_host_pin,
    sign_with_existing_host_key,
    verify_install_permit,
)
from scripts.devcontainer.managed_issuer_host_service import HostService  # noqa: E402
from scripts.devcontainer.managed_issuer_protocol import canonical_statement  # noqa: E402


def refuse():
    return ValueError('Managed issuer source transition refused; preserve existing authority. No automatic retry.')


def verify_rebind(previous: InstallPermit, target: InstallPermit, *, now: datetime) -> None:
    """Only source and source-bearing job image may differ; never renew authority."""
    if (
        not previous.issued_at <= now < previous.expires_at
        or not target.issued_at <= now < target.expires_at
        or previous.source_sha == target.source_sha
        or previous.job_image == target.job_image
        or replace(previous, source_sha=target.source_sha, job_image=target.job_image, evidence_ref=target.evidence_ref)
        != target
    ):
        raise refuse()


def prepare_rebind(
    *,
    directory,
    previous,
    pin,
    project,
    target_source,
    target_image,
    now,
    qualify,
    idle,
    running,
    sign,
    stop,
    stopped,
    report,
) -> InstallPermit:
    """Prepare immutable signed permit with no new authority and quiesce old service."""
    if (
        project != previous.project
        or not re.fullmatch(r'[a-f0-9]{40}', target_source)
        or not re.fullmatch(r'sha256:[a-f0-9]{64}', target_image)
        or target_source == previous.source_sha
        or (directory / f'managed-issuer-{target_source}.json').exists()
        or (directory / f'managed-issuer-{target_source}.json').is_symlink()
        or target_image == previous.job_image
        or not previous.issued_at <= now < previous.expires_at
        or read_existing_host_pin(directory) != pin
        or read_controller_permit(directory, project=project, source=previous.source_sha, now=now) != previous
        or not controller_activation_ready(directory, previous)
        or not running()
        or qualify() != 'QUALIFIED'
        or not idle()
    ):
        raise refuse()
    payload = asdict(previous)
    del payload['evidence_ref']
    payload.update(
        {
            'schema': 'kaori.issuer.managed_controller.v1',
            'purpose': 'publish-issuer-evidence',
            'source_sha': target_source,
            'job_image': target_image,
            'issued_at': previous.issued_at.isoformat(),
            'expires_at': previous.expires_at.isoformat(),
        }
    )
    raw = canonical_statement({'payload': payload, 'signature': sign(canonical_statement(payload)).hex()})
    target = verify_install_permit(raw, pin, project=project, source=target_source, now=now)
    verify_rebind(previous, target, now=now)
    if controller_activation_ready(directory, target):
        raise refuse()
    install_controller_permit(directory, raw, project=project, source=target_source, now=now)
    if not running() or not idle():
        raise refuse()
    stop()
    if not stopped():
        raise refuse()
    # A fresh unavailable heartbeat keeps browser requests closed rather than
    # exposing the former manual token form. A concurrent draft refuses switch.
    report('ATTENTION_REQUIRED')
    if not idle() or not stopped():
        raise refuse()
    return target


def activate_rebind(*, directory, previous, target, now, stopped, qualify, idle, activate):
    """Activate only an already prepared, current source-bound permit."""
    verify_rebind(previous, target, now=now)
    if (
        read_controller_permit(directory, project=previous.project, source=previous.source_sha, now=now) != previous
        or read_controller_permit(directory, project=target.project, source=target.source_sha, now=now) != target
        or not controller_activation_ready(directory, previous)
        or controller_activation_ready(directory, target)
        or not stopped()
        or qualify() != 'QUALIFIED'
        or not idle()
        or not stopped()
    ):
        raise refuse()
    activate()


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, text=True, timeout=20).strip()


def systemctl(*args):
    return subprocess.run(
        ['systemctl', '--user', *args],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=30,
    )


def status(unit):
    result = systemctl('show', unit, '-p', 'ActiveState', '--value')
    if result.returncode:
        raise refuse()
    return result.stdout.decode('ascii').strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'activate'))
    parser.add_argument('--approved-previous', required=True)
    parser.add_argument('--approved-source', required=True)
    parser.add_argument('--approved-project', required=True)
    args = parser.parse_args()
    try:
        if (
            os.name != 'posix'
            or os.getuid() != 1000
            or (
                not all(
                    re.fullmatch(r'[a-f0-9]{40}', source) for source in (args.approved_previous, args.approved_source)
                )
                or args.approved_previous == args.approved_source
            )
        ):
            raise refuse()
        portable = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
        context, _, identity, source = portable['preflight']()
        project = 'kaori-dev-fresh-vscode-' + identity[:16]
        if (
            project != args.approved_project
            or source != (args.approved_previous if args.phase == 'prepare' else args.approved_source)
            or git('status', '--porcelain', '--untracked-files=no')
            or git('symbolic-ref', '--short', 'HEAD') != 'kaori/review/staging-uat'
            or git('rev-parse', 'refs/remotes/origin/kaori/review/staging-uat') != args.approved_source
        ):
            raise refuse()
        subprocess.run(
            ['git', 'merge-base', '--is-ancestor', args.approved_previous, args.approved_source],
            cwd=ROOT,
            check=True,
            timeout=15,
        )
        directory = Path.home() / '.kaori-deployment-signers' / identity
        previous = read_controller_permit(
            directory, project=project, source=args.approved_previous, now=datetime.now(UTC)
        )
        pin = read_existing_host_pin(directory)
        unit = 'kaori-managed-issuer-' + identity[:16] + '.service'
        service = HostService() if args.phase == 'prepare' else None
        if args.phase == 'prepare':
            if service.permit != previous or not controller_activation_ready(directory, previous):
                raise refuse()
            image = portable['prepare_publisher_tooling_image'](context, args.approved_source)
            portable['prepare_existing_operator'](context, args.approved_source)

            def stop():
                if systemctl('stop', unit).returncode:
                    raise refuse()

            prepare_rebind(
                directory=directory,
                previous=previous,
                pin=pin,
                project=project,
                target_source=args.approved_source,
                target_image=image,
                now=datetime.now(UTC),
                qualify=service.qualify,
                idle=service.prepared_idle,
                running=lambda: status(unit) == 'active',
                sign=lambda statement: sign_with_existing_host_key(directory, statement, pin),
                stop=stop,
                stopped=lambda: status(unit) == 'inactive',
                report=service.report_status,
            )
            print('MANAGED_ISSUER_SOURCE_PREPARATION=PASS; controller quiesced; no recovery or request.')
        else:
            target = read_controller_permit(
                directory, project=project, source=args.approved_source, now=datetime.now(UTC)
            )
            service = HostService()
            if service.permit != target:
                raise refuse()

            from scripts.devcontainer.managed_issuer_transition_phases import activate_issuer_only, rebind_existing_ssh

            def activate():
                activate_issuer_only(ROOT)

            activate_rebind(
                directory=directory,
                previous=previous,
                target=target,
                now=datetime.now(UTC),
                stopped=lambda: status(unit) == 'inactive',
                qualify=service.qualify,
                idle=service.prepared_idle,
                activate=activate,
            )
            if (
                status(unit) != 'active'
                or not controller_activation_ready(directory, target)
                or service.qualify() != 'QUALIFIED'
            ):
                raise refuse()
            print('MANAGED_ISSUER_SOURCE_REBIND=PASS; existing authority and expiry preserved.', flush=True)
            try:
                rebind_existing_ssh(ROOT)
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
                print(
                    'MANAGED_SSH_SOURCE_REBIND=REFUSED; issuer active; preserve prepared custody; no automatic retry.',
                    file=sys.stderr,
                    flush=True,
                )
                return 1
            # The source-bound operator is independent of issuer/SSH custody.
            # Prepare it automatically after the existing services are healthy;
            # a failure holds public review without undoing the rebind.
            try:
                portable['prepare_existing_operator'](context, args.approved_source)
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, KeyError):
                print(
                    'MANAGED_NATIVE_REVIEW_OPERATOR=REFUSED; issuer and SSH rebind preserved.',
                    file=sys.stderr,
                    flush=True,
                )
                return 1
            print('MANAGED_NATIVE_REVIEW_OPERATOR=PASS; exact source ready; no review issued.', flush=True)
        return 0
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError, KeyError):
        print('MANAGED_ISSUER_SOURCE_REBIND=REFUSED; preserve target; no automatic retry.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
