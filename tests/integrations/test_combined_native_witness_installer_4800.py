"""Integrated public installer and create-only publication fixture; no actual X300 mount."""

import os
from dataclasses import replace
from datetime import timedelta

import pytest
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_combined_native_witness_producer_4800 import produce
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture
from test_remote_technical_signed_handoff_4800 import _END, _NOW, _TARGETS

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_witness_installer as installer


@pytest.fixture
def public(prepared):
    f = prepared
    out = produce(f)
    publication = installer.prepare_native_witness_publication(
        installation=f['installation'],
        produced=out,
        context=f['context'],
        binding=f['binding'],
        targets=_TARGETS,
        result_wire=f['result'],
        root_key=f['root'].public_key(),
        receipt_wire=f['receipt'],
        not_before=_NOW,
        not_after=_END,
        clock=lambda: _NOW + timedelta(seconds=3),
        read_current=lambda: f['installation'],
        excluded_keys=f['excluded'],
    )
    return f, publication


def test_native_writer_mounts_are_role_separated_and_exact_project(public):
    f, _ = public
    p = f['scope'].project
    authority = installer.native_witness_mounts(p, 'authority-writer')
    evidence = installer.native_witness_mounts(p, 'evidence-writer')
    owner = installer.native_witness_mounts(p, 'result-owner', policy_generation='a' * 64)
    worker = installer.native_witness_mounts(p, 'passive-worker')
    assert (
        len(authority) == 2
        and authority[0].endswith('/run/kaori/combined-independent-witness-authority-writer')
        and 'readonly' not in authority[0]
    )
    assert 'readonly' in authority[1]
    assert len(evidence) == 1 and evidence[0].endswith('/run/kaori/combined-independent-witness-evidence-writer')
    assert len(owner) == 3 and all('readonly' in m and p in m for m in owner)
    assert not worker
    with pytest.raises(AutomationPilotDenied):
        installer.native_witness_mounts('wrong', 'authority-writer')


@pytest.fixture
def directories(tmp_path, monkeypatch):
    dirs = {role: tmp_path / role for role in ('authority', 'evidence', 'policy')}
    for path in dirs.values():
        path.mkdir()

    def op(project, role, policy_generation=None):
        return os.open(dirs[role], os.O_RDONLY | os.O_DIRECTORY)

    monkeypatch.setattr(installer, '_open_writer', op)
    monkeypatch.setattr(
        installer,
        'list_authority_files',
        lambda path, prefix, max_matches: tuple(
            sorted(p.name for p in dirs['evidence'].iterdir() if p.name.startswith(prefix))
        ),
    )
    monkeypatch.setattr(
        installer,
        'read_authority_file',
        lambda path, name, max_bytes=16384: (
            (dirs['evidence'] / name).read_bytes() if (dirs['evidence'] / name).is_file() else None
        ),
    )
    return dirs


def test_automatic_installer_and_publisher_create_once_reconcile_without_overwriting(public, directories):
    f, p = public
    project = f['scope'].project

    def current():
        return p

    installer.install_native_public_root(
        f['installation'],
        'authority',
        clock=lambda: _NOW + timedelta(seconds=1),
        read_current=lambda: f['installation'],
    )
    installer.install_native_public_root(
        f['installation'],
        'policy',
        policy_generation='a' * 64,
        clock=lambda: _NOW + timedelta(seconds=1),
        read_current=lambda: f['installation'],
    )
    assert (directories['authority'] / 'root.pub').read_bytes() == f['pins']['appointment'].public_key
    assert (directories['policy'] / 'policy-root.pub').read_bytes() == f['pins']['dns-policy'].public_key
    assert installer.publish_native_witness_evidence(project, p, read_current=current) == 'published'
    assert installer.publish_native_witness_authority(project, p, read_current=current) == 'published'
    original = {
        k: (v.read_bytes(), v.stat().st_mtime_ns)
        for k, v in [(str(x), x) for d in directories.values() for x in d.iterdir()]
    }
    assert installer.publish_native_witness_evidence(project, p, read_current=current) == 'already-recorded'
    assert installer.publish_native_witness_authority(project, p, read_current=current) == 'already-recorded'
    assert original == {
        str(x): (x.read_bytes(), x.stat().st_mtime_ns) for d in directories.values() for x in d.iterdir()
    }


