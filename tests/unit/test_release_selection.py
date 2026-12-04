import json
import subprocess

import pytest

from scripts.setup import release_selection as release

TAG = 'v1.2.3'
SOURCE = 'a' * 40
TARGET = 'b' * 40
DIGEST = 'sha256:' + 'c' * 64
IMAGE = 'ghcr.io/oxy7o/kaori'


def fixture():
    metadata = dict(tag_name=TAG, target_commitish=TARGET, draft=False, prerelease=False,
                    published_at='2026-01-01T00:00:00Z', assets=[
                        dict(name=name, state='uploaded', browser_download_url=f'{release.DOWNLOAD}/{TAG}/{name}')
                        for name in release.ASSETS
                    ])
    manifest = dict(schema_version=2, version=TAG[1:], release_sha=TARGET, accepted_rc=TAG + '-rc.1',
                    source_sha=SOURCE, image=IMAGE, digest=DIGEST, build_date='2026-01-01', rebuild=False,
                    supply_chain={name: dict(verified=True, verification_sha256=DIGEST)
                                  for name in ('sbom', 'provenance', 'signature')})
    manifest['supply_chain']['sbom']['predicate_type'] = 'https://spdx.dev/Document'
    manifest['supply_chain']['provenance']['predicate_type'] = 'https://slsa.dev/provenance/v1'
    desc = dict(purpose='isolated-qualification', source=SOURCE,
                release_plan=dict(release=TAG, image=IMAGE + '@' + DIGEST,
                                  **{key: 'registry.invalid/' + key + '@' + DIGEST
                                     for key in ('postgres_image', 'redis_image', 'provider_image')}))
    return metadata, manifest, desc


def test_latest_and_exact_release_resolution():
    meta, _, _ = fixture()
    calls = []

    def read(url, _limit):
        calls.append(url)
        return json.dumps(meta).encode()

    assert release.select_release(None, read) == (TAG, TARGET)
    assert release.select_release(TAG, read) == (TAG, TARGET)
    assert calls == [release.API + '/latest', release.API + '/tags/' + TAG]
    with pytest.raises(ValueError):
        release.select_release('v1.2.3-rc.1', read)
    with pytest.raises(ValueError):
        release.select_release('v1.2.4', read)
    meta['draft'] = True
    with pytest.raises(ValueError):
        release.select_release(None, read)
    meta['draft'] = False
    meta['prerelease'] = True
    with pytest.raises(ValueError):
        release.select_release(None, read)
    meta['prerelease'] = False
    meta['assets'].pop()
    with pytest.raises(ValueError):
        release.select_release(None, read)


def test_manifest_and_safe_download_boundaries():
    _, manifest, _ = fixture()
    assert release.release_identity(manifest, TAG, TARGET) == (SOURCE, IMAGE + '@' + DIGEST)
    for key, value in [('release_sha', 'd' * 40), ('digest', 'latest'), ('rebuild', True), ('image', 'docker.io/personal/kaori')]:
        invalid = {**manifest, key: value}
        with pytest.raises(ValueError):
            release.release_identity(invalid, TAG, TARGET)
    for url in ('http://github.com/x', 'https://evil.invalid/x', 'https://github.com@evil.invalid/x'):
        with pytest.raises(ValueError):
            release.safe_url(url)


def test_signature_checks_precede_signed_installer_execution(tmp_path):
    meta, manifest, desc = fixture()
    calls = []

    def read(url, _limit):
        if url.startswith(release.API):
            return json.dumps(meta).encode()
        if url.endswith('/' + release.MANIFEST):
            return json.dumps(manifest).encode()
        return b'fixture'

    def run(args, **_kwargs):
        calls.append(args)
        return json.dumps(desc).encode() if args[0] == 'bash' else b''

    plan = release.verified_bundle(tmp_path, TAG, read, run)
    assert plan['source'] == SOURCE and plan['release'] == TAG
    assert [call[:2] for call in calls[:-1]] == [['cosign', 'verify-blob']] * 2 + [
        ['cosign', 'verify'], ['cosign', 'verify-attestation'], ['cosign', 'verify-attestation']]
    assert calls[-1][0] == 'bash' and calls[-1][-1] == '--describe'
    desc['release_plan']['release'] = 'v1.2.4'
    with pytest.raises(ValueError):
        release.verified_bundle(tmp_path, TAG, read, run)
    calls.clear()

    def rejected(args, **_kwargs):
        calls.append(args)
        raise subprocess.CalledProcessError(1, args)

    with pytest.raises(subprocess.CalledProcessError):
        release.verified_bundle(tmp_path, TAG, read, rejected)
    assert len(calls) == 1 and calls[0][:2] == ['cosign', 'verify-blob']


