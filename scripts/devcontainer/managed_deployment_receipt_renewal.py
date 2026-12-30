"""Development-only renewal of one independently approved expired deployment receipt.

The active source-bound installer permit qualifies the installed runtime only.
It is not a setup decision or native signing authority. Historical receipts are
used solely to bind immutable identity; the new receipt needs a fresh committed
checker decision and two exact native public observations. The deployment key
never leaves host custody. No generic sign, credential, or execution API.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import runpy
import stat
import subprocess
import sys
import time
from contextlib import redirect_stdout
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

_ENTRY = globals().get('__file__', '<string>')
ROOT = Path.cwd().resolve() if _ENTRY in ('<stdin>', '<string>') else Path(_ENTRY).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.devcontainer.managed_issuer_protocol import canonical_statement  # noqa: E402

_SCHEMA = 'kaori.secrets.issuer_deployment.v1'
_BASIS = 'kaori.issuer.deployment_renewal_basis.v1'
_PACKET = 'kaori.issuer.deployment_receipt_renewal.v1'
_RESULT = 'kaori.issuer.deployment_receipt_renewal_result.v1'
_PATH = 'scripts/devcontainer/managed_deployment_receipt_renewal.py'
_LIMIT = 65536
_FRESH = timedelta(seconds=30)
_INSTALL_WINDOW = timedelta(seconds=90)
_TIMES = {'issued_at', 'expires_at'}
_CONTEXT = {
    'project',
    'source_sha',
    'connection_id',
    'issuer_instance_id',
    'deployment_ref',
    'cluster_id',
    'key_version',
    'key_sha256',
    'source_owner_id',
    'checker_id',
    'pin',
    'permit_issued_at',
    'permit_expires_at',
}


_STAGES = frozenset(
    ('binding', 'prepare', 'claim', 'native-read', 'review-current', 'host-sign', 'install', 'readback')
)


class ReceiptRenewalRefused(ValueError):
    def __init__(self, stage):
        self.stage = stage if stage in _STAGES else 'binding'
        super().__init__('Managed deployment receipt renewal refused; preserve evidence.')


def _guard(stage, function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ReceiptRenewalRefused:
        raise
    except Exception:
        raise ReceiptRenewalRefused(stage) from None


def _deny():
    return ValueError('Managed deployment receipt renewal refused; preserve evidence.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _positive(value):
    return type(value) is int and 0 < value <= 2147483647


def _time(value):
    if type(value) is not str:
        raise _deny()
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _validate_context(context, now):
    if (
        type(context) is not dict
        or set(context) != _CONTEXT
        or type(context['project']) is not str
        or re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', context['project']) is None
        or not _hex(context['source_sha'], 40)
        or not all(
            _positive(context[k]) for k in ('connection_id', 'issuer_instance_id', 'source_owner_id', 'checker_id')
        )
        or context['source_owner_id'] == context['checker_id']
        or not all(_hex(context[k]) for k in ('deployment_ref', 'key_sha256', 'pin'))
        or type(context['key_version']) is not int
        or context['key_version'] != 1
        or type(context['cluster_id']) is not str
        or str(UUID(context['cluster_id'])) != context['cluster_id']
        or now.utcoffset() != timedelta(0)
        or not _time(context['permit_issued_at']) <= now < _time(context['permit_expires_at'])
        or _time(context['permit_expires_at']) - _time(context['permit_issued_at']) > timedelta(days=30)
        or sha256(bytes.fromhex(context['pin'])).hexdigest() == context['key_sha256']
    ):
        raise _deny()


def _identity(context):
    return {
        'schema': _SCHEMA,
        'state': 'active',
        'scope': {
            'instance_id': context['issuer_instance_id'],
            'provider_key': 'openbao',
            'provider_namespace': '',
            'mount': 'kaori-automation',
            'deployment_ref': context['deployment_ref'],
        },
        'transit': {
            'provider_key': 'openbao',
            'endpoint': 'https://secret-store:8200',
            'cluster_id': context['cluster_id'],
            'namespace': '',
            'transit_mount': 'kaori-x300-issuer',
            'key_name': 'kubespray-issuer',
            'key_version': 1,
            'key_sha256': context['key_sha256'],
        },
        'key_sha256': context['key_sha256'],
        'source_owner_id': context['source_owner_id'],
        'checker_id': context['checker_id'],
    }


def _payload_identity(payload, context):
    expected = _identity(context)
    if (
        type(payload) is not dict
        or set(payload) != set(expected) | _TIMES
        or canonical_statement({k: payload[k] for k in expected}) != canonical_statement(expected)
        or not timedelta(0) < _time(payload['expires_at']) - _time(payload['issued_at']) <= timedelta(hours=24)
    ):
        raise _deny()


def historical_payload(raw, context, *, now):
    """Authenticate old signed bytes only; return None for a still-current receipt."""
    from app.access.scope_policy import CredentialIssuerScope
    from app.secrets_pki.issuer_authority import _deployment_fields, inspect_signed_authority

    _validate_context(context, now)
    if type(raw) is not bytes or not 0 < len(raw) <= 16384:
        raise _deny()
    envelope = json.loads(raw)
    if type(envelope) is not dict or canonical_statement(envelope) != raw:
        raise _deny()
    old = envelope.get('payload')
    _payload_identity(old, context)
    issued = _time(old['issued_at'])
    if issued > now:
        raise _deny()
    result = inspect_signed_authority(raw, context['pin'].encode('ascii'), schema=_SCHEMA, now=issued)
    if result is None or result[0] != old or _deployment_fields(old, CredentialIssuerScope(**old['scope'])) is None:
        raise _deny()
    return old if result[2] <= now else None


def validate_basis(basis, context, *, now):
    _validate_context(context, now)
    if (
        type(basis) is not dict
        or set(basis) != {'schema', 'old_digest', 'old_payload', 'review_id', 'review_expires_at'}
        or basis['schema'] != _BASIS
        or not _hex(basis['old_digest'])
        or not _positive(basis['review_id'])
        or not now < _time(basis['review_expires_at']) <= now + timedelta(hours=24)
    ):
        raise _deny()
    _payload_identity(basis['old_payload'], context)
    if _time(basis['old_payload']['expires_at']) > now:
        raise _deny()
    return basis


def validate_receipt(receipt, basis, context, *, now):
    validate_basis(basis, context, now=now)
    _payload_identity(receipt, context)
    issued, expires = _time(receipt['issued_at']), _time(receipt['expires_at'])
    if (
        not _time(basis['old_payload']['expires_at']) <= issued <= now < expires
        or now - issued > _INSTALL_WINDOW
        or expires
        != min(_time(basis['review_expires_at']), issued + timedelta(hours=24), _time(context['permit_expires_at']))
    ):
        raise _deny()
    return receipt


def make_receipt(basis, context, observations, *, now):
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerObservation

    validate_basis(basis, context, now=now)
    if not isinstance(observations, (list, tuple)) or len(observations) != 2:
        raise _deny()
    for observed in observations:
        if (
            type(observed) is not TransitIssuerObservation
            or canonical_statement(asdict(observed.binding)) != canonical_statement(_identity(context)['transit'])
            or not _hex(observed.public_key_hex)
            or sha256(bytes.fromhex(observed.public_key_hex)).hexdigest() != context['key_sha256']
            or not timedelta(0) <= now - observed.observed_at <= _FRESH
        ):
            raise _deny()
    if observations[0].public_key_hex != observations[1].public_key_hex:
        raise _deny()
    expires = min(_time(basis['review_expires_at']), now + timedelta(hours=24), _time(context['permit_expires_at']))
    result = {**_identity(context), 'issued_at': now.isoformat(), 'expires_at': expires.isoformat()}
    return validate_receipt(result, basis, context, now=now)


def claim_receipt_attempt(directory, basis, context, *, now):
    """One approval event per deployment across source upgrades, even after a crash."""
    validate_basis(basis, context, now=now)
    ref = sha256(
        canonical_statement(
            {
                'deployment_ref': context['deployment_ref'],
                'review_id': basis['review_id'],
            }
        )
    ).hexdigest()
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise _deny()
            attempt = os.open(ref + '.attempt', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(attempt, 'wb') as stream:
                stream.write(
                    canonical_statement(
                        {
                            'schema': 'kaori.issuer.deployment_renewal_attempt.v1',
                            'basis_sha256': sha256(canonical_statement(basis)).hexdigest(),
                            'claimed_at': now.isoformat(),
                        }
                    )
                )
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        raise _deny() from None


def renew_receipt_once(*, context, basis, directory, current, observe, verify, sign, locked_publish, clock):
    """The host claims before observations/signature and never retries an uncertain result."""
    validate_basis(basis, context, now=clock())
    basis_raw = canonical_statement(basis)
    basis = json.loads(basis_raw)
    _guard('binding', current)
    _guard('claim', claim_receipt_attempt, directory, basis, context, now=clock())
    _guard('binding', current)
    proposed = validate_receipt(_guard('native-read', observe, json.loads(basis_raw)), basis, context, now=clock())
    raw = canonical_statement(proposed)
    # Pass independent copies to adapters; nothing mutable can change the signed bytes.
    _guard('binding', current)
    _guard('review-current', verify, json.loads(basis_raw), json.loads(raw))
    _guard('binding', current)
    validate_receipt(json.loads(raw), basis, context, now=clock())
    signed = _guard('host-sign', sign, raw)
    if type(signed) is not bytes or len(signed) != 64:
        raise _deny()
    _guard('binding', current)
    validate_receipt(json.loads(raw), basis, context, now=clock())
    envelope = {'payload': json.loads(raw), 'signature': signed.hex()}
    digest = sha256(canonical_statement(envelope)).hexdigest()
    # Publication and readback must occur inside the same held review transaction.
    if _guard('install', locked_publish, json.loads(basis_raw), envelope, digest) != digest:
        raise ReceiptRenewalRefused('readback')
    _guard('binding', current)
    return 'renewed'


def publish_renewal(directory, context, basis, envelope, *, now, clock=None):
    """Networkless job: re-use existing locked archive + atomic replacement."""
    from app.secrets_pki.issuer_authority import inspect_signed_authority
    from scripts.devcontainer.issuer_receipt import _read_public_install_file, _renew_expired_deployment_receipt

    validate_basis(basis, context, now=now)
    if type(envelope) is not dict or set(envelope) != {'payload', 'signature'}:
        raise _deny()
    proposed = validate_receipt(envelope['payload'], basis, context, now=now)
    signed = canonical_statement(envelope)
    name = 'deployment-' + context['deployment_ref'] + '.json'
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise _deny()
        fcntl.flock(fd, fcntl.LOCK_EX)
        pin = _read_public_install_file(fd, 'root.pub', 66)
        if pin.decode('ascii').strip() != context['pin']:
            raise _deny()
        previous = _read_public_install_file(fd, name, 16384)
        if (
            sha256(previous).hexdigest() != basis['old_digest']
            or historical_payload(previous, context, now=now) != basis['old_payload']
        ):
            raise _deny()
        verified = inspect_signed_authority(signed, pin, schema=_SCHEMA, now=now)
        if verified is None or verified[0] != proposed:
            raise _deny()

        def still_pinned():
            validate_receipt(proposed, basis, context, now=clock() if clock is not None else now)
            if _read_public_install_file(fd, 'root.pub', 66) != pin:
                raise _deny()

        actual = _renew_expired_deployment_receipt(fd, name, previous, signed, proposed, pin, now, still_pinned)
        still_pinned()
        if actual != signed or inspect_signed_authority(actual, pin, schema=_SCHEMA, now=now) != verified:
            raise _deny()
        return verified[3]
    finally:
        os.close(fd)


def _workspace_basis(context, *, now):
    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.models.integration import IntegrationInstance
    from app.secrets_pki.issuer_authority import _read_authority_file
    from app.secrets_pki.issuer_web import _native_setup_deployment

    _validate_context(context, now)
    selected = _native_setup_deployment()
    expected = _identity(context)
    if (
        selected is None
        or canonical_statement(asdict(selected[0])) != canonical_statement(expected['scope'])
        or selected[1:] != ('https://secret-store:8200', context['cluster_id'])
        or not review.local_connection(
            db.session.get(IntegrationInstance, context['connection_id'], populate_existing=True)
        )
    ):
        raise _deny()
    pin = _read_authority_file('root.pub')
    if pin is None or pin.decode('ascii').strip() != context['pin']:
        raise _deny()
    raw = _read_authority_file('deployment-' + context['deployment_ref'] + '.json')
    old = historical_payload(raw, context, now=now)
    if old is None:
        return None  # A current receipt follows the existing custody workflow.
    event = review._latest(context['connection_id'], selected[0])
    if event is None or event.action != review._ACTIONS['approved']:
        return None
    record = event.metadata_json or {}
    if (
        event.actor_user_id != context['checker_id']
        or record.get('reviewer_id') != context['checker_id']
        or record.get('requester_id') != context['source_owner_id']
        or record.get('deployment_ref') != context['deployment_ref']
        or type(record.get('reviewer_id')) is not int
        or type(record.get('requester_id')) is not int
        or not _time(old['expires_at']) <= event.created_at <= now
        or review.next_review_status(record, now=now, actors_eligible=review._participants_current(record))
        != 'approved'
    ):
        raise _deny()
    return validate_basis(
        {
            'schema': _BASIS,
            'old_digest': sha256(raw).hexdigest(),
            'old_payload': old,
            'review_id': event.id,
            'review_expires_at': record['expires_at'],
        },
        context,
        now=now,
    )


def _workspace_readback(context, digest):
    from app.access.scope_policy import CredentialIssuerScope
    from app.secrets_pki.issuer_authority import _read_authority_file, resolve_deployment_authority
    from app.secrets_pki.issuer_web import _native_setup_deployment

    expected = _identity(context)
    scope = CredentialIssuerScope(**expected['scope'])
    selected = _native_setup_deployment()
    if selected != (scope, 'https://secret-store:8200', context['cluster_id']):
        raise _deny()
    pin = _read_authority_file('root.pub')
    if pin is None or pin.decode('ascii').strip() != context['pin']:
        raise _deny()
    authority = resolve_deployment_authority(scope, now=datetime.now(UTC))
    if (
        authority is None
        or not _hex(digest)
        or authority.evidence_ref != digest
        or canonical_statement(asdict(authority.transit)) != canonical_statement(expected['transit'])
        or authority.source_owner_id != context['source_owner_id']
        or authority.checker_id != context['checker_id']
    ):
        raise _deny()
    return authority.evidence_ref


def workspace_job(packet):
    """Read only committed setup intent and the same two purpose-separated public readers."""
    from app.extensions.db import db
    from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import TransitIssuerBinding
    from app.integrations.secrets_management.secrets_pki.providers.openbao.native_issuer_inspection import (
        observe_managed_issuer,
    )

    mode = packet.get('operation')
    fields = {'schema', 'operation', 'context'}
    extras = {'prepare': set(), 'observe': {'basis'}, 'verify': {'basis', 'receipt'}}
    if mode not in extras or set(packet) != fields | extras[mode] or packet['schema'] != _PACKET:
        raise _deny()
    context = packet['context']
    _validate_context(context, datetime.now(UTC))
    try:
        basis = _workspace_basis(context, now=datetime.now(UTC))
        if mode == 'prepare':
            return basis
        if basis is None or canonical_statement(basis) != canonical_statement(packet['basis']):
            raise _deny()
        if mode == 'verify':
            receipt = validate_receipt(packet['receipt'], basis, context, now=datetime.now(UTC))
            return sha256(canonical_statement(receipt)).hexdigest()

        # No DB transaction is held across provider I/O. Re-read the approved
        # event, participants, configuration and historical receipt afterwards.
        db.session.rollback()
        binding = TransitIssuerBinding(**basis['old_payload']['transit'])
        observations = [observe_managed_issuer(binding, purpose=purpose) for purpose in ('owner', 'checker')]
        fresh = _workspace_basis(context, now=datetime.now(UTC))
        if fresh is None or canonical_statement(fresh) != canonical_statement(basis):
            raise _deny()
        return make_receipt(basis, context, observations, now=datetime.now(UTC))
    finally:
        db.session.rollback()


def workspace_locked_publication(packet, reader, writer):
    """Retain review/access locks from final validation through file publication and readback."""
    from sqlalchemy import select, text

    from app.extensions.db import db
    from app.infrastructure_automation import issuer_setup_review as review
    from app.models.integration import IntegrationInstance
    from app.models.openbao import OpenBaoInstance
    from app.models.rbac import Permission, Role, RolePermission
    from app.models.user import User
    from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write

    if set(packet) != {'schema', 'operation', 'context', 'basis', 'receipt', 'digest'} or (
        packet['schema'] != _PACKET or packet['operation'] != 'lock' or not _hex(packet['digest'])
    ):
        raise _deny()
    context = packet['context']
    now = datetime.now(UTC)
    _validate_context(context, now)
    try:
        review._require_postgresql()
        db.session.execute(text("SET LOCAL lock_timeout = '5s'"))
        db.session.execute(text("SET LOCAL statement_timeout = '10s'"))
        # Beyond the entire 90-second signed installation window. We never
        # intentionally release these locks before the publisher can no longer install.
        db.session.execute(text("SET LOCAL idle_in_transaction_session_timeout = '120s'"))
        for identifier in sorted({context['connection_id'], context['issuer_instance_id']}):
            if db.session.get(IntegrationInstance, identifier, with_for_update=True, populate_existing=True) is None:
                raise _deny()
        # The child provider record has independently mutable endpoint, cluster
        # and trust metadata; a lock on its parent integration is insufficient.
        provider = db.session.scalar(
            select(OpenBaoInstance.id)
            .where(OpenBaoInstance.integration_instance_id == context['issuer_instance_id'])
            .with_for_update(of=OpenBaoInstance)
        )
        if provider is None:
            raise _deny()
        users = sorted({context['source_owner_id'], context['checker_id']})
        actors = db.session.execute(
            select(User.id, User.role_id).where(User.id.in_(users)).order_by(User.id).with_for_update(of=User)
        ).all()
        if [actor.id for actor in actors] != users:
            raise _deny()
        roles = sorted({actor.role_id for actor in actors if actor.role_id is not None})
        db.session.execute(select(Role.id).where(Role.id.in_(roles)).order_by(Role.id).with_for_update(of=Role)).all()
        db.session.execute(
            select(RolePermission.id, Permission.id)
            .join(Permission, Permission.id == RolePermission.permission_id)
            .where(RolePermission.role_id.in_(roles))
            .order_by(RolePermission.id)
            .with_for_update(of=(RolePermission, Permission))
        ).all()
        db.session.expire_all()
        basis = _workspace_basis(context, now=datetime.now(UTC))
        if basis != packet['basis']:
            raise _deny()
        receipt = validate_receipt(packet['receipt'], basis, context, now=datetime.now(UTC))
        write(writer, {'schema': _RESULT, 'locked': sha256(canonical_statement(receipt)).hexdigest()})
        try:
            completed = frame(reader)
            if completed != {'schema': _PACKET, 'published': packet['digest']}:
                raise _deny()
        except Exception:
            # A disconnected controller does not imply the networkless job has stopped.
            # Retain the transaction until the signed install window has elapsed.
            remain = (_time(receipt['issued_at']) + _INSTALL_WINDOW - datetime.now(UTC)).total_seconds()
            if remain > 0:
                time.sleep(remain + 1)
            raise _deny() from None
        # DB decisions cannot change while the canonical rows are locked.
        # The active receipt is read back before releasing them.
        result = _workspace_readback(context, packet['digest'])
        write(writer, {'schema': _RESULT, 'result': result})
    finally:
        db.session.rollback()


def _permit_context(permit, pin):
    return {
        'project': permit.project,
        'source_sha': permit.source_sha,
        'connection_id': permit.connection_id,
        'issuer_instance_id': permit.issuer_instance_id,
        'deployment_ref': permit.deployment_ref,
        'cluster_id': permit.cluster_id,
        'key_version': permit.key_version,
        'key_sha256': permit.key_sha256,
        'source_owner_id': permit.source_owner_id,
        'checker_id': permit.checker_id,
        'pin': pin.hex(),
        'permit_issued_at': permit.issued_at.isoformat(),
        'permit_expires_at': permit.expires_at.isoformat(),
    }


def _git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, timeout=20).decode('utf-8').strip()


def _source_code(source):
    raw = subprocess.check_output(['git', 'show', source + ':' + _PATH], cwd=ROOT, timeout=20)
    if not 0 < len(raw) <= _LIMIT:
        raise _deny()
    return raw.decode('utf-8')


def run_managed_receipt_cycle(host, *, bridge_source=None):
    """Current managed host, or an explicitly approved reviewed-descendant bridge.

    No source change, signer rotation, proxy install, or native recovery.
    The bridge source is the same approved Git object used by each child job.
    The running predecessor permit and runtime are checked at all boundaries.
    """
    from scripts.devcontainer.managed_issuer_host_controller import (
        controller_activation_ready,
        sign_with_existing_host_key,
    )

    permit = host.permit
    context = _permit_context(permit, host.pin)
    source = bridge_source or permit.source_sha
    if not _hex(source, 40):
        raise _deny()
    code = _source_code(source)
    if bridge_source is not None:
        if (
            bridge_source == permit.source_sha
            or _git('branch', '--show-current') != 'kaori/review/staging-uat'
            or _git('rev-parse', 'refs/remotes/origin/kaori/review/staging-uat') != bridge_source
            or subprocess.run(
                ['git', 'merge-base', '--is-ancestor', permit.source_sha, bridge_source],
                cwd=ROOT,
                check=False,
                timeout=20,
            ).returncode
            != 0
        ):
            raise _deny()
    original = host.runtime()

    def current():
        if (
            not controller_activation_ready(host.directory, permit)
            or host.permit != permit
            or _permit_context(host.permit, host.pin) != context
            or _git('rev-parse', 'HEAD') != permit.source_sha
            or _git('status', '--porcelain', '--untracked-files=no')
            or _git('ls-files', '--others', '--exclude-standard', '--', 'app', 'scripts', '.vscode')
            or (
                bridge_source is not None
                and _git('rev-parse', 'refs/remotes/origin/kaori/review/staging-uat') != source
            )
            or host.runtime() != original
        ):
            raise _deny()
        _validate_context(context, datetime.now(UTC))

    def invoke(args, packet):
        current()
        raw = host.invoke(args, canonical_statement(packet), 45)
        value = json.loads(raw)
        if (
            type(value) is not dict
            or set(value) != {'schema', 'result'}
            or value['schema'] != _RESULT
            or canonical_statement(value) != raw
        ):
            raise _deny()
        current()
        return value['result']

    def workspace(operation, **fields):
        args = [
            'exec',
            '-i',
            '--user',
            '1000:1000',
            '--workdir',
            '/workspace/kaori',
            '--env',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
            original.workspace,
            'python',
            '-B',
            '-c',
            code,
            '--workspace',
        ]
        return invoke(args, {'schema': _PACKET, 'operation': operation, 'context': context, **fields})

    basis = _guard('prepare', workspace, 'prepare')
    if basis is None:
        return None
    validate_basis(basis, context, now=datetime.now(UTC))
    directory = host.directory / 'managed-deployment-receipt-renewals'
    directory.mkdir(mode=0o700, exist_ok=True)

    def verify(value, receipt):
        if workspace('verify', basis=value, receipt=receipt) != sha256(canonical_statement(receipt)).hexdigest():
            raise _deny()

    def install(value, envelope):
        args = [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--network',
            'none',
            '--read-only',
            '--user',
            '0:0',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            f'type=volume,source={permit.authority_volume},target=/run/kaori/issuer-authority,volume-nocopy',
            '--workdir',
            '/workspace/kaori',
            '--env',
            'APP_ENV=development',
            '--env',
            'PYTHONDONTWRITEBYTECODE=1',
            '--env',
            'FLASK_SKIP_DOTENV=1',
            '--entrypoint',
            'python',
            permit.job_image,
            '-B',
            '-c',
            code,
            '--publisher',
        ]
        return invoke(
            args, {'schema': _PACKET, 'operation': 'publish', 'context': context, 'basis': value, 'envelope': envelope}
        )

    def locked_publish(value, envelope, digest):
        from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter
        from scripts.devcontainer.managed_ssh_evidence_protocol import frame, write

        current()
        receipt = envelope['payload']
        remaining = (_time(receipt['issued_at']) + _INSTALL_WINDOW - datetime.now(UTC)).total_seconds()
        if remaining <= 0:
            raise _deny()
        deadline = time.monotonic() + remaining
        args = [
            'docker',
            '--context',
            host.context,
            'exec',
            '-i',
            '--user',
            '1000:1000',
            '--workdir',
            '/workspace/kaori',
            '--env',
            'KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW=1',
            original.workspace,
            'python',
            '-B',
            '-c',
            code,
            '--workspace-lock',
        ]
        with subprocess.Popen(
            args, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0
        ) as child:
            assert child.stdout is not None and child.stdin is not None
            reader = _DeadlineReader(child.stdout.fileno(), deadline)
            writer = _DeadlineWriter(child.stdin.fileno(), deadline)
            try:
                write(
                    writer,
                    {
                        'schema': _PACKET,
                        'operation': 'lock',
                        'context': context,
                        'basis': value,
                        'receipt': receipt,
                        'digest': digest,
                    },
                )
                if frame(reader) != {'schema': _RESULT, 'locked': sha256(canonical_statement(receipt)).hexdigest()}:
                    raise _deny()
                current()
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise _deny()
                if install(value, envelope) != digest:
                    raise _deny()
                current()
                write(writer, {'schema': _PACKET, 'published': digest})
                if frame(reader) != {'schema': _RESULT, 'result': digest} or child.wait(timeout=5):
                    raise _deny()
                return digest
            finally:
                if child.poll() is None:
                    child.stdin.close()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        # Let the lock holder retain its transaction through the signed window.
                        child.wait(timeout=max(5, deadline - time.monotonic() + 5))

    return renew_receipt_once(
        context=context,
        basis=basis,
        directory=directory,
        current=current,
        observe=lambda value: workspace('observe', basis=value),
        verify=verify,
        sign=lambda raw: sign_with_existing_host_key(host.directory, raw, host.pin),
        locked_publish=locked_publish,
        clock=lambda: datetime.now(UTC),
    )


def _packet():
    raw = sys.stdin.buffer.read(_LIMIT + 1)
    if not 0 < len(raw) <= _LIMIT:
        raise _deny()
    value = json.loads(raw)
    if type(value) is not dict or canonical_statement(value) != raw:
        raise _deny()
    return value


def main():
    try:
        if sys.argv[1:] in (['--workspace'], ['--workspace-lock']):
            if (
                os.geteuid() != 1000
                or os.getenv('APP_ENV') != 'development'
                or os.getenv('KAORI_LOCAL_AUTOMATION_SECURITY_REVIEW') != '1'
                or sys.stdin.isatty()
                or sys.stdout.isatty()
            ):
                raise _deny()
            if sys.argv[1:] == ['--workspace-lock']:
                from scripts.devcontainer.managed_issuer_protocol import _DeadlineReader, _DeadlineWriter
                from scripts.devcontainer.managed_ssh_evidence_protocol import frame

                deadline = time.monotonic() + 110
                reader = _DeadlineReader(sys.stdin.fileno(), deadline)
                writer = _DeadlineWriter(sys.stdout.fileno(), deadline)
                packet = frame(reader)
            else:
                packet = _packet()
            os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
            with redirect_stdout(sys.stderr):
                from run import app

                with app.app_context():
                    if sys.argv[1:] == ['--workspace-lock']:
                        workspace_locked_publication(packet, reader, writer)
                        return 0
                    result = workspace_job(packet)
            sys.stdout.buffer.write(canonical_statement({'schema': _RESULT, 'result': result}))
        elif sys.argv[1:] == ['--publisher']:
            if os.geteuid() != 0 or os.getenv('APP_ENV') != 'development' or sys.stdin.isatty() or sys.stdout.isatty():
                raise _deny()
            packet = _packet()
            if (
                set(packet) != {'schema', 'operation', 'context', 'basis', 'envelope'}
                or packet['schema'] != _PACKET
                or packet['operation'] != 'publish'
            ):
                raise _deny()
            result = publish_renewal(
                Path('/run/kaori/issuer-authority'),
                packet['context'],
                packet['basis'],
                packet['envelope'],
                now=datetime.now(UTC),
                clock=lambda: datetime.now(UTC),
            )
            sys.stdout.buffer.write(canonical_statement({'schema': _RESULT, 'result': result}))
        else:
            parser = argparse.ArgumentParser(description=__doc__)
            parser.add_argument('--bridge', action='store_true', required=True)
            parser.add_argument('--approved-previous', required=True)
            parser.add_argument('--approved-source', required=True)
            parser.add_argument('--approved-project', required=True)
            args = parser.parse_args()
            if os.name != 'posix' or os.getuid() != 1000:
                raise _deny()
            from scripts.devcontainer.managed_issuer_host_service import HostService

            host = HostService()
            if host.source != args.approved_previous or host.project != args.approved_project:
                raise _deny()
            if run_managed_receipt_cycle(host, bridge_source=args.approved_source) != 'renewed':
                raise _deny()
            print('MANAGED_DEPLOYMENT_RECEIPT_RENEWAL=PASS; existing authority preserved.', flush=True)
        return 0
    except Exception as exc:
        # No raw packet, provider response, key identifier, or exception body.
        if isinstance(exc, ReceiptRenewalRefused):
            print('MANAGED_DEPLOYMENT_RECEIPT_STAGE_REFUSED=' + exc.stage, file=sys.stderr, flush=True)
        print('MANAGED_DEPLOYMENT_RECEIPT_RENEWAL=REFUSED; preserve evidence.', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