@pytest.mark.parametrize(
    'fault', ['partial-evidence', 'foreign-root', 'missing-evidence', 'changed-current', 'partial-authority']
)
def test_incomplete_or_different_publication_fails_closed_without_retry(public, directories, fault):
    f, p = public
    project = f['scope'].project
    installer.install_native_public_root(
        f['installation'],
        'authority',
        clock=lambda: _NOW + timedelta(seconds=1),
        read_current=lambda: f['installation'],
    )

    def current():
        return p

    if fault == 'partial-evidence':
        name, raw = p.evidence_files[0]
        (directories['evidence'] / name).write_bytes(b'foreign')
        with pytest.raises(AutomationPilotDenied):
            installer.publish_native_witness_evidence(project, p, read_current=current)
        assert (directories['evidence'] / name).read_bytes() == b'foreign'
        return
    if fault == 'foreign-root':
        (directories['authority'] / 'root.pub').chmod(0o644)
        (directories['authority'] / 'root.pub').write_bytes(b'x' * 32)
    if fault == 'changed-current':

        def current():
            return None

    if fault not in ('missing-evidence', 'changed-current'):
        installer.publish_native_witness_evidence(project, p, read_current=lambda: p)
    if fault == 'partial-authority':
        name, raw = p.authority_files[0]
        (directories['authority'] / name).write_bytes(raw)
    with pytest.raises(AutomationPilotDenied):
        installer.publish_native_witness_authority(project, p, read_current=current)
    assert not (directories['authority'] / p.authority_files[-1][0]).exists()


def test_publication_refuses_caller_changed_summary(public, prepared):
    f, p = public
    out = produce(prepared)
    with pytest.raises(AutomationPilotDenied):
        installer.prepare_native_witness_publication(
            installation=f['installation'],
            produced=replace(out, summary={**out.summary, 'execution_authorized': True}),
            context=f['context'],
            binding=f['binding'],
            targets=_TARGETS,
            result_wire=f['result'],
            root_key=f['root'].public_key(),
            receipt_wire=f['receipt'],
            not_before=_NOW,
            not_after=_END,
            clock=lambda: _NOW + timedelta(seconds=3),
            read_current=lambda: f['installation'],
            excluded_keys=f['excluded'],
        )


def test_new_dns_policy_generation_is_immutable_and_ready_without_manual_signing(public, directories):
    from dataclasses import asdict
    from hashlib import sha256

    from app.common.credential_version_proof import canonical_statement

    f, _publication = public
    base = replace(f['context'], dns_policy_ref=None, dns_requirements=())
    payload = {
        'schema': 'kaori.automation.combined_provider_dns_policy.v1',
        'purpose': 'independently_reviewed_provider_dns_policy',
        'connection_id': base.connection_id,
        'base_context_fingerprint': base.fingerprint(_TARGETS),
        'provider_policy_ref': 'b' * 64,
        'requirements': [asdict(r) for r in sorted(f['context'].dns_requirements, key=lambda r: (r.asset_id, r.name))],
        'issued_at': _NOW.isoformat(),
        'expires_at': _END.isoformat(),
        'execution_authorized': False,
        'mutation_authorized': False,
    }
    signature = f['keys']['dns-policy'].sign(canonical_statement(payload))
    wire = canonical_statement({'payload': payload, 'signature': signature.hex()})
    digest = sha256(wire).hexdigest()
    installer.install_native_public_root(
        f['installation'],
        'policy',
        policy_generation=digest,
        clock=lambda: _NOW + timedelta(seconds=1),
        read_current=lambda: f['installation'],
    )
    args = dict(
        installation=f['installation'],
        base_context=base,
        targets=_TARGETS,
        wire=wire,
        expected_fingerprint=digest,
        scope_expires_at=_END,
        clock=lambda: _NOW + timedelta(seconds=1),
        read_current=lambda: f['installation'],
        read_provider_policy=lambda: (wire, digest),
    )
    assert installer.publish_native_dns_policy(**args) == 'published'
    assert installer.publish_native_dns_policy(**args) == 'already-recorded'
    assert (directories['policy'] / f'connection-{base.connection_id}-pin').read_bytes() == digest.encode()
    assert (
        'policy/' + digest
        in installer.native_witness_mounts(f['scope'].project, 'result-owner', policy_generation=digest)[-1]
    )
    with pytest.raises(AutomationPilotDenied):
        installer.publish_native_dns_policy(**{**args, 'read_provider_policy': lambda: (b'changed', digest)})
