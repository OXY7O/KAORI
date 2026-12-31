"""Stock installer-host signer for the exact approved native installation package.

No arbitrary signature endpoint. The independently qualified public intent and
catalog are re-read via protected installer ports. The native consumer still
rederives custody, sources, policy, both signatures and the topology. Signing
does not activate a generation or provide operation/worker admission.
"""

from __future__ import annotations

import fcntl
import json
import os
from hashlib import sha256

from scripts.devcontainer import combined_native_source_host_signer as owner
from scripts.devcontainer.fresh_native_custody_exchange import _time, _verify_envelope
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical

INTENT_SCHEMA = 'kaori.automation.combined_native_installation_intent.v1'
INSTALL_SCHEMA = 'kaori.automation.combined_native_witness_installation.v1'
REGISTRY_SCHEMA = 'kaori.automation.combined_native_provider_registration.v1'
PACKAGE_SCHEMA = 'kaori.automation.combined_native_installation_package.v1'
CUSTODY_ROLES = {'appointment', 'dns-policy', *('witness:' + p for p in owner.PURPOSES)}


def _deny():
    return ValueError('Protected native installation package signer unavailable or incomplete; preserve attempt')


def _qualify_intent(raw, *, scope, root, catalog, catalog_digest, now):
    if type(raw) is not bytes or not 0 < len(raw) <= 8192:
        raise _deny()
    data = json.loads(raw)
    if (
        type(data) is not dict
        or canonical(data) != raw
        or set(data)
        != {
            'schema',
            'scope',
            'deployment_root',
            'excluded_keys',
            'custody_origin',
            'custody_fingerprint',
            'prior_custody_fingerprint',
            'pins',
            'sources',
            'policy_generation',
            'source_catalog_fingerprint',
            'issued_at',
            'expires_at',
            'execution_authorized',
            'mutation_authorized',
        }
        or data['schema'] != INTENT_SCHEMA
        or canonical(data['scope']) != canonical(scope)
        or data['deployment_root'] != root.hex()
        or data['source_catalog_fingerprint'] != catalog_digest
        or not owner._hex(data['custody_origin'], 40)
        or not all(owner._hex(data[k]) for k in ('custody_fingerprint', 'prior_custody_fingerprint'))
        or data['execution_authorized'] is not False
        or data['mutation_authorized'] is not False
        or not _time(catalog['issued_at'])
        <= _time(data['issued_at'])
        <= now
        < _time(data['expires_at'])
        <= _time(catalog['expires_at'])
        or type(data['excluded_keys']) is not list
        or not all(owner._hex(x) for x in data['excluded_keys'])
        or data['excluded_keys'] != sorted(set(data['excluded_keys']))
        or root.hex() in data['excluded_keys']
        or type(data['pins']) is not dict
        or type(data['sources']) is not dict
    ):
        raise _deny()
    rows = {}
    provider_roles = set()
    for purpose, value in catalog['sources'].items():
        if value == {'state': 'unavailable'}:
            rows[purpose] = value
            continue
        rows[purpose] = {
            'state': 'registered',
            'public_key': value['public_key'],
            'provider_authority_ref': value['authority_ref'],
            'source_fingerprint': value['source_fingerprint'],
        }
        role = 'provider:' + purpose
        provider_roles.add(role)
        if data['pins'].get(role) != {'public_key': value['public_key'], 'authority_ref': value['authority_ref']}:
            raise _deny()
    if (
        data['sources'] != rows
        or set(data['pins']) != CUSTODY_ROLES | provider_roles
        or ('provider:dns_resolution' in provider_roles and not owner._hex(data['policy_generation']))
        or ('provider:dns_resolution' not in provider_roles and data['policy_generation'] is not None)
    ):
        raise _deny()
    keys, refs = {root.hex(), *data['excluded_keys']}, set()
    for pin in data['pins'].values():
        if (
            type(pin) is not dict
            or set(pin) != {'public_key', 'authority_ref'}
            or not all(owner._hex(pin[k]) for k in ('public_key', 'authority_ref'))
            or pin['public_key'] in keys
            or pin['authority_ref'] in refs
        ):
            raise _deny()
        keys.add(pin['public_key'])
        refs.add(pin['authority_ref'])
    return data


