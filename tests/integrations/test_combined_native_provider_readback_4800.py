"""Tests for fixed, independently mounted provider receipts; no live source."""

from hashlib import sha256
from pathlib import Path

import pytest
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_combined_native_witness_producer_4800 import provider_wires
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _TARGETS

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_provider_readback as reader
from scripts.devcontainer import combined_native_witness_installer as installer


@pytest.fixture
def mounted(prepared, monkeypatch, tmp_path):
    dirs = {purpose: tmp_path / purpose for purpose in reader.PROVIDER_PATHS}
    for path in dirs.values():
        path.mkdir()
    monkeypatch.setattr(reader, 'PROVIDER_PATHS', dirs)
    monkeypatch.setattr(reader, '_require_mount', lambda project, purpose: None)
    monkeypatch.setattr(
        reader,
        'list_authority_files',
        lambda directory, prefix, max_matches: tuple(
            sorted(p.name for p in directory.iterdir() if p.name.startswith(prefix))
        ),
    )
    monkeypatch.setattr(
        reader,
        'read_authority_file',
        lambda directory, name, max_bytes=16384: (
            (directory / name).read_bytes() if (directory / name).is_file() else None
        ),
    )
    f = prepared
    for purpose, wire in provider_wires(f).items():
        prefix = 'attempt-' + f['binding'].attempt_nonce
        manifest = {
            'schema': reader.RECEIPT_SCHEMA,
            'purpose': purpose,
            'binding': f['binding'].statement(),
            'context_fingerprint': f['context'].fingerprint(_TARGETS),
            'result_fingerprint': sha256(f['result']).hexdigest(),
            'provider_authority_ref': f['refs']['provider:' + purpose],
            'receipt_fingerprint': sha256(wire).hexdigest(),
            'receipt_bytes': len(wire),
        }
        (dirs[purpose] / (prefix + '.json')).write_bytes(canonical_statement(manifest))
        for i, off in enumerate(range(0, len(wire), 16384)):
            (dirs[purpose] / f'{prefix}-part-{i:02d}.bin').write_bytes(wire[off : off + 16384])
    return f, dirs


def read(f, purpose):
    return reader.read_native_provider_receipt(
        installation=f['installation'],
        purpose=purpose,
        binding=f['binding'],
        context_fingerprint=f['context'].fingerprint(_TARGETS),
        result_fingerprint=sha256(f['result']).hexdigest(),
    )


def test_four_purpose_mount_contract_and_exact_receipts(mounted):
    f, dirs = mounted
    mounts = installer.native_witness_mounts(f['scope'].project, 'provider-reader')
    assert len(mounts) == 4 and all('readonly' in m for m in mounts)
    assert len({m.split('target=')[1] for m in mounts}) == 4
    assert all(read(f, purpose) == wire for purpose, wire in provider_wires(f).items())
    assert not installer.native_witness_mounts(f['scope'].project, 'passive-worker')
    for path in dirs['dns_resolution'].iterdir():
        path.unlink()
    assert read(f, 'dns_resolution') is None


@pytest.mark.parametrize(
    'fault',
    [
        'orphan',
        'wrong-digest',
        'different-purpose',
        'extra-part',
        'noncanonical',
        'missing-part',
        'foreign-result',
        'drift',
    ],
)
def test_malformed_or_partial_receipt_refused(mounted, monkeypatch, fault):
    f, dirs = mounted
    path = dirs['dns_resolution']
    manifest = next(path.glob('*.json'))
    part = next(path.glob('*.bin'))
    import json

    meta = json.loads(manifest.read_bytes())
    if fault == 'orphan':
        manifest.unlink()
    elif fault == 'missing-part':
        part.unlink()
    elif fault == 'extra-part':
        (path / (part.name.replace('00', '99'))).write_bytes(b'bad')
    elif fault == 'wrong-digest':
        part.write_bytes(b'x' * len(part.read_bytes()))
    elif fault == 'different-purpose':
        meta['purpose'] = 'privileged_identity'
        manifest.write_bytes(canonical_statement(meta))
    elif fault == 'noncanonical':
        manifest.write_bytes(manifest.read_bytes() + b' ')
    elif fault == 'foreign-result':
        meta['result_fingerprint'] = 'a' * 64
        manifest.write_bytes(canonical_statement(meta))
    else:
        original = reader.read_authority_file
        reads = 0

        def changed(directory, name, max_bytes=16384):
            nonlocal reads
            if name == manifest.name:
                reads += 1
                if reads > 1:
                    return b'changed'
            return original(directory, name, max_bytes=max_bytes)

        monkeypatch.setattr(reader, 'read_authority_file', changed)
    with pytest.raises(AutomationPilotDenied):
        read(f, 'dns_resolution')


def test_unmounted_provider_does_not_mean_genuine_absence(prepared, monkeypatch):
    monkeypatch.setattr(
        reader, 'PROVIDER_PATHS', {p: Path('/not-an-installed-provider/' + p) for p in reader.PROVIDER_PATHS}
    )
    with pytest.raises(AutomationPilotDenied):
        read(prepared, 'dns_resolution')


def test_explicit_absent_pin_accepts_only_empty_protected_mount(mounted):
    from test_combined_native_provider_registration_4800 import installed

    f, dirs = mounted
    installation, _ = installed(f, ())
    absent = {**f, 'installation': installation}
    with pytest.raises(AutomationPilotDenied):
        read(absent, 'dns_resolution')
    for file in dirs['dns_resolution'].iterdir():
        file.unlink()
    assert read(absent, 'dns_resolution') is None
