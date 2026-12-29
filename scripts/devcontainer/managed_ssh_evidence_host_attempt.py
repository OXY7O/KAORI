"""Standard-library protected host attempt construction.

Only the installer-bound workspace observation may supply a committed owner
request. The actual workspace and each native role independently verify the
resulting signature before any provider operation.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timedelta
from hashlib import sha256

from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_evidence_attempt_types import VerifiedManagedAttempt
from scripts.devcontainer.managed_ssh_evidence_protocol import decode


def _deny():
    return ValueError('Managed SSH host attempt refused; preserve target.')


def _hex(value, size=64):
    return type(value) is str and re.fullmatch(rf'[a-f0-9]{{{size}}}', value) is not None


def _time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.isoformat() != value:
        raise _deny()
    return parsed


def _canonical(raw):
    value = json.loads(raw)
    if type(value) is not dict or canonical_statement(value) != raw:
        raise _deny()
    return value


def prepare_attempt(
    *, observation, raw_install, project, connection_id, source, image, identity_pins, receipt_name, cluster, now, sign
):
    """Prepare the exact signed attempt only after a current owner request."""
    try:
        if (
            type(observation) is not dict
            or set(observation) != {'schema', 'plan_ref', 'install_ref', 'bundle', 'publication_ready', 'request'}
            or observation['schema'] != 'kaori.local.managed_ssh_observation.v1'
            or observation['publication_ready'] is not True
            or not _hex(observation['plan_ref'])
            or observation['install_ref'] != sha256(raw_install).hexdigest()
            or now.utcoffset() != timedelta(0)
            or type(connection_id) is not int
            or connection_id <= 0
            or len(identity_pins) != 2
            or not all(_hex(pin) for pin in identity_pins)
            or identity_pins[0] == identity_pins[1]
        ):
            raise _deny()
        install = _canonical(raw_install)
        if set(install) != {'payload', 'signature'} or not _hex(install['signature'], 128):
            raise _deny()
        installed = install['payload']
        expected = {
            'schema': 'kaori.local.managed_ssh_evidence_install.v1',
            'state': 'active',
            'purpose': 'publish-typed-public-ssh-evidence',
            'project': project,
            'connection_id': connection_id,
            'plan_fingerprint': observation['plan_ref'],
            'source_sha': source,
            'job_image': image,
            'sign_identity_sha256': identity_pins[0],
            'inspect_identity_sha256': identity_pins[1],
        }
        if (
            set(installed) != set(expected) | {'key_sha256', 'issued_at', 'expires_at'}
            or any(installed.get(k) != v for k, v in expected.items())
            or not _hex(installed['key_sha256'])
        ):
            raise _deny()
        bundle = _canonical(decode(observation['bundle'], 16384))
        request = observation['request']
        fields = {
            'schema',
            'purpose',
            'state',
            'connection_id',
            'requester_id',
            'requester_access',
            'cohort_ref',
            'issuer_ref',
            'deployment_ref',
            'plan_ref',
            'install_ref',
            'nonce',
            'requested_at',
            'expires_at',
        }
        if (
            type(request) is not dict
            or set(request) != fields
            or request['schema'] != 'kaori.local.managed_ssh_evidence_request.v1'
            or request['purpose'] != 'prepare-public-ssh-evidence'
            or request['state'] != 'requested'
            or request['connection_id'] != connection_id
            or bundle['connection_id'] != connection_id
            or bundle['schema'] != 'kaori.local.ssh_evidence_intake.v1'
            or request['cohort_ref'] != bundle['cohort_ref']
            or request['issuer_ref'] != bundle['issuer_evidence_ref']
            or request['deployment_ref'] != bundle['deployment_evidence_ref']
            or request['plan_ref'] != observation['plan_ref']
            or request['install_ref'] != observation['install_ref']
            or not all(_hex(request[k]) for k in ('cohort_ref', 'issuer_ref', 'deployment_ref', 'nonce'))
            or type(request['requester_id']) is not int
            or request['requester_id'] <= 0
            or type(bundle['selector']['issuer_revision']) is not int
            or bundle['selector']['issuer_revision'] <= 0
            or sha256(bytes.fromhex(bundle['verification_key'])).hexdigest() != installed['key_sha256']
            or not _time(installed['issued_at']) <= now < _time(installed['expires_at'])
            or not _time(bundle['issued_at']) <= now < _time(bundle['expires_at'])
            or not _time(request['requested_at']) <= now < _time(request['expires_at'])
        ):
            raise _deny()
        record = bundle['path'].removeprefix('ssh-enrollment/')
        if (
            not bundle['path'].startswith('ssh-enrollment/')
            or re.fullmatch(r'[a-f0-9-]{36}', record) is None
            or re.fullmatch(r'local-ssh-enrollment-' + re.escape(record) + r'-[a-f0-9]{64}\.verified', receipt_name)
            is None
            or re.fullmatch(r'[a-f0-9-]{36}', cluster) is None
        ):
            raise _deny()
        expiry = min(
            now + timedelta(seconds=90),
            _time(installed['expires_at']),
            _time(bundle['expires_at']),
            _time(request['expires_at']),
        )
        if expiry - now < timedelta(seconds=75):
            raise _deny()
        payload = dict(
            schema='kaori.local.managed_ssh_evidence_attempt.v1',
            state='active',
            purpose='prepare-typed-public-ssh-evidence',
            project=project,
            connection_id=connection_id,
            plan_fingerprint=observation['plan_ref'],
            install_ref=observation['install_ref'],
            source_sha=source,
            job_image=image,
            cohort_ref=request['cohort_ref'],
            issuer_evidence_ref=request['issuer_ref'],
            issuer_revision=bundle['selector']['issuer_revision'],
            attempt_nonce=request['nonce'],
            issued_at=now.isoformat(),
            expires_at=expiry.isoformat(),
        )
        signature = sign(canonical_statement(payload))
        if type(signature) is not bytes or len(signature) != 64:
            raise _deny()
        signed = canonical_statement({'payload': payload, 'signature': signature.hex()})
        ref = sha256(signed).hexdigest()
        ticket = VerifiedManagedAttempt(
            ref,
            payload['install_ref'],
            payload['plan_fingerprint'],
            payload['cohort_ref'],
            payload['issuer_evidence_ref'],
            payload['attempt_nonce'],
            now,
            expiry,
        )
        packet = canonical_statement(
            dict(
                schema='kaori.local.managed_ssh_evidence_job.v1',
                project=project,
                connection_id=connection_id,
                source=source,
                image=image,
                identity_pins=list(identity_pins),
                nonce=request['nonce'],
                cluster=cluster,
                receipt_name=receipt_name,
                bundle=observation['bundle'],
                install=base64.b64encode(raw_install).decode('ascii'),
                attempt=base64.b64encode(signed).decode('ascii'),
            )
        )
        return packet, ticket
    except Exception:
        raise _deny() from None
