"""Disposable Docker read-only source-identity mount qualification, fixture only."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_source_identity as reader
from scripts.devcontainer.combined_native_installation_package import NativeProviderSource
from scripts.devcontainer.combined_native_witness_producer import NativePublicPin
from tests.integrations.combined_native_installation_delivery_fixture_4800 import _END, _NOW, _SCOPE

P = 'dns_resolution'
CATALOG = 'c' * 64


def prepare(*, enrollment=False):
    root = Path('/fixture')
    signer = Ed25519PrivateKey.generate()
    pin = NativePublicPin(signer.public_key().public_bytes_raw(), '1' * 64)
    payload = {
        'schema': reader.SCHEMA,
        'scope': asdict(_SCOPE),
        'purpose': P,
        'source_fingerprint': '2' * 64,
        'catalog_fingerprint': CATALOG,
        'public_key': pin.public_key.hex(),
        'authority_ref': pin.authority_ref,
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    for purpose in PURPOSES:
        directory = root / reader._subpath(_SCOPE, purpose, CATALOG)
        directory.mkdir(parents=True, mode=0o755)
        if purpose == P:
            raw = canonical_statement(
                {
                    'payload': payload,
                    'signature': signer.sign(canonical_statement(payload)).hex(),
                }
            )
            if not enrollment:
                file = directory / reader.FILE
                file.write_bytes(raw)
                file.chmod(0o444)
                marker = directory / reader.COMMIT
                marker.write_bytes(reader._commit_bytes(raw))
                marker.chmod(0o444)
    catalog = root / 'catalog'
    catalog.mkdir()
    if enrollment:
        (catalog / 'signed-source.json').write_bytes(raw)
    (catalog / 'public.json').write_bytes(
        canonical_statement(
            {
                'public_key': pin.public_key.hex(),
                'authority_ref': pin.authority_ref,
                'source_fingerprint': payload['source_fingerprint'],
            }
        )
    )
    print(json.dumps(reader.source_identity_mounts(_SCOPE, CATALOG)))


def check(mode):
    metadata = json.loads(Path('/fixture/public.json').read_bytes())
    pin = NativePublicPin(bytes.fromhex(metadata['public_key']), metadata['authority_ref'])
    source = NativeProviderSource(P, pin, metadata['source_fingerprint'])
    expectations = {
        p: reader.NativeProviderExpectation(
            _SCOPE, p, 'registered' if p == P else 'unavailable', source if p == P else None, CATALOG
        )
        for p in PURPOSES
    }
    ports = dict(
        scope=_SCOPE,
        read_scope=lambda: _SCOPE,
        read_expectation=expectations.get,
        read_native_pin=lambda role: pin if role == 'provider:' + P else None,
        clock=lambda: _NOW + timedelta(seconds=1),
        excluded_keys=(),
    )
    if mode in ('publish', 'write-refuse'):
        wire = Path('/fixture/signed-source.json').read_bytes()
        if mode == 'publish':
            assert reader.publish_native_source_identity(wire, purpose=P, **ports) == 'published'
            assert reader.publish_native_source_identity(wire, purpose=P, **ports) == 'already-recorded'
            print('NATIVE_SOURCE_IDENTITY_PUBLICATION=PASS; create-only signed fixture')
        else:
            try:
                reader.publish_native_source_identity(wire, purpose=P, **ports)
            except AutomationPilotDenied:
                print('NATIVE_SOURCE_IDENTITY_WRITER_REFUSAL=PASS')
            else:
                raise RuntimeError('Invalid writer mount accepted')
        return
    read = reader.bind_native_provider_source_reader(**ports)
    if mode == 'read':
        assert read(P) == source
        assert all(read(p) is None for p in PURPOSES - {P})
        print('NATIVE_SOURCE_IDENTITY_MOUNT=PASS; one registered, three explicitly unavailable; public fixture only')
    elif mode == 'refuse':
        try:
            read(P)
        except AutomationPilotDenied:
            print('NATIVE_SOURCE_IDENTITY_MOUNT_REFUSAL=PASS')
        else:
            raise RuntimeError('Invalid source mount accepted')
    else:
        raise RuntimeError('Unknown fixture operation')


if __name__ == '__main__':
    if len(sys.argv) != 3 or re.fullmatch(r'kaori-source-fixture-[0-9a-f]{12}', sys.argv[2]) is None:
        raise SystemExit('Disposable fixture only')
    reader.VOLUME = sys.argv[2]
    if sys.argv[1] in ('prepare', 'prepare-enrollment'):
        prepare(enrollment=sys.argv[1] == 'prepare-enrollment')
    else:
        check(sys.argv[1])