def _qualify_native_installation_package(
    *, read_scope, read_owner_key, read_intent, read_approval, read_catalog, read_catalog_fingerprint, clock, allow_sign
):
    """Requalify one package; only the separately approved writer may create it."""
    fd = None
    try:
        ident, source = owner._portable_identity()
        scope = json.loads(canonical(read_scope()))
        owner._validate_scope(scope, ident, source)
        directory = owner._home() / '.kaori-deployment-signers' / ident
        if directory.resolve(strict=True) != directory:
            raise _deny()
        parent_fd = owner.host_signer._directory_fd(directory.parent)
        os.close(parent_fd)
        fd = owner.host_signer._directory_fd(directory)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root = read_owner_key()
        wire = read_catalog()
        catalog_digest = read_catalog_fingerprint()
        if (
            type(root) is not bytes
            or len(root) != 32
            or owner.host_signer._pin(fd) != root
            or not owner._hex(catalog_digest)
            or type(wire) is not bytes
            or sha256(wire).hexdigest() != catalog_digest
        ):
            raise _deny()
        catalog = _verify_envelope(wire, root)
        owner._validate_catalog(catalog, scope, root, clock())
        review = read_intent()
        intent = _qualify_intent(
            review, scope=scope, root=root, catalog=catalog, catalog_digest=catalog_digest, now=clock()
        )
        fingerprint = sha256(review).hexdigest()
        common = {
            k: intent[k] for k in ('scope', 'issued_at', 'expires_at', 'execution_authorized', 'mutation_authorized')
        }
        installation = dict(
            common, schema=INSTALL_SCHEMA, purpose='combined_native_witness_installation', pins=intent['pins']
        )

        def current():
            info, path = os.fstat(fd), directory.lstat()
            if (
                (info.st_dev, info.st_ino) != (path.st_dev, path.st_ino)
                or directory.resolve(strict=True) != directory
                or owner._portable_identity() != (ident, source)
                or canonical(read_scope()) != canonical(scope)
                or read_owner_key() != root
                or owner.host_signer._pin(fd) != root
                or read_catalog() != wire
                or read_catalog_fingerprint() != catalog_digest
                or read_intent() != review
                or read_approval() != fingerprint
            ):
                raise _deny()
            now = clock()
            owner._validate_catalog(catalog, scope, root, now)
            _qualify_intent(review, scope=scope, root=root, catalog=catalog, catalog_digest=catalog_digest, now=now)

        def registry(installation_wire):
            return dict(
                common,
                schema=REGISTRY_SCHEMA,
                purpose='combined_native_provider_registration',
                installation_fingerprint=sha256(installation_wire).hexdigest(),
                sources=intent['sources'],
            )

        def package(installation_wire, registry_wire):
            raw = canonical(
                {
                    'schema': PACKAGE_SCHEMA,
                    'intent_fingerprint': fingerprint,
                    'installation': installation_wire.hex(),
                    'registry': registry_wire.hex(),
                }
            )
            if len(raw) > 16384:
                raise _deny()
            return raw

        prefix = 'native-source-package-' + fingerprint
        pending, install_name, registry_name, verified = (
            prefix + '.pending',
            prefix + '.installation.json',
            prefix + '.registry.json',
            prefix + '.verified',
        )
        claim = canonical(
            {
                'schema': 'kaori.automation.native_source_package_signing_attempt.v1',
                'scope': scope,
                'intent_fingerprint': fingerprint,
                'catalog_fingerprint': catalog_digest,
                'owner_public_key': root.hex(),
            }
        )

        def recover():
            current()
            install_wire = owner.host_signer._read(fd, install_name, 4096)
            registry_wire = owner.host_signer._read(fd, registry_name, 4096)
            raw = package(install_wire, registry_wire)
            if (
                owner.host_signer._read(fd, pending, 4096) != claim
                or owner.host_signer._read(fd, verified, 64) != sha256(raw).hexdigest().encode('ascii')
                or _verify_envelope(install_wire, root) != installation
                or _verify_envelope(registry_wire, root) != registry(install_wire)
            ):
                raise _deny()
            current()
            return raw

        def sign(body, name):
            current()
            signature = owner.host_signer.sign_with_existing_host_key(directory, canonical(body), root)
            signed = canonical({'payload': body, 'signature': signature.hex()})
            current()
            if _verify_envelope(signed, root) != body:
                raise _deny()
            owner._claim_file(fd, name, signed)
            return signed

        current()
        existing = set(os.listdir(fd)) & {pending, install_name, registry_name, verified}
        if existing:
            if existing != {pending, install_name, registry_name, verified}:
                raise _deny()
            return recover()
        if not allow_sign:
            raise _deny()
        owner._claim_file(fd, pending, claim)
        install_wire = sign(installation, install_name)
        registry_wire = sign(registry(install_wire), registry_name)
        raw = package(install_wire, registry_wire)
        current()
        owner._claim_file(fd, verified, sha256(raw).hexdigest().encode('ascii'))
        return recover()
    except Exception:
        raise _deny() from None
    finally:
        if fd is not None:
            os.close(fd)


