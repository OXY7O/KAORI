"""Pre-install DNS policy signing using already completed native custody.

An installation package cannot be used as the authority for its own prerequisite
policy. These protected ports bind an independently reviewed policy, exact
current owner/catalog/source and six previously provisioned technical roles.
No generic signing endpoint, new enrollment, key, token disclosure or execution.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import asdict, dataclass
from hashlib import sha256

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.common.credential_version_proof import canonical_statement as canonical
from app.infrastructure_automation.remote_combined_dns_policy import (
    CombinedDnsPolicyReview,
    QualifiedCombinedDnsPolicy,
    prepare_combined_dns_policy_review,
    qualify_combined_dns_policy,
    read_approved_combined_dns_policy_statement,
)
from app.infrastructure_automation.remote_result_handoff import _timestamp
from app.infrastructure_automation.remote_runtime_measurement import _digest
from app.infrastructure_automation.source import AutomationPilotDenied
from app.integrations.secrets_management.secrets_pki.providers.issuer_transit import (
    TransitIssuerBinding,
    decode_transit_signature,
    qualify_transit_public_key,
)
from app.integrations.secrets_management.secrets_pki.providers.openbao.qualification import _require_current_cluster
from app.integrations.secrets_management.secrets_pki.providers.openbao.runtime_workload_identity import (
    acquire_worker_custody_token,
    worker_custody_contract,
)
from scripts.devcontainer import managed_native_owner_review_journal as journal
from scripts.devcontainer.combined_native_installation_package import (
    NativeProviderSource,
    _window,
    qualify_completed_custody,
)
from scripts.devcontainer.combined_native_witness_producer import (
    NativePublicPin,
    NativeWitnessScope,
    _pin_valid,
    _scope_valid,
)
from scripts.devcontainer.managed_issuer_host_controller import _read
from scripts.devcontainer.technical_witness_authority_install import qualify_technical_handoff

_PURPOSE = 'technical-dns-policy'
_ROLE = 'dns-policy'
_PROVIDER = 'dns_resolution'
_SCHEMA = 'kaori.automation.native_preinstall_dns_policy_intent.v1'


def _deny():
    return AutomationPilotDenied('Protected pre-install DNS policy refused; preserve any existing claim')


@dataclass(frozen=True, slots=True, repr=False)
class NativePreinstallDnsPolicyIntent:
    scope: NativeWitnessScope
    review: CombinedDnsPolicyReview
    pin: NativePublicPin
    workload_public_sha256: str
    custody_fingerprint: str
    source_fingerprint: str
    catalog_fingerprint: str
    fingerprint: str
    owner_public_key: bytes
    source_pin: NativePublicPin


@dataclass(frozen=True, slots=True, repr=False)
class SignedPreinstallDnsPolicy:
    intent_fingerprint: str
    wire: bytes
    generation: str
    policy: QualifiedCombinedDnsPolicy


def _review_ports(review, *, read_context, read_provider_policy, clock):
    if type(review) is not CombinedDnsPolicyReview or type(review.statement) is not bytes:
        raise _deny()
    value = json.loads(review.statement)
    return dict(
        read_context=read_context,
        read_provider_policy=read_provider_policy,
        issued_at=_timestamp(value['issued_at']),
        expires_at=_timestamp(value['expires_at']),
        clock=clock,
    )


def prepare_native_preinstall_dns_policy_intent(
    *,
    scope,
    review,
    read_scope,
    read_custody,
    qualify_custody_origin,
    read_owner_authorities,
    read_native_pin,
    read_provider_source,
    read_source_catalog_fingerprint,
    read_context,
    read_provider_policy,
    clock,
):
    """Rebuild from protected owner/source/context readers; unsigned only."""
    try:
        started = clock()
        ports = _review_ports(review, read_context=read_context, read_provider_policy=read_provider_policy, clock=clock)
        if (
            not _scope_valid(scope)
            or not _window(ports['issued_at'], ports['expires_at'], started)
            or read_scope() != scope
            or prepare_combined_dns_policy_review(**ports) != review
        ):
            raise _deny()
        context = read_context()
        if context[0].connection_id != scope.connection_id or json.loads(review.statement)[
            'base_context_fingerprint'
        ] != context[0].fingerprint(context[1]):
            raise _deny()
        owner = read_owner_authorities()
        if (
            type(owner) is not tuple
            or len(owner) != 2
            or type(owner[0]) is not bytes
            or len(owner[0]) != 32
            or type(owner[1]) is not tuple
            or any(type(key) is not bytes or len(key) != 32 for key in owner[1])
            or len(set(owner[1])) != len(owner[1])
            or owner[0] in owner[1]
        ):
            raise _deny()
        record = read_custody()
        qualified = qualify_completed_custody(scope, record, qualify_origin=qualify_custody_origin)
        source = read_provider_source(_PROVIDER)
        catalog = read_source_catalog_fingerprint()
        if (
            not set(qualified.prior_roots) <= set(owner[1])
            or type(source) is not NativeProviderSource
            or source.purpose != _PROVIDER
            or not _pin_valid(source.pin)
            or not _digest(source.source_fingerprint)
            or not _digest(catalog)
        ):
            raise _deny()
        pins = dict(qualified.pins)
        pin = pins[_ROLE]
        pins['provider:' + _PROVIDER] = source.pin
        if (
            any(not _pin_valid(value) for value in pins.values())
            or len({value.public_key for value in pins.values()}) != len(pins)
            or len({value.authority_ref for value in pins.values()}) != len(pins)
            or {value.public_key for value in pins.values()} & {owner[0], *owner[1]}
            or any(read_native_pin(role) != value for role, value in pins.items())
        ):
            raise _deny()
        parsed, _ = qualify_technical_handoff(
            record.intake,
            record.proof,
            project=scope.project,
            cluster=scope.cluster,
            source=qualified.origin,
            image=scope.image,
        )
        workloads = {row.purpose: row.public_sha256 for row in parsed.plan.purposes}
        workload = workloads[_PURPOSE]
        if not _digest(workload):
            raise _deny()
        fingerprint = sha256(
            canonical(
                dict(
                    schema=_SCHEMA,
                    scope=asdict(scope),
                    review_fingerprint=review.fingerprint,
                    owner_public_key=owner[0].hex(),
                    excluded_keys=sorted(key.hex() for key in owner[1]),
                    custody_origin=qualified.origin,
                    custody_fingerprint=qualified.custody_fingerprint,
                    prior_custody_fingerprint=qualified.prior_fingerprint,
                    native_pins={
                        role: dict(public_key=value.public_key.hex(), authority_ref=value.authority_ref)
                        for role, value in pins.items()
                    },
                    workload_public_sha256=workload,
                    source_fingerprint=source.source_fingerprint,
                    catalog_fingerprint=catalog,
                    execution_authorized=False,
                    mutation_authorized=False,
                )
            )
        ).hexdigest()
        if (
            prepare_combined_dns_policy_review(**ports) != review
            or read_context() != context
            or read_scope() != scope
            or read_owner_authorities() != owner
            or read_custody() != record
            or qualify_custody_origin(qualified.origin, scope) is not True
            or read_provider_source(_PROVIDER) != source
            or read_source_catalog_fingerprint() != catalog
            or any(read_native_pin(role) != value for role, value in pins.items())
        ):
            raise _deny()
        finished = clock()
        if not _window(ports['issued_at'], ports['expires_at'], finished) or finished < started:
            raise _deny()
        return NativePreinstallDnsPolicyIntent(
            scope,
            review,
            pin,
            workload,
            qualified.custody_fingerprint,
            source.source_fingerprint,
            catalog,
            fingerprint,
            owner[0],
            source.pin,
        )
    except Exception:
        raise _deny() from None


def _require_current_intent(intent, *, claimed, read_policy_approval, read_signing_approval, read_claim, **ports):
    if type(intent) is not NativePreinstallDnsPolicyIntent:
        raise _deny()
    scope, review = intent.scope, intent.review
    review_ports = _review_ports(
        review,
        read_context=ports['read_context'],
        read_provider_policy=ports['read_provider_policy'],
        clock=ports['clock'],
    )
    issued, expires, clock = review_ports['issued_at'], review_ports['expires_at'], ports['clock']
    started = clock()

    def approval():
        if read_signing_approval() != intent.fingerprint:
            raise _deny()
        return read_policy_approval()

    # Freeze the independent authority snapshot before deep policy review.
    # The protected caller keeps these reads and committed decisions under
    # its same current authority context/lease. No callback grants a lease.
    def basis():
        return (
            ports['read_scope'](),
            ports['read_owner_authorities'](),
            ports['read_custody'](),
            ports['read_provider_source'](_PROVIDER),
            ports['read_source_catalog_fingerprint'](),
        )

    frozen_context = ports['read_context']()
    frozen_policy = ports['read_provider_policy']()
    frozen = basis()
    if (
        not _window(issued, expires, started)
        or read_approved_combined_dns_policy_statement(review, read_approval=approval, **review_ports)
        != review.statement
        or prepare_native_preinstall_dns_policy_intent(scope=scope, review=review, **ports) != intent
        or read_signing_approval() != intent.fingerprint
        or read_policy_approval() != review.fingerprint
        or read_claim() != (intent.fingerprint if claimed else None)
        or ports['read_context']() != frozen_context
        or ports['read_provider_policy']() != frozen_policy
        or basis() != frozen
    ):
        raise _deny()
    # Approval and source reads may take time. Native custody, owner and
    # catalog readbacks are last, not followed by a deep policy rederive.
    qualified = qualify_completed_custody(scope, frozen[2], qualify_origin=ports['qualify_custody_origin'])
    final_pins = dict(qualified.pins)
    final_pins['provider:' + _PROVIDER] = frozen[3].pin
    if (
        frozen[0] != scope
        or qualified.custody_fingerprint != intent.custody_fingerprint
        or final_pins[_ROLE] != intent.pin
        or frozen[3].source_fingerprint != intent.source_fingerprint
        or frozen[4] != intent.catalog_fingerprint
        or any(ports['read_native_pin'](role) != pin for role, pin in final_pins.items())
        or basis() != frozen
    ):
        raise _deny()
    now = clock()
    if not _window(issued, expires, now) or now < started:
        raise _deny()
    return now


def _qualify_signed(intent, wire, generation, *, read_policy_approval, read_signing_approval, read_claim, **ports):
    def current():
        return _require_current_intent(
            intent,
            claimed=True,
            read_policy_approval=read_policy_approval,
            read_signing_approval=read_signing_approval,
            read_claim=read_claim,
            **ports,
        )

    current()
    if (
        type(wire) is not bytes
        or not 0 < len(wire) <= 16384
        or not _digest(generation)
        or sha256(wire).hexdigest() != generation
        or canonical(json.loads(wire)['payload']) != intent.review.statement
    ):
        raise _deny()
    base_context, targets, scope_expires_at = ports['read_context']()
    now = current()
    result = qualify_combined_dns_policy(
        wire,
        root_public_key=intent.pin.public_key,
        expected_fingerprint=generation,
        base_context=base_context,
        targets=targets,
        scope_expires_at=scope_expires_at,
        now=now,
    )
    if current() < now:
        raise _deny()
    return SignedPreinstallDnsPolicy(intent.fingerprint, wire, generation, result)


class NativeDnsPolicySigningClaim:
    """Host owner journal adapter; one review may be attempted only once.

    Mount no owner-custody path inside a role job. The protected owner can
    expose these two bounded methods over its existing checked protocol.
    """

    def __init__(self, custody, intent):
        if (
            type(intent) is not NativePreinstallDnsPolicyIntent
            or not _digest(intent.review.fingerprint)
            or not _digest(intent.fingerprint)
        ):
            raise _deny()
        self.custody = custody
        self.intent = intent
        self.name = 'dns-policy-' + intent.review.fingerprint + '.pending'
        self.raw = canonical(
            dict(
                schema='kaori.automation.native_dns_policy_signing_claim.v1',
                scope=asdict(intent.scope),
                review_fingerprint=intent.review.fingerprint,
                intent_fingerprint=intent.fingerprint,
                execution_authorized=False,
                mutation_authorized=False,
            )
        )

    def claim_once(self, fingerprint):
        fd = None
        try:
            if fingerprint != self.intent.fingerprint:
                raise _deny()
            fd = journal._folder(self.custody, create=True)
            journal._create(fd, self.name, self.raw)
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def read_claim(self):
        fd = None
        try:
            fd = journal._folder(self.custody)
            raw = _read(fd, self.name, journal.LIMIT)
            if raw != self.raw:
                raise _deny()
            return self.intent.fingerprint
        except FileNotFoundError:
            return None
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def _complete_raw(self, result):
        return canonical(
            dict(
                schema='kaori.automation.native_dns_policy_signing_completion.v1',
                intent_fingerprint=self.intent.fingerprint,
                review_fingerprint=self.intent.review.fingerprint,
                generation=result.generation,
                wire=result.wire.hex(),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )

    def record_signed(self, result, **ports):
        """Commit only a fully requalified public completion, once.

        An uncertain completion without its verified marker is preserved
        and never automatically resumed or exposed as committed.
        """
        fd = None
        try:
            if (
                type(result) is not SignedPreinstallDnsPolicy
                or _qualify_signed(self.intent, result.wire, result.generation, read_claim=self.read_claim, **ports)
                != result
            ):
                raise _deny()
            raw = self._complete_raw(result)
            name = self.name.removesuffix('.pending') + '.completed'
            marker = name + '.verified'
            verified = sha256(raw).hexdigest().encode('ascii')
            fd = journal._folder(self.custody)
            if _read(fd, self.name, journal.LIMIT) != self.raw:
                raise _deny()
            try:
                old = _read(fd, name, journal.LIMIT)
            except FileNotFoundError:
                old = None
            marked = journal._optional(fd, marker)
            if old is not None or marked is not None:
                if old != raw or marked != verified:
                    raise _deny()
                os.close(fd)
                fd = None
                if self.read_signed(**ports) != result:
                    raise _deny()
                return
            value = json.loads(self.intent.review.statement)
            if not _window(_timestamp(value['issued_at']), _timestamp(value['expires_at']), ports['clock']()):
                raise _deny()
            journal._create(fd, name, raw)
            os.close(fd)
            fd = None
            if self._read_completion(require_verified=False, **ports) != result:
                raise _deny()
            if (
                ports['read_signing_approval']() != self.intent.fingerprint
                or ports['read_policy_approval']() != self.intent.review.fingerprint
            ):
                raise _deny()
            fd = journal._folder(self.custody)
            if (
                _read(fd, self.name, journal.LIMIT) != self.raw
                or _read(fd, name, journal.LIMIT) != raw
                or journal._optional(fd, marker) is not None
                or not _window(_timestamp(value['issued_at']), _timestamp(value['expires_at']), ports['clock']())
            ):
                raise _deny()
            journal._create(fd, marker, verified)
            os.close(fd)
            fd = None
            if self.read_signed(**ports) != result:
                raise _deny()
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def _read_completion(self, *, require_verified, **ports):
        fd = None
        try:
            name = self.name.removesuffix('.pending') + '.completed'
            marker = name + '.verified'
            fd = journal._folder(self.custody)
            if _read(fd, self.name, journal.LIMIT) != self.raw:
                raise _deny()
            raw = _read(fd, name, journal.LIMIT)
            expected = sha256(raw).hexdigest().encode('ascii') if require_verified else None
            if journal._optional(fd, marker) != expected:
                raise _deny()
            os.close(fd)
            fd = None
            record = json.loads(raw)
            result = _qualify_signed(
                self.intent, bytes.fromhex(record['wire']), record['generation'], read_claim=self.read_claim, **ports
            )
            if (
                self._complete_raw(result) != raw
                or ports['read_signing_approval']() != self.intent.fingerprint
                or ports['read_policy_approval']() != self.intent.review.fingerprint
            ):
                raise _deny()
            fd = journal._folder(self.custody)
            if (
                _read(fd, self.name, journal.LIMIT) != self.raw
                or _read(fd, name, journal.LIMIT) != raw
                or journal._optional(fd, marker) != expected
            ):
                raise _deny()
            value = json.loads(self.intent.review.statement)
            now = ports['clock']()
            if not _window(_timestamp(value['issued_at']), _timestamp(value['expires_at']), now):
                raise _deny()
            return result
        except Exception:
            raise _deny() from None
        finally:
            if fd is not None:
                os.close(fd)

    def read_signed(self, **ports):
        """Read only a current verified completion, never acquiring a signer."""
        return self._read_completion(require_verified=True, **ports)


def _sign_native_dns_policy_statement(intent, *, current):
    """One fixed DNS Transit operation; caller owns the protected claim/lease.

    This internal primitive is shared by the stock mounted role and direct
    disposable qualification. It accepts no caller-selected purpose/token.
    """
    if type(intent) is not NativePreinstallDnsPolicyIntent or not _pin_valid(intent.pin):
        raise _deny()
    scope, review, pin = intent.scope, intent.review, intent.pin
    current()
    _, _, mount, key = worker_custody_contract(scope.project, _PURPOSE)
    transport, token = acquire_worker_custody_token(
        project=scope.project,
        purpose=_PURPOSE,
        cluster_id=scope.cluster,
        expected_public_sha256=intent.workload_public_sha256,
    )
    binding = TransitIssuerBinding(
        'openbao', 'https://secret-store:8200', scope.cluster, '', mount, key, 1, sha256(pin.public_key).hexdigest()
    )

    def verify_native():
        _require_current_cluster(transport, cluster_id=scope.cluster)
        status, response = transport._request(f'/v1/{mount}/keys/{key}', token=token)
        if status != 200 or qualify_transit_public_key(response.get('data'), binding) != pin.public_key:
            raise _deny()

    verify_native()
    current()
    status, response = transport._request(
        f'/v1/{mount}/sign/{key}',
        method='POST',
        token=token,
        payload={'input': base64.b64encode(review.statement).decode('ascii'), 'key_version': 1},
    )
    data = response.get('data') if status == 200 else None
    signature = decode_transit_signature(data.get('signature'), key_version=1) if isinstance(data, dict) else None
    verify_native()
    current()
    if type(signature) is not bytes or len(signature) != 64:
        raise _deny()
    Ed25519PublicKey.from_public_bytes(pin.public_key).verify(signature, review.statement)
    current()
    return signature


def sign_preinstall_dns_policy(*, intent, read_policy_approval, read_signing_approval, claim_once, read_claim, **ports):
    """Sign one exact approved policy in the existing DNS-specific role.

    The protected caller supplies committed decision readers and a durable
    create-only host claim, not values echoed from the browser. Refusals or
    lost responses after claim are preserved, never automatically retried.
    """
    try:
        if type(intent) is not NativePreinstallDnsPolicyIntent:
            raise _deny()
        review = intent.review
        started = ports['clock']()

        def current(*, claimed):
            now = _require_current_intent(
                intent,
                claimed=claimed,
                read_policy_approval=read_policy_approval,
                read_signing_approval=read_signing_approval,
                read_claim=read_claim,
                **ports,
            )
            if now < started:
                raise _deny()
            return now

        current(claimed=False)
        claim_once(intent.fingerprint)
        current(claimed=True)
        signature = _sign_native_dns_policy_statement(intent, current=lambda: current(claimed=True))
        wire = canonical(dict(payload=json.loads(review.statement), signature=signature.hex()))
        generation = sha256(wire).hexdigest()
        result = _qualify_signed(
            intent,
            wire,
            generation,
            read_policy_approval=read_policy_approval,
            read_signing_approval=read_signing_approval,
            read_claim=read_claim,
            **ports,
        )
        current(claimed=True)
        return result
    except Exception:
        raise _deny() from None
