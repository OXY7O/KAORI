"""Deployment approval for one local web-workspace switch, not publisher enrollment."""

from __future__ import annotations

import hmac
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

_SCHEMA = 'kaori.inventory.publisher.workspace_switch.v1'
_ACTION = 'switch_publisher_workspace'
_LIFETIME = timedelta(minutes=5)
_PIN_DIR = Path('/run/kaori/issuer-authority')


@dataclass(frozen=True, slots=True)
class WorkspaceTransition:
    target: str
    cluster: str
    installed_source: str
    candidate_source: str
    original_image: str
    candidate_image: str


def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _unique(pairs: list) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate workspace decision field.')
        result[key] = value
    return result


def _identity(current: WorkspaceTransition) -> dict:
    if (
        type(current) is not WorkspaceTransition
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', current.target) is None
        or str(UUID(current.cluster)) != current.cluster
        or any(re.fullmatch(r'[a-f0-9]{40}', sha) is None for sha in (current.installed_source, current.candidate_source))
        or any(re.fullmatch(r'sha256:[a-f0-9]{64}', img) is None for img in (current.original_image, current.candidate_image))
        or current.installed_source == current.candidate_source
        or current.original_image == current.candidate_image
    ):
        raise ValueError('Exact original and candidate workspace identities are required.')
    return {
        'schema': _SCHEMA, 'action': _ACTION, **asdict(current),
        'enrollment_authorized': False, 'publication_authorized': False, 'execution_authorized': False,
    }


def _utc(value: object) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('A canonical UTC time is required.')
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise ValueError('A canonical UTC time is required.')
    return parsed


def review_workspace_decision(current: WorkspaceTransition, *, confirm, sign, clock) -> bytes:
    """Make an expiring packet only after the custodian confirms the displayed scope."""
    identity = _identity(current)
    opened = clock()
    if opened.utcoffset() != timedelta(0):
        raise ValueError('UTC clock required.')
    phrase = 'APPROVE WORKSPACE ' + sha256(_canonical(identity)).hexdigest()[:16]
    summary = '\n'.join((
        'Local web workspace switch only. This does not enroll a publisher, publish inventory, or run Kubespray.',
        f'Target: {current.target}; OpenBao cluster: {current.cluster}',
        f'Installed source: {current.installed_source}; candidate source: {current.candidate_source}',
        f'Original workspace: {current.original_image}; candidate workspace: {current.candidate_image}',
    ))
    answer = confirm(summary, phrase)
    if type(answer) is not str or not hmac.compare_digest(answer.encode('utf-8'), phrase.encode('ascii')):
        raise ValueError('Workspace switch was not approved.')
    issued = clock()
    if issued.utcoffset() != timedelta(0) or not opened <= issued < opened + _LIFETIME:
        raise ValueError('Workspace review expired before signing.')
    statement = {**identity, 'issued_at': issued.isoformat(), 'expires_at': (issued + _LIFETIME).isoformat()}
    signature = sign(_canonical(statement))
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError('Deployment signing did not return a signature.')
    return _canonical({**statement, 'signature': signature.hex()})


def verify_workspace_decision(
    raw: bytes, *, current: WorkspaceTransition, verification_key: Ed25519PublicKey, now: datetime,
) -> WorkspaceTransition:
    """Verify only the exact live target; no file changes or deployment operations."""
    from app.common.credential_version_proof import verify_statement

    try:
        if type(raw) is not bytes or not 0 < len(raw) <= 4096 or not raw.isascii() or now.utcoffset() != timedelta(0):
            raise ValueError()
        packet = json.loads(raw, object_pairs_hook=_unique)
        identity = _identity(current)
        if type(packet) is not dict or set(packet) != {*identity, 'issued_at', 'expires_at', 'signature'}:
            raise ValueError()
        if any(type(packet[name]) is not type(value) or packet[name] != value for name, value in identity.items()):
            raise ValueError()
        signature = packet['signature']
        if type(signature) is not str or re.fullmatch(r'[a-f0-9]{128}', signature) is None or _canonical(packet) != raw:
            raise ValueError()
        issued, expiry = _utc(packet['issued_at']), _utc(packet['expires_at'])
        statement = _canonical({name: value for name, value in packet.items() if name != 'signature'})
        if not issued <= now < expiry <= issued + _LIFETIME or not verify_statement(
            statement, issued_at=issued, expires_at=expiry, signature=bytes.fromhex(signature),
            verification_key=verification_key, now=now,
        ):
            raise ValueError()
        return current
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
        raise ValueError('No current signed decision for this exact local workspace switch.') from None


