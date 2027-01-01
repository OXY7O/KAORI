"""Fixed pre-install DNS Transit role with current protected host readbacks.

Only the existing DNS-specific read-only workload and public custody files are
mounted. The host owns the committed decision, native/source requalification
and durable claim. No generic command, token output, or key creation.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from app.infrastructure_automation.remote_combined_dns_policy import CombinedDnsPolicyReview
from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_technical_context import (
    TechnicalDnsRequirement,
    TechnicalInventoryMember,
    TechnicalReviewContext,
)
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import native_preinstall_dns_policy_signer as signer
from scripts.devcontainer.combined_native_installation_package import (
    NativeProviderSource,
    _window,
    qualify_completed_custody,
)
from scripts.devcontainer.combined_native_setup_host_job import _Frames
from scripts.devcontainer.combined_native_setup_owner_transport import _stop
from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_provider_source_signer_job import qualify_mounted_source, require_signer_child_absent
from scripts.devcontainer.portable_technical_witness_install import (
    CompletedTechnicalCustody,
    PriorCustody,
)
from scripts.devcontainer.technical_witness_authority_install import _read

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 131072
_PURPOSE = 'technical-dns-policy'


def _deny():
    return AutomationPilotDenied('Protected native DNS signer role refused; preserve attempt')


def _pin_wire(pin):
    return dict(public_key=pin.public_key.hex(), authority_ref=pin.authority_ref)


def _pin(value):
    if type(value) is not dict or set(value) != {'public_key', 'authority_ref'}:
        raise _deny()
    return NativePublicPin(bytes.fromhex(value['public_key']), value['authority_ref'])


def _snapshot_wire(record):
    return dict(
        origin=record.origin,
        intake=record.intake.hex(),
        proof=record.proof.hex(),
        prior=asdict(record.prior),
        pins=[list(row) for row in record.pins],
    )


def _snapshot(value):
    if type(value) is not dict or set(value) != {'origin', 'intake', 'proof', 'prior', 'pins'}:
        raise _deny()
    prior = value['prior']
    if type(prior) is not dict or set(prior) != {'workloads', 'roots'}:
        raise _deny()
    return CompletedTechnicalCustody(
        value['origin'],
        bytes.fromhex(value['intake']),
        bytes.fromhex(value['proof']),
        PriorCustody(tuple(prior['workloads']), tuple(prior['roots'])),
        tuple(tuple(row) for row in value['pins']),
    )


def build_role_packet(intent, **ports):
    """Public exact frozen packet, independently rebuilt by the role child."""
    try:
        if (
            signer.prepare_native_preinstall_dns_policy_intent(scope=intent.scope, review=intent.review, **ports)
            != intent
        ):
            raise _deny()
        record = ports['read_custody']()
        owner = ports['read_owner_authorities']()
        source = ports['read_provider_source']('dns_resolution')
        context, targets, expiry = ports['read_context']()
        packet = dict(
            scope=asdict(intent.scope),
            statement=intent.review.statement.hex(),
            review_fingerprint=intent.review.fingerprint,
            intent_fingerprint=intent.fingerprint,
            custody=_snapshot_wire(record),
            owner=dict(public_key=owner[0].hex(), excluded_keys=[key.hex() for key in owner[1]]),
            source=dict(
                purpose=source.purpose, pin=_pin_wire(source.pin), source_fingerprint=source.source_fingerprint
            ),
            catalog_fingerprint=ports['read_source_catalog_fingerprint'](),
            context=asdict(context),
            targets=[asdict(target) for target in targets],
            scope_expires_at=expiry.isoformat(),
        )
        packet = json.loads(canonical(packet))
        rebuilt, _ = qualify_role_packet(packet, clock=ports['clock'])
        if (
            rebuilt != intent
            or signer.prepare_native_preinstall_dns_policy_intent(scope=intent.scope, review=intent.review, **ports)
            != intent
        ):
            raise _deny()
        return packet
    except Exception:
        raise _deny() from None


def qualify_role_packet(packet, *, clock):
    """Rebuild exact public intent locally; this is not approval or authority."""
    try:
        if (
            type(packet) is not dict
            or set(packet)
            != {
                'scope',
                'statement',
                'review_fingerprint',
                'intent_fingerprint',
                'custody',
                'owner',
                'source',
                'catalog_fingerprint',
                'context',
                'targets',
                'scope_expires_at',
            }
            or len(canonical(packet)) > LIMIT
        ):
            raise _deny()
        scope = NativeWitnessScope(**packet['scope'])
        review = CombinedDnsPolicyReview(bytes.fromhex(packet['statement']), packet['review_fingerprint'])
        record = _snapshot(packet['custody'])
        owner_row = packet['owner']
        if type(owner_row) is not dict or set(owner_row) != {'public_key', 'excluded_keys'}:
            raise _deny()
        owner = (
            bytes.fromhex(owner_row['public_key']),
            tuple(bytes.fromhex(key) for key in owner_row['excluded_keys']),
        )
        source_row = packet['source']
        if type(source_row) is not dict or set(source_row) != {'purpose', 'pin', 'source_fingerprint'}:
            raise _deny()
        source = NativeProviderSource(source_row['purpose'], _pin(source_row['pin']), source_row['source_fingerprint'])
        context_row = packet['context']
        if (
            type(context_row) is not dict
            or context_row['dns_policy_ref'] is not None
            or context_row['dns_requirements'] != []
        ):
            raise _deny()
        context = TechnicalReviewContext(
            **{
                **context_row,
                'members': tuple(TechnicalInventoryMember(**row) for row in context_row['members']),
                'dns_requirements': (),
            }
        )
        targets = tuple(RemoteFactsTarget(**row) for row in packet['targets'])
        expiry = _timestamp(packet['scope_expires_at'])
        policy = json.loads(review.statement)
        requirements = tuple(TechnicalDnsRequirement(**row) for row in policy['requirements'])
        qualified = qualify_completed_custody(scope, record, qualify_origin=lambda origin, _: origin == record.origin)
        pins = dict(qualified.pins)
        pins['provider:dns_resolution'] = source.pin
        # These frozen public reads are only a local deterministic
        # derivation. The protected host supplies actual current native
        # readback and approvals immediately around the role operation.
        intent = signer.prepare_native_preinstall_dns_policy_intent(
            scope=scope,
            review=review,
            read_scope=lambda: scope,
            read_custody=lambda: record,
            qualify_custody_origin=lambda origin, _: origin == record.origin,
            read_owner_authorities=lambda: owner,
            read_native_pin=pins.get,
            read_provider_source=lambda purpose: source if purpose == 'dns_resolution' else None,
            read_source_catalog_fingerprint=lambda: packet['catalog_fingerprint'],
            read_context=lambda: (context, targets, expiry),
            read_provider_policy=lambda: (policy['provider_policy_ref'], requirements),
            clock=clock,
        )
        if intent.fingerprint != packet['intent_fingerprint']:
            raise _deny()
        return intent, record
    except Exception:
        raise _deny() from None


def current_reply(intent):
    return dict(
        intent_fingerprint=intent.fingerprint,
        policy_approval=intent.review.fingerprint,
        signing_approval=intent.fingerprint,
        claim_fingerprint=intent.fingerprint,
    )


def sign_role_packet(packet, *, read_mounted, read_current, clock):
    """One exact role action after each fresh protected host guard and local custody read."""
    try:
        intent, record = qualify_role_packet(packet, clock=clock)
        payload = json.loads(intent.review.statement)
        issued, expires = _timestamp(payload['issued_at']), _timestamp(payload['expires_at'])
        started = clock()

        def current():
            if (
                read_mounted('intake.json') != record.intake
                or read_mounted('public-pins.json') != record.proof
                or read_current() != current_reply(intent)
                or read_mounted('intake.json') != record.intake
                or read_mounted('public-pins.json') != record.proof
            ):
                raise _deny()
            now = clock()
            if not _window(issued, expires, now) or now < started:
                raise _deny()
            return now

        return signer._sign_native_dns_policy_statement(intent, current=current)
    except Exception:
        raise _deny() from None


def dns_policy_role_command(intent, record, *, checkout, nonce):
    from scripts.devcontainer.native_dns_stock_role import role_command

    try:
        return role_command(asdict(intent.scope), record.origin, checkout=checkout, nonce=nonce)
    except Exception:
        raise _deny() from None


def invoke_preinstall_dns_policy_role(
    host, *, intent, claim_once, read_claim, read_policy_approval, read_signing_approval, **ports
):
    """Protected host holds registration/decision lease and durable claim.

    Child receives only public bounded packets and its exact one role mount.
    Readbacks from the host are requalified, never a caller-provided approval
    echo. Ambiguous child/claim is held; no automatic signing retry.
    """
    process = None
    try:
        scope = intent.scope
        permit = host.permit
        if (
            (permit.project, permit.cluster_id, permit.source_sha, permit.workspace_image, permit.connection_id)
            != (scope.project, scope.cluster, scope.source, scope.image, scope.connection_id)
            or host.pin != intent.owner_public_key
            or permit.job_image != scope.image
        ):
            raise _deny()
        clock = ports['clock']
        payload = json.loads(intent.review.statement)
        expires = _timestamp(payload['expires_at'])
        guard_ports = dict(
            read_claim=read_claim,
            read_policy_approval=read_policy_approval,
            read_signing_approval=read_signing_approval,
            **ports,
        )

        def qualify(claimed):
            host.runtime()
            qualify_mounted_source(scope.source)
            signer._require_current_intent(intent, claimed=claimed, **guard_ports)
            return current_reply(intent)

        qualify(False)
        packet = build_role_packet(intent, **ports)
        record = _snapshot(packet['custody'])
        nonce = secrets.token_hex(16)
        name = 'kaori-native-dns-policy-role-' + nonce
        args = dns_policy_role_command(intent, record, checkout=str(ROOT), nonce=nonce)
        qualify(False)
        claim_once(intent.fingerprint)
        qualify(True)
        process = subprocess.Popen(
            ['docker', '--context', host.context, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        frames = _Frames(process, time.monotonic() + min(300, (expires - clock()).total_seconds()))
        frames.send({'packet': packet})
        count = 0
        while True:
            row = frames.receive()
            if row == {'op': 'current'}:
                count += 1
                if count > 8:
                    raise _deny()
                frames.send({'value': qualify(True)})
            elif type(row) is dict and set(row) == {'signature'}:
                signature = bytes.fromhex(row['signature'])
                if len(signature) != 64 or count != 4:
                    raise _deny()
                qualify(True)
                process.stdin.close()
                if process.wait(timeout=15) != 0 or frames.buffer or process.stdout.read(1):
                    raise _deny()
                wire = canonical(dict(payload=payload, signature=signature.hex()))
                result = signer._qualify_signed(intent, wire, sha256(wire).hexdigest(), **guard_ports)
                qualify(True)
                return result
            else:
                raise _deny()
    except Exception:
        raise _deny() from None
    finally:
        if process is not None:
            try:
                _stop(process, context=host.context, name=name, nonce=nonce, image=scope.image)
            finally:
                require_signer_child_absent(docker_context=host.context, name=name, nonce=nonce, image=scope.image)
            if not process.stdin.closed:
                process.stdin.close()
            process.stdout.close()


def main():
    if os.geteuid() != 1000 or sys.stdin.isatty() or sys.stdout.isatty():
        raise _deny()

    def receive():
        raw = sys.stdin.buffer.readline(LIMIT + 1)
        if not 0 < len(raw) <= LIMIT or not raw.endswith(b'\n'):
            raise _deny()
        value = json.loads(raw)
        if canonical(value) + b'\n' != raw:
            raise _deny()
        return value

    def send(value):
        sys.stdout.buffer.write(canonical(value) + b'\n')
        sys.stdout.buffer.flush()

    initial = receive()
    if type(initial) is not dict or set(initial) != {'packet'}:
        raise _deny()

    def read_current():
        send({'op': 'current'})
        row = receive()
        if type(row) is not dict or set(row) != {'value'}:
            raise _deny()
        return row['value']

    signature = sign_role_packet(
        initial['packet'], read_mounted=_read, read_current=read_current, clock=lambda: datetime.now(UTC)
    )
    send({'signature': signature.hex()})


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('ABORT: protected native DNS policy signer role refused') from None
