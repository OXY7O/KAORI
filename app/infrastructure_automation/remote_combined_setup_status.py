"""Read-only, redacted installer record for the Technical Review modal.

The independently qualified installation owner publishes this public status.
It is recorded configuration, never current provider proof, authorization,
source selection, request admission, or a reason to rerun successful facts.
"""

from __future__ import annotations

import json
import os
import posixpath
import stat
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.security.authority_files import read_authority_file

SCHEMA = 'kaori.automation.combined_native_setup_status.v1'
READER = Path('/run/kaori/combined-native-setup-status')
WRITER = Path('/run/kaori/combined-native-setup-status-writer')
RELATIVE = 'combined-independent-witness/setup-status/'
FILE = 'status.json'
LIMIT = 4096
PURPOSE_LABELS = {
    'dns_resolution': 'DNS Resolution',
    'network_path_policy': 'Network Policy',
    'privileged_identity': 'Privilege Eligibility',
    'independent_clock_reference': 'Clock Reference',
}
FIELDS = {
    'schema',
    'scope',
    'intent_fingerprint',
    'package_fingerprint',
    'installation_fingerprint',
    'registry_fingerprint',
    'policy_generation',
    'registered',
    'unavailable',
    'issued_at',
    'expires_at',
    'execution_authorized',
    'mutation_authorized',
    'full_preflight_verified',
}


@dataclass(frozen=True, slots=True)
class NativeSetupPosture:
    state: str
    label: str
    tone: str
    message: str
    registered_count: int | None = None
    remaining: tuple[str, ...] = ()
    execution_authorized: bool = False
    full_preflight_verified: bool = False

    def presentation(self):
        return asdict(self)


def not_recorded():
    return NativeSetupPosture(
        'not_recorded',
        'Source Setup Not Verified',
        'attention',
        'Independent technical source setup has not been verified. The review alone cannot start Full Preflight.',
    )


def pre_access_setup_guidance():
    """Display-only sequence, not evidence of a missing or installed role."""
    return NativeSetupPosture(
        'pre_access_unverified',
        'Verify Installer Setup',
        'attention',
        'Verify technical custody and independent sources in the managed installer before renewing host access evidence.',
    )


def unqualified():
    return NativeSetupPosture(
        'unqualified',
        'Source Setup Needs Review',
        'attention',
        'The recorded setup is missing, changed, or expired. Check the current installation before Full Preflight.',
    )


def _utc(value):
    if type(value) is not str:
        raise ValueError
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise ValueError
    return parsed


def parse_setup_status(raw):
    """Validate complete bounded public record; no data here authorizes an action."""
    import re
    from uuid import UUID

    from scripts.devcontainer.portable_docker import PROJECT

    if type(raw) is not bytes or not 0 < len(raw) <= LIMIT:
        raise ValueError
    value = json.loads(raw)
    if (
        type(value) is not dict
        or set(value) != FIELDS
        or canonical_statement(value) != raw
        or value['schema'] != SCHEMA
    ):
        raise ValueError
    scope = value['scope']
    if (
        type(scope) is not dict
        or set(scope)
        != {'project', 'cluster', 'source', 'image', 'connection_id', 'source_review_fingerprint', 'ee_digest'}
        or type(scope['project']) is not str
        or PROJECT.fullmatch(scope['project']) is None
        or str(UUID(scope['cluster'])) != scope['cluster']
        or type(scope['source']) is not str
        or re.fullmatch(r'[0-9a-f]{40}', scope['source']) is None
        or any(
            type(scope[k]) is not str or re.fullmatch(r'sha256:[0-9a-f]{64}', scope[k]) is None
            for k in ('image', 'ee_digest')
        )
        or type(scope['connection_id']) is not int
        or not 0 < scope['connection_id'] <= 2147483647
        or not _digest(scope['source_review_fingerprint'])
        or any(
            not _digest(value[k])
            for k in ('intent_fingerprint', 'package_fingerprint', 'installation_fingerprint', 'registry_fingerprint')
        )
        or any(
            value[k] is not False for k in ('execution_authorized', 'mutation_authorized', 'full_preflight_verified')
        )
    ):
        raise ValueError
    registered, unavailable = value['registered'], value['unavailable']
    if (
        type(registered) is not list
        or type(unavailable) is not list
        or any(type(p) is not str or p not in PURPOSES for p in registered + unavailable)
        or registered != sorted(set(registered))
        or unavailable != sorted(set(unavailable))
        or set(registered) & set(unavailable)
        or set(registered) | set(unavailable) != set(PURPOSES)
        or ('dns_resolution' in registered and not _digest(value['policy_generation']))
        or ('dns_resolution' not in registered and value['policy_generation'] is not None)
    ):
        raise ValueError
    issued, expires = _utc(value['issued_at']), _utc(value['expires_at'])
    if not issued < expires <= issued + timedelta(hours=24):
        raise ValueError
    return value