def verify_pinned_workspace_decision(raw: bytes, *, current: WorkspaceTransition, now: datetime) -> WorkspaceTransition:
    """Use the pre-provisioned read-only deployment pin, never a key from the packet."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    from app.security.authority_files import read_authority_file

    pin = read_authority_file(_PIN_DIR, 'root.pub', max_bytes=65)
    if pin is None or re.fullmatch(rb'[a-f0-9]{64}\n?', pin) is None:
        raise ValueError('Deployment verification pin is unavailable.')
    verification_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pin.decode('ascii')))
    return verify_workspace_decision(raw, current=current, verification_key=verification_key, now=now)


def verify_pinned_workspace_decision_cli() -> None:
    """Verify bounded signed input against installer-supplied live identifiers."""
    import argparse
    import os
    import sys
    from datetime import UTC

    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('target', 'cluster', 'installed-source', 'candidate-source', 'original-image', 'candidate-image'):
        parser.add_argument('--' + flag, required=True)
    arguments = parser.parse_args()
    if os.geteuid() != 1000:
        raise SystemExit('Publisher workspace decision requires the local workspace identity.')
    raw = sys.stdin.buffer.read(4097)
    try:
        verify_pinned_workspace_decision(raw, current=WorkspaceTransition(**vars(arguments)), now=datetime.now(UTC))
    except (OSError, ValueError):
        raise SystemExit('Publisher workspace decision was not approved for the current installation.') from None
    sys.stdout.buffer.write(raw)


def authorize_and_stage_workspace_decision(
    *, target: str, candidate_source: str, candidate_image: str, collect, confirm, sign, stage, clock,
) -> None:
    """Sign the manifest from the installer, then stage it through the installer."""
    manifest = collect()
    if type(manifest) is not dict or set(manifest) != set(WorkspaceTransition.__dataclass_fields__):
        raise ValueError('An exact installer workspace manifest is required.')
    current = WorkspaceTransition(**manifest)
    if (current.target, current.candidate_source, current.candidate_image) != (target, candidate_source, candidate_image):
        raise ValueError('Installer workspace manifest does not match the requested target and candidate.')
    packet = review_workspace_decision(current, confirm=confirm, sign=sign, clock=clock)
    if stage(packet).returncode != 0:
        raise ValueError('Installer rejected the decision; the workspace was not switched.')


def approve_local_workspace() -> None:
    import argparse
    import runpy
    import subprocess
    import sys
    from datetime import UTC

    from scripts.devcontainer.inventory_publisher_deployment_review import _sign_existing

    parser = argparse.ArgumentParser(description='Approve and stage a local workspace switch without restarting it.')
    parser.add_argument('--approve-local', metavar='IMAGE_ID', required=True)
    candidate = parser.parse_args().approve_local
    root = Path(__file__).resolve().parents[2]
    try:
        if not sys.platform.startswith('linux') or not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
            raise ValueError('Use a private Linux or WSL terminal.')
        if re.fullmatch(r'sha256:[a-f0-9]{64}', candidate) is None:
            raise ValueError('Supply the exact candidate image ID.')
        host = runpy.run_path(str(root / '.devcontainer/initialize-portable.py'))
        context, socket_source, identity, source = host['preflight']()
        volume = host['docker'](context, ['volume', 'inspect', '--format', '{{index .Labels "io.kaori.role"}}',
                                         host['STATE_VOLUME']], capture_output=True, text=True)
        if volume.returncode or volume.stdout.strip() != host['VOLUME_LABEL'].split('=', 1)[1]:
            raise ValueError('Existing local installer state is required.')
        operator = host['prepare_operator'](context, source)
        target = 'kaori-dev-fresh-vscode-' + identity[:16]
        custody = Path.home() / '.kaori-deployment-signers' / identity

        def command(action: str) -> list[str]:
            return host['operator_args'](socket_source, identity, operator, action, workspace_image=candidate)

        def collect() -> dict:
            result = host['docker'](context, command('publisher-web-review-decision'), stdout=subprocess.PIPE, text=True)
            if result.returncode or len(result.stdout) > 512:
                raise ValueError('Installer could not qualify the exact running workspace.')
            values = result.stdout.strip().split(' ')
            if len(values) != 6 or not all(values) or '\n' in result.stdout.strip():
                raise ValueError('Installer returned an invalid workspace manifest.')
            return dict(zip(WorkspaceTransition.__dataclass_fields__, values, strict=True))

        def confirm(summary: str, phrase: str) -> str:
            with open('/dev/tty', encoding='utf-8') as reader, open('/dev/tty', 'w', encoding='utf-8') as writer:
                writer.write(summary + '\nType ' + phrase + ' to stage approval, or Enter to cancel: ')
                writer.flush()
                return reader.readline(128).strip()

        authorize_and_stage_workspace_decision(
            target=target, candidate_source=source, candidate_image=candidate,
            collect=collect, confirm=confirm, sign=lambda statement: _sign_existing(statement, custody, host),
            stage=lambda packet: host['docker'](context, command('publisher-web-stage-decision'), input=packet),
            clock=lambda: datetime.now(UTC),
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        message = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else 'Private installer approval failed.'
        raise SystemExit(f'{message} No workspace switch was performed.') from None


if __name__ == '__main__':
    import sys

    if '--approve-local' in sys.argv[1:]:
        approve_local_workspace()
    else:
        verify_pinned_workspace_decision_cli()