def sign_approved_native_installation_package(
    *, read_scope, read_owner_key, read_intent, read_approval, read_catalog, read_catalog_fingerprint, clock
):
    """Create one immutable public package for one exact independently approved intent."""
    return _qualify_native_installation_package(
        read_scope=read_scope,
        read_owner_key=read_owner_key,
        read_intent=read_intent,
        read_approval=read_approval,
        read_catalog=read_catalog,
        read_catalog_fingerprint=read_catalog_fingerprint,
        clock=clock,
        allow_sign=True,
    )


def read_verified_native_installation_package(
    *, read_scope, read_owner_key, read_intent, read_approval, read_catalog, read_catalog_fingerprint, clock
):
    """Read the exact already-committed host package; never sign or create."""
    return _qualify_native_installation_package(
        read_scope=read_scope,
        read_owner_key=read_owner_key,
        read_intent=read_intent,
        read_approval=read_approval,
        read_catalog=read_catalog,
        read_catalog_fingerprint=read_catalog_fingerprint,
        clock=clock,
        allow_sign=False,
    )


def bind_verified_native_package_fingerprint(
    wire, *, read_scope, read_owner_key, read_intent, read_approval, read_catalog, read_catalog_fingerprint, clock
):
    """Bind the verified durable package read port for one protected owner job.

    Full signature/native intent/source qualification is performed before
    capture; the fast read port checks exact public journal bytes and current
    approval on every access. The outer operator transport separately checks
    canonical host checkout/source before and after the operation.
    """
    try:
        ports = dict(
            read_scope=read_scope,
            read_owner_key=read_owner_key,
            read_intent=read_intent,
            read_approval=read_approval,
            read_catalog=read_catalog,
            read_catalog_fingerprint=read_catalog_fingerprint,
            clock=clock,
        )
        if read_verified_native_installation_package(**ports) != wire:
            raise _deny()
        ident, source = owner._portable_identity()
        scope = json.loads(canonical(read_scope()))
        owner._validate_scope(scope, ident, source)
        root = read_owner_key()
        review, catalog_wire = read_intent(), read_catalog()
        catalog_digest = read_catalog_fingerprint()
        catalog = _verify_envelope(catalog_wire, root)
        intent = _qualify_intent(
            review, scope=scope, root=root, catalog=catalog, catalog_digest=catalog_digest, now=clock()
        )
        fingerprint = sha256(review).hexdigest()
        digest = sha256(wire).hexdigest()
        data = json.loads(wire)
        if canonical(data) != wire or data['intent_fingerprint'] != fingerprint:
            raise _deny()
        directory = owner._home() / '.kaori-deployment-signers' / ident
        fd = owner.host_signer._directory_fd(directory)
        try:
            info = os.fstat(fd)
            directory_identity = (info.st_dev, info.st_ino)
        finally:
            os.close(fd)
        prefix = 'native-source-package-' + fingerprint
        claim = canonical(
            {
                'schema': 'kaori.automation.native_source_package_signing_attempt.v1',
                'scope': scope,
                'intent_fingerprint': fingerprint,
                'catalog_fingerprint': catalog_digest,
                'owner_public_key': root.hex(),
            }
        )
        records = {
            prefix + '.pending': (claim, 4096),
            prefix + '.installation.json': (bytes.fromhex(data['installation']), 4096),
            prefix + '.registry.json': (bytes.fromhex(data['registry']), 4096),
            prefix + '.verified': (digest.encode('ascii'), 64),
        }

        def current():
            fd = None
            try:
                if (
                    canonical(read_scope()) != canonical(scope)
                    or read_owner_key() != root
                    or read_intent() != review
                    or read_approval() != fingerprint
                    or read_catalog() != catalog_wire
                    or read_catalog_fingerprint() != catalog_digest
                    or not _time(intent['issued_at']) <= clock() < _time(intent['expires_at'])
                    or directory.resolve(strict=True) != directory
                ):
                    raise _deny()
                fd = owner.host_signer._directory_fd(directory)
                info, actual = os.fstat(fd), directory.lstat()
                if (
                    (info.st_dev, info.st_ino) != directory_identity
                    or (actual.st_dev, actual.st_ino) != directory_identity
                    or owner.host_signer._pin(fd) != root
                    or any(owner.host_signer._read(fd, name, limit) != raw for name, (raw, limit) in records.items())
                    or canonical(read_scope()) != canonical(scope)
                    or read_approval() != fingerprint
                ):
                    raise _deny()
                return digest
            except Exception:
                raise _deny() from None
            finally:
                if fd is not None:
                    os.close(fd)

        current()
        return current
    except Exception:
        raise _deny() from None