def qualify_setup_status(raw, *, source, target, now):
    """Check exact current review context; return display metadata only."""
    try:
        value = parse_setup_status(raw)
        scope = value['scope']
        if (
            type(target) is not CombinedTechnicalContextSnapshot
            or target.execution_authorized is not False
            or target.mutation_authorized is not False
            or getattr(source, 'fingerprint', None) != scope['source_review_fingerprint']
            or getattr(source, 'revision', None) != target.source_revision
            or target.context.connection_id != scope['connection_id']
            or target.execution_environment_digest != scope['ee_digest']
            or target.context.fingerprint(target.targets) != target.context_fingerprint
            or (
                len(value['registered']) == len(PURPOSES)
                and target.context.dns_policy_ref != value['policy_generation']
            )
            or (
                target.context.dns_policy_ref is not None
                and target.context.dns_policy_ref != value['policy_generation']
            )
            or type(now) is not datetime
            or now.utcoffset() != timedelta(0)
            or not _utc(value['issued_at']) <= now < _utc(value['expires_at'])
        ):
            return unqualified()
        count = len(value['registered'])
        remaining = tuple(label for purpose, label in PURPOSE_LABELS.items() if purpose in value['unavailable'])
        if count == len(PURPOSES):
            return NativeSetupPosture(
                'recorded',
                'Source Setup Recorded',
                'info',
                'All four source registrations were recorded. KAORI rechecks them before Full Preflight.',
                count,
            )
        return NativeSetupPosture(
            'setup_required',
            'Source Setup Required',
            'attention',
            'Additional independent sources need installation setup before Full Preflight.',
            count,
            remaining,
        )
    except Exception:
        return unqualified()


def require_setup_mount(project, intent_fingerprint, *, role):
    """Require exact project-owned generation mount; no nested or writable reader."""
    from scripts.devcontainer.portable_docker import VOLUME, private_subpath

    if role not in ('reader', 'writer') or not _digest(intent_fingerprint):
        raise ValueError
    target = READER if role == 'reader' else WRITER
    suffix = '/volumes/' + VOLUME + '/_data/' + private_subpath(project, RELATIVE + intent_fingerprint)
    rows = [
        row
        for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
        if len(row := line.split()) > 8 and (row[4] == str(target) or row[4].startswith(str(target) + '/'))
    ]
    required, forbidden = ('ro', 'rw') if role == 'reader' else ('rw', 'ro')
    info = target.lstat()
    if (
        len(rows) != 1
        or rows[0][4] != str(target)
        or not rows[0][3].endswith(suffix)
        or posixpath.normpath(rows[0][3]) != rows[0][3]
        or required not in rows[0][5].split(',')
        or forbidden in rows[0][5].split(',')
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != 0
        or info.st_mode & 0o022
        or target.resolve(strict=True) != target
        or bool(os.statvfs(target).f_flag & os.ST_RDONLY) != (role == 'reader')
    ):
        raise ValueError
    return target


def read_stable_setup_status_raw():
    """Read the actual selected public status mirror, never an operational proof."""
    from app.infrastructure_automation import managed_native_setup_review as owner

    owner.READER.lstat()
    (owner.READER / FILE).lstat()
    raw = read_authority_file(owner.READER, FILE, max_bytes=LIMIT)
    value = parse_setup_status(raw)
    if (
        not owner._mount(value['scope']['project'])
        or value['scope']['source'] != owner._application_source()
        or read_authority_file(owner.READER, FILE, max_bytes=LIMIT) != raw
        or not owner._mount(value['scope']['project'])
    ):
        raise ValueError
    return raw


def read_current_setup_record():
    """Use the stable managed mailbox when installed, otherwise the exact legacy generation."""
    from app.infrastructure_automation import managed_native_setup_review as owner

    if os.path.lexists(owner.READER):
        return read_stable_setup_status_raw()
    READER.lstat()
    raw = read_authority_file(READER, FILE, max_bytes=LIMIT)
    value = parse_setup_status(raw)
    mount = require_setup_mount(value['scope']['project'], value['intent_fingerprint'], role='reader')
    if os.listdir(mount) != [FILE] or read_authority_file(mount, FILE, max_bytes=LIMIT) != raw:
        raise ValueError
    require_setup_mount(value['scope']['project'], value['intent_fingerprint'], role='reader')
    return raw


def read_native_setup_status(*, source, target, now):
    """Read fixed independently installed public status; never contact providers."""
    try:
        return qualify_setup_status(read_current_setup_record(), source=source, target=target, now=now)
    except FileNotFoundError:
        return not_recorded()
    except Exception:
        return unqualified()
