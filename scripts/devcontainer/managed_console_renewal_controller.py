"""Once-only protected console renewal composition; not an installed service.

The deployment owner must provide fixed independently authenticated ports,
a private append-only controller ledger and the existing create-only console
publisher. No CLI, generic command, HTTP writer, credential retrieval,
host trust write, or scheduling is introduced by this source candidate.
"""

from __future__ import annotations

from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.managed_console_renewal import intent_current
from app.infrastructure_automation.ssh_trust_authority import console_evidence_name, qualify_console_artifact
from scripts.devcontainer.managed_console_observation import (
    prepare_managed_console_evidence,
    qualify_native_console_registration,
)

# Reuse the same hardened owner-only, O_EXCL, fsynced append-only file
# primitives used by the existing managed SSH evidence controller.
from scripts.devcontainer.managed_ssh_evidence_ledger import _directory, _read, _write


def process_managed_console_renewal(
    *,
    expected,
    read_intent,
    read_registration,
    observe_provider,
    console_pin,
    issuer_pin,
    clock,
    sign_console,
    publish_console,
    read_public,
    ledger_directory,
):
    """At most one native observation and immutable publication per exact target.

    The deployment-owned read_public port must distinguish confirmed absence
    (None) from unreadable, malformed or ambiguous state (raise). A replay or
    uncertain result is held, even when a new nonce is offered for the same
    exact target. Reconciliation is a separate read-only owner operation.
    """
    try:
        if not intent_current(expected, now=clock()) or read_intent() != expected:
            return 'held'
        raw_reg = read_registration()
        registration = qualify_native_console_registration(
            expected, raw_reg, console_pin=console_pin, issuer_pin=issuer_pin, now=clock()
        )
        if registration is None:
            return 'held'
        name = console_evidence_name(expected.target).removesuffix('.json')
        claim = canonical_statement(
            dict(
                schema='kaori.automation.managed_console_renewal_claim.v1',
                intent_ref=expected.fingerprint,
                registration_ref=registration.fingerprint,
            )
        )
        with _directory(ledger_directory) as (fd, identity):
            if _read(fd, name + '.claim') is not None or _read(fd, name + '.complete') is not None:
                return 'held'
            if read_public(expected.target) is not None:
                return 'held'
            _write(fd, name + '.claim', claim)

        def current():
            return (
                intent_current(expected, now=clock())
                and read_intent() == expected
                and read_registration() == raw_reg
                and qualify_native_console_registration(
                    expected, raw_reg, console_pin=console_pin, issuer_pin=issuer_pin, now=clock()
                )
                == registration
            )

        def read_bound_registration():
            if read_registration() != raw_reg:
                raise ValueError('native console registration changed')
            return raw_reg

        if not current():
            return 'held'
        # This is the sole provider observation port. It receives the exact
        # prequalified asset and request, not a host address/command from UI.
        receipt = observe_provider(expected, registration)
        envelope = prepare_managed_console_evidence(
            expected=expected,
            read_intent=read_intent,
            read_registration=read_bound_registration,
            provider_receipt=receipt,
            console_pin=console_pin,
            issuer_pin=issuer_pin,
            clock=clock,
            sign_console=sign_console,
        )
        if envelope is None or not current() or read_public(expected.target) is not None:
            return 'held'
        if qualify_console_artifact(expected.target, console_pin, envelope, now=clock()) is None:
            return 'held'
        publish_console(expected.target, envelope)
        if (
            read_public(expected.target) != envelope
            or qualify_console_artifact(expected.target, console_pin, envelope, now=clock()) is None
            or not current()
        ):
            return 'held'
        with _directory(ledger_directory, identity) as (fd, _):
            if _read(fd, name + '.claim') != claim or _read(fd, name + '.complete') is not None:
                return 'held'
            _write(
                fd,
                name + '.complete',
                canonical_statement(
                    dict(
                        schema='kaori.automation.managed_console_renewal_completion.v1',
                        intent_ref=expected.fingerprint,
                        public_evidence_ref=sha256(envelope).hexdigest(),
                    )
                ),
            )
        return 'recorded'
    except Exception:
        return 'held'
