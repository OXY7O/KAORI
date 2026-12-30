"""Disposable signed owner receipt, exact mount/refusal checks. Synthetic only."""

import re
import sys
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import managed_technical_custody_approval as approval
from scripts.devcontainer.managed_technical_custody_once import ManagedCustodyIntent
from scripts.devcontainer.technical_custody_public import TECHNICAL_PURPOSES
from tests.integrations.combined_native_installation_delivery_fixture_4800 import _NOW, _SCOPE

INTENT = ManagedCustodyIntent(
    _SCOPE, '1' * 64, '3' * 64, TECHNICAL_PURPOSES, _NOW, _NOW + timedelta(minutes=15), '2' * 64
)


def prepare():
    root = Path('/fixture')
    key = Ed25519PrivateKey.generate()
    payload = {
        'schema': approval.SCHEMA,
        'scope': asdict(_SCOPE),
        'intent_fingerprint': INTENT.fingerprint,
        'prior_fingerprint': INTENT.prior_fingerprint,
        'purposes': list(INTENT.purposes),
        'operation': 'prepare_technical_custody',
        'decision': 'approve',
        'issued_at': INTENT.issued_at.isoformat(),
        'expires_at': INTENT.expires_at.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
        'provider_registration_authorized': False,
    }
    folder = root / approval._subpath(INTENT)
    folder.mkdir(parents=True, mode=0o755)
    raw = canonical_statement({'payload': payload, 'signature': key.sign(canonical_statement(payload)).hex()})
    (folder / approval.FILE).write_bytes(raw)
    (folder / approval.FILE).chmod(0o444)
    catalog = root / 'catalog'
    catalog.mkdir()
    (catalog / 'owner.pub').write_bytes(key.public_key().public_bytes_raw())
    (catalog / 'owner.pub').chmod(0o444)
    foreign = root / 'foreign'
    foreign.mkdir()
    (foreign / approval.FILE).write_bytes(raw)
    (foreign / approval.FILE).chmod(0o444)
    print(approval.managed_custody_approval_mount(INTENT))


def check(mode):
    trusted_key = Path('/fixture/owner.pub').read_bytes()
    read = approval.bind_managed_custody_approval_reader(
        intent=INTENT,
        read_scope=lambda: _SCOPE,
        read_owner_key=lambda: trusted_key,
        clock=lambda: _NOW + timedelta(seconds=1),
    )
    if mode == 'read':
        assert read() == INTENT.fingerprint
        print('MANAGED_CUSTODY_APPROVAL_MOUNT=PASS; synthetic owner only')
    elif mode == 'refuse':
        try:
            read()
        except AutomationPilotDenied:
            print('MANAGED_CUSTODY_APPROVAL_MOUNT_REFUSAL=PASS')
        else:
            raise RuntimeError('Foreign or writable approval mount accepted')
    else:
        raise RuntimeError('Unknown fixture operation')


if __name__ == '__main__':
    if len(sys.argv) != 3 or re.fullmatch(r'kaori-custody-approval-fixture-[0-9a-f]{12}', sys.argv[2]) is None:
        raise SystemExit('Disposable fixture only')
    approval.VOLUME = sys.argv[2]
    if sys.argv[1] == 'prepare':
        prepare()
    else:
        check(sys.argv[1])
