"""Managed native console install permit and authenticated once-only dispatch.

Controller-side protected installation; no guest enrollment, secret read,
service activation, HTTP endpoint or trust write. The native execution
provider must supply an independently qualified runtime identity and its
protected read-only credential/observation port. POSIX ledger fixture uses
the existing managed SSH fsynced create-only store; a Windows deployment must
qualify its provider-owned durable claim and hard-deadline supervisor.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.managed_console_renewal import digest, intent_current, target_binding_ref, utc
from app.infrastructure_automation.ssh_trust_authority import console_evidence_name
from scripts.devcontainer.managed_console_observation import NativeConsoleRegistration, _envelope, _pin, _verified
from scripts.devcontainer.managed_console_provider import produce_native_console_receipt

INSTALL = 'kaori.automation.native_console_install.v1'
ACTIVATION = 'kaori.automation.native_console_install_activation.v1'
DISPATCH = 'kaori.automation.native_console_dispatch.v1'
PURPOSE = 'independent-public-host-key-read'
ATTEMPT = timedelta(seconds=90)


@dataclass(frozen=True, slots=True, repr=False)
class NativeInstallation:
    permit_ref: str
    activation_ref: str
    project: str
    source_sha: str
    connection_id: int
    provider_pin: bytes
    controller_pin: bytes
    runtime_ref: str
    entries: tuple
    issued_at: datetime
    expires_at: datetime


def _entries(rows):
    fields = ('binding_ref', 'native_asset_ref', 'provider_source_ref', 'credential_ref')
    if type(rows) is not list or not 0 < len(rows) <= 32:
        raise ValueError('Native enrollment unavailable.')
    if any(type(row) is not dict or set(row) != set(fields) or not all(digest(row[k]) for k in fields) for row in rows):
        raise ValueError('Native enrollment unavailable.')
    out = tuple(sorted(tuple(row[k] for k in fields) for row in rows))
    # Every binding, native VM and dedicated credential lease belongs to one host.
    for index in (0, 1, 3):
        if len({row[index] for row in out}) != len(out):
            raise ValueError('Native enrollment unavailable.')
    return out


def native_installation_activation(raw, permit, *, now):
    return dict(
        schema=ACTIVATION,
        permit_ref=sha256(raw).hexdigest(),
        runtime_ref=permit['runtime_ref'],
        project=permit['project'],
        source_sha=permit['source_sha'],
        connection_id=permit['connection_id'],
        activated_at=now.isoformat(),
        expires_at=permit['expires_at'],
        trust_authorized=False,
        execution_authorized=False,
    )


def qualify_native_installation(
    raw,
    activation,
    *,
    project,
    source_sha,
    connection_id,
    expected_entries,
    console_pin,
    issuer_pin,
    now,
    read_runtime_ref,
):
    try:
        if type(raw) is not bytes or len(raw) > 4096 or type(activation) is not bytes or len(activation) > 4096:
            return None
        body, signature = _envelope(raw)
        root, issuer = _pin(console_pin), _pin(issuer_pin)
        fields = {
            'schema',
            'purpose',
            'project',
            'source_sha',
            'connection_id',
            'provider_pin',
            'controller_pin',
            'runtime_ref',
            'entries',
            'issued_at',
            'expires_at',
            'trust_authorized',
            'execution_authorized',
        }
        issued, expires = utc(body['issued_at']), utc(body['expires_at'])
        if (
            set(body) != fields
            or body['schema'] != INSTALL
            or body['purpose'] != PURPOSE
            or type(project) is not str
            or re.fullmatch(r'kaori-dev-[a-z0-9-]{1,96}', project) is None
            or re.fullmatch(r'[a-f0-9]{40}', source_sha) is None
            or type(connection_id) is not int
            or connection_id <= 0
            or body['project'] != project
            or body['source_sha'] != source_sha
            or type(body['connection_id']) is not int
            or body['connection_id'] != connection_id
            or body['trust_authorized'] is not False
            or body['execution_authorized'] is not False
            or not all(digest(body[k]) for k in ('provider_pin', 'controller_pin', 'runtime_ref'))
            or not issued <= now < expires <= issued + timedelta(days=30)
            or not _verified(body, signature, root, issued=issued, expires=expires, now=now)
        ):
            return None
        provider, controller = bytes.fromhex(body['provider_pin']), bytes.fromhex(body['controller_pin'])
        if len({provider, controller, root, issuer}) != 4:
            return None
        entries = _entries(body['entries'])
        if entries != _entries(expected_entries) or read_runtime_ref() != body['runtime_ref']:
            return None
        act, sig = _envelope(activation)
        activated = utc(act['activated_at'])
        if (
            not issued <= activated <= now < expires
            or act != native_installation_activation(raw, body, now=activated)
            or not _verified(act, sig, root, issued=activated, expires=expires, now=now)
        ):
            return None
        return NativeInstallation(
            sha256(raw).hexdigest(),
            sha256(activation).hexdigest(),
            project,
            source_sha,
            connection_id,
            provider,
            controller,
            body['runtime_ref'],
            entries,
            issued,
            expires,
        )
    except Exception:
        return None


def read_native_installation(directory, **scope):
    from scripts.devcontainer.managed_ssh_evidence_ledger import _directory, _read

    try:
        with _directory(directory) as (fd, _):
            raw = _read(fd, 'native-console.install')
            activation = _read(fd, 'native-console.active')
            return qualify_native_installation(raw, activation, **scope)
    except Exception:
        return None


def install_native_console(directory, raw, activation, **scope):
    """Install only exact independently signed permits, not credential or guest access.

    Interrupted activation remains unavailable until the exact same scoped
    install is completed. Existing foreign records are never overwritten.
    """
    from scripts.devcontainer.managed_ssh_evidence_ledger import _directory, _read, _write

    try:
        expected = qualify_native_installation(raw, activation, **scope)
        if expected is None:
            return None
        with _directory(directory) as (fd, identity):
            old, active = _read(fd, 'native-console.install'), _read(fd, 'native-console.active')
            if (old is not None and old != raw) or (active is not None and (active != activation or old != raw)):
                return None
            if old is None:
                _write(fd, 'native-console.install', raw)
            # Native runtime may drift between permit and activation.
            if qualify_native_installation(raw, activation, **scope) != expected:
                return None
            if active is None:
                _write(fd, 'native-console.active', activation)
        with _directory(directory, identity) as (fd, _):
            if _read(fd, 'native-console.install') != raw or _read(fd, 'native-console.active') != activation:
                return None
        return expected if read_native_installation(directory, **scope) == expected else None
    except Exception:
        return None


def _entry(intent, reg, installation, now):
    if (
        type(installation) is not NativeInstallation
        or type(reg) is not NativeConsoleRegistration
        or not intent_current(intent, now=now)
        or not installation.issued_at <= now < installation.expires_at
        or not reg.issued_at <= now < reg.expires_at
        or installation.connection_id != intent.target.connection_id
        or reg.binding_ref != target_binding_ref(intent.target)
        or reg.provider_public_key != installation.provider_pin
    ):
        raise ValueError('Native dispatch unavailable.')
    match = [
        row
        for row in installation.entries
        if row[:3] == (reg.binding_ref, reg.native_asset_ref, reg.provider_source_ref)
    ]
    if len(match) != 1:
        raise ValueError('Native dispatch unavailable.')
    return match[0]


def _dispatch_body(intent, reg, installation, issued):
    entry = _entry(intent, reg, installation, issued)
    expires = min(issued + ATTEMPT, intent.expires_at, reg.expires_at, installation.expires_at)
    if expires <= issued:
        raise ValueError('Native dispatch unavailable.')
    return dict(
        schema=DISPATCH,
        purpose=PURPOSE,
        project=installation.project,
        source_sha=installation.source_sha,
        connection_id=installation.connection_id,
        permit_ref=installation.permit_ref,
        activation_ref=installation.activation_ref,
        intent_ref=intent.fingerprint,
        registration_ref=reg.fingerprint,
        binding_ref=entry[0],
        native_asset_ref=entry[1],
        provider_source_ref=entry[2],
        credential_ref=entry[3],
        issued_at=issued.isoformat(),
        expires_at=expires.isoformat(),
        trust_authorized=False,
        execution_authorized=False,
    )


def native_dispatch(intent, reg, installation, *, now, sign_controller):
    body = _dispatch_body(intent, reg, installation, now)
    sig = sign_controller(canonical_statement(body))
    if type(sig) is not bytes or len(sig) != 64:
        raise ValueError('Native dispatch unavailable.')
    raw = canonical_statement(dict(payload=body, signature=sig.hex()))
    if qualify_native_dispatch(raw, intent, reg, installation, now=now) is None:
        raise ValueError('Native dispatch unavailable.')
    return raw


def qualify_native_dispatch(raw, intent, reg, installation, *, now):
    try:
        body, sig = _envelope(raw)
        issued, expires = utc(body['issued_at']), utc(body['expires_at'])
        _entry(intent, reg, installation, now)
        if (
            not issued <= now < expires
            or body != _dispatch_body(intent, reg, installation, issued)
            or not _verified(body, sig, installation.controller_pin, issued=issued, expires=expires, now=now)
        ):
            return None
        return body
    except Exception:
        return None


def process_native_dispatch(
    raw,
    *,
    expected,
    registration,
    installation,
    read_installation,
    read_dispatch,
    read_intent,
    read_registration,
    clock,
    observe,
    sign_provider,
    ledger_directory=None,
    reserve_provider=None,
):
    """Qualified dispatch once per exact target, no fallback or automatic retry.

    Runtime and request readbacks are protected ports, not browser-supplied
    data. Provider receipt remains non-authorizing and is independently
    checked by the existing console controller.
    """
    try:
        body = qualify_native_dispatch(raw, expected, registration, installation, now=clock())
        if body is None:
            return None

        def current():
            return (
                read_installation() == installation
                and read_dispatch() == raw
                and read_intent() == expected
                and read_registration() == registration
                and qualify_native_dispatch(raw, expected, registration, installation, now=clock()) == body
            )

        if not current():
            return None
        name = console_evidence_name(expected.target).removesuffix('.json') + '.provider-claim'
        claim = canonical_statement(
            dict(
                schema='kaori.automation.native_console_provider_claim.v1',
                permit_ref=installation.permit_ref,
                intent_ref=expected.fingerprint,
                dispatch_ref=sha256(raw).hexdigest(),
            )
        )
        if reserve_provider is not None:
            if ledger_directory is not None or reserve_provider(name, claim) is not True:
                return None
        else:
            from scripts.devcontainer.managed_ssh_evidence_ledger import _directory, _read, _write

            with _directory(ledger_directory) as (fd, _):
                if _read(fd, name) is not None:
                    return None
                _write(fd, name, claim)
        if not current():
            return None

        def read_native(ref, *, deadline):
            if not current() or ref != body['native_asset_ref']:
                raise ValueError('Native dispatch not current.')
            result = observe(
                ref,
                deadline=min(deadline, utc(body['expires_at'])),
                credential_ref=body['credential_ref'],
                request_current=current,
            )
            if not current():
                raise ValueError('Native dispatch not current.')
            return result

        result = produce_native_console_receipt(
            expected=expected,
            registration=registration,
            read_intent=lambda: expected if current() else None,
            read_registration=lambda: registration if current() else None,
            read_native_public_key=read_native,
            clock=clock,
            sign_provider=sign_provider,
        )
        return result if current() else None
    except Exception:
        return None


def issue_native_registration(
    intent, installation, *, read_installation, read_intent, console_pin, issuer_pin, clock, sign_console
):
    """Renew a short source registration from a still-active exact enrollment.

    No new asset or provider key, no new guest permission, and no observation.
    The existing console signer remains in independent custody; this port is
    callable only under the installed controller's authenticated source scope.
    """
    from scripts.devcontainer.managed_console_observation import (
        REGISTRATION,
        _host_digest,
        qualify_native_console_registration,
    )

    try:
        now = clock()
        root, issuer = _pin(console_pin), _pin(issuer_pin)

        def current():
            stamp = clock()
            return (
                type(installation) is NativeInstallation
                and read_installation() == installation
                and read_intent() == intent
                and intent_current(intent, now=stamp)
                and installation.issued_at <= stamp < installation.expires_at
                and installation.connection_id == intent.target.connection_id
                and len({root, issuer, installation.provider_pin, installation.controller_pin}) == 4
                and all(
                    _host_digest(pin) != intent.target.host_key_digest
                    for pin in (root, installation.provider_pin, installation.controller_pin)
                )
            )

        if not current():
            return None
        binding = target_binding_ref(intent.target)
        rows = [entry for entry in installation.entries if entry[0] == binding]
        if len(rows) != 1:
            return None
        entry = rows[0]
        expires = min(now + timedelta(hours=24), installation.expires_at)
        body = dict(
            schema=REGISTRATION,
            binding_ref=binding,
            native_asset_ref=entry[1],
            provider_source_ref=entry[2],
            provider_public_key=installation.provider_pin.hex(),
            issued_at=now.isoformat(),
            expires_at=expires.isoformat(),
        )
        if not current() or now >= expires:
            return None
        signature = sign_console(canonical_statement(body))
        if type(signature) is not bytes or len(signature) != 64:
            return None
        raw = canonical_statement(dict(payload=body, signature=signature.hex()))
        return (
            raw
            if current()
            and qualify_native_console_registration(
                intent, raw, console_pin=console_pin, issuer_pin=issuer_pin, now=clock()
            )
            is not None
            else None
        )
    except Exception:
        return None