def test_launcher_syntax_and_help(tmp_path):
    path = tmp_path / 'install.sh'
    release.build_launcher(path)
    subprocess.run(['bash', '-n', str(path)], check=True)
    result = subprocess.check_output(['bash', str(path), '--help'], text=True)
    assert '--version' in result and '--qualification' in result and '--check' in result


@pytest.mark.parametrize('web', [False, True])
def test_qualification_handoff_preserves_original_private_terminal(tmp_path, monkeypatch, web):
    import sys

    class Terminal:
        def isatty(self):
            return True

    terminal = Terminal()
    monkeypatch.setattr(sys, 'stdin', terminal)
    monkeypatch.setattr(sys, 'stdout', terminal)
    monkeypatch.setattr(sys, 'stderr', terminal)
    monkeypatch.setattr(release.os, 'geteuid', lambda: 0)
    if web:
        from types import SimpleNamespace

        monkeypatch.setenv('SUDO_USER', 'operator')
        monkeypatch.setattr(release.pwd, 'getpwnam', lambda _name: SimpleNamespace(pw_uid=1000))
    calls = []
    monkeypatch.setattr(release.subprocess, 'run', lambda args, **kwargs: calls.append((args, kwargs)))
    plan = dict(source=SOURCE, purpose='isolated-qualification')
    release.qualification_handoff(tmp_path, plan, web)
    expected = ['bash', str(tmp_path / release.INSTALLER), '--qualification']
    if web:
        expected.append('--web')
    assert calls == [(expected, {'stdin': terminal, 'check': True})]
    calls.clear()
    with pytest.raises(ValueError, match='Verified qualification installer identity'):
        release.qualification_handoff(tmp_path, {**plan, 'purpose': 'product'}, web)
    assert calls == []


def test_installed_cli_handoff_retains_external_customer_input(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(release, 'qualification_operator', lambda _web: '')
    answers = iter(('kaori-app-uat-example', 'kaori.example.org', 'admin@example.org',
                    'external', '/root/dba', '/root/customer.env'))
    monkeypatch.setattr('builtins.input', lambda _prompt: next(answers))
    calls = []
    monkeypatch.setattr(release.subprocess, 'run', lambda args, **kwargs: calls.append(args))
    monkeypatch.setattr(release.subprocess, 'check_output', lambda *a, **kw:
                        '\n'.join((SOURCE, TAG, IMAGE + '@' + DIGEST, 'postgres', 'redis', 'provider')))
    release.installed_qualification_handoff(Path('/opt/kaori/installers') / SOURCE, SOURCE, False)
    assert calls[0][-4:] == ['--external-postgres-input-dir', '/root/dba', '--customer-env', '/root/customer.env']


def test_upgrade_discovery_never_claims_compatibility_or_downgrades():
    selected = dict(release=TAG, source=SOURCE, image=IMAGE + '@' + DIGEST)
    assert release.upgrade_status(TAG, SOURCE, selected['image'], selected) == 'ALREADY_CURRENT'
    assert release.upgrade_status('v1.2.2', SOURCE, selected['image'], selected) == 'UPDATE_AVAILABLE_COMPATIBILITY_NOT_VERIFIED'
    assert release.upgrade_status(TAG + '-rc.1', SOURCE, selected['image'], selected) == 'UPDATE_AVAILABLE_COMPATIBILITY_NOT_VERIFIED'
    assert release.upgrade_status('v2.0.0', SOURCE, selected['image'], selected) == 'DOWNGRADE_REFUSED'
    with pytest.raises(ValueError):
        release.upgrade_status(TAG, 'd' * 40, selected['image'], selected)


def test_local_handoff_refuses_unbound_before_execution(monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(release, 'qualification_operator', lambda _web: '')
    monkeypatch.setattr(release.subprocess, 'check_output', lambda *a, **kw: 'unbound\n')
    calls = []
    monkeypatch.setattr(release.subprocess, 'run', lambda *a, **kw: calls.append(a))
    with pytest.raises(ValueError, match='Pinned installation plan'):
        release.installed_qualification_handoff(Path('/opt/kaori/installers') / SOURCE, SOURCE, False)
    assert calls == []
