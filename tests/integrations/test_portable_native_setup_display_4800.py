"""The portable web workspace receives only exact current public display status."""

import json
import os
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest


def canonical(row):
    return json.dumps(row, sort_keys=True, separators=(',', ':')).encode()


@pytest.fixture
def displayed(tmp_path):
    from scripts.devcontainer import portable_native_setup_display as display

    if os.geteuid() != 0:
        pytest.skip('Root-owned immutable public fixture required')
    now = datetime.now(UTC)
    project = 'kaori-dev-fresh-vscode-0123456789abcdef'
    scope = dict(
        project=project,
        cluster='11111111-1111-4111-8111-111111111111',
        source='a' * 40,
        image='sha256:' + 'b' * 64,
        connection_id=2,
        source_review_fingerprint='c' * 64,
        ee_digest='sha256:' + 'd' * 64,
    )
    root = tmp_path / project
    base = root / 'combined-independent-witness'
    scope_ref = sha256(canonical(scope)).hexdigest()
    active = base / 'source-active-selection' / scope_ref
    intent = 'e' * 64
    public = base / 'setup-status' / intent
    active.mkdir(parents=True)
    public.mkdir(parents=True)
    catalog = 'f' * 64
    status = dict(
        schema='kaori.automation.combined_native_setup_status.v1',
        scope=scope,
        intent_fingerprint=intent,
        package_fingerprint='1' * 64,
        installation_fingerprint='2' * 64,
        registry_fingerprint='3' * 64,
        policy_generation=None,
        registered=['independent_clock_reference'],
        unavailable=['dns_resolution', 'network_path_policy', 'privileged_identity'],
        issued_at=(now - timedelta(minutes=1)).isoformat(),
        expires_at=(now + timedelta(minutes=20)).isoformat(),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )
    selection = dict(
        schema='kaori.automation.native_source_active_selection.v1',
        scope=scope,
        catalog_fingerprint=catalog,
        predecessor_fingerprint=None,
        job_fingerprint=sha256(
            canonical(
                dict(
                    schema='kaori.automation.native_source_owner_renewal_job.v1',
                    operation='initial_enrollment',
                    scope=scope,
                    catalog_fingerprint=catalog,
                )
            )
        ).hexdigest(),
        intent_fingerprint=intent,
        package_fingerprint='1' * 64,
        status_fingerprint=sha256(canonical(status)).hexdigest(),
        execution_authorized=False,
        mutation_authorized=False,
        full_preflight_verified=False,
    )

    def write(path, body):
        path.chmod(0o644) if path.exists() else None
        path.write_bytes(canonical(body))
        path.chmod(0o444)

    write(public / 'status.json', status)
    write(active / ('record-' + catalog + '.json'), selection)
    write(active / 'active.json', selection)
    return display, root, scope, now, active, public, selection, status, write


def read(f, **changes):
    display, root, scope, now, *_ = f
    args = {k: scope[k] for k in ('project', 'cluster', 'source', 'image')}
    args.update(changes)
    return display.native_setup_display_fragment(root, now=now, **args)


def test_one_exact_current_status_read_only_no_private_mount(displayed):
    display, root, scope, now, active, public, selection, *_ = displayed
    row = read(displayed)
    volumes = row['services']['workspace']['volumes']
    assert len(volumes) == 1
    assert volumes[0] == dict(
        type='volume',
        source='kaori_portable_state',
        target='/run/kaori/combined-native-setup-status',
        read_only=True,
        volume=dict(
            nocopy=True,
            subpath=scope['project'] + '/combined-independent-witness/setup-status/' + selection['intent_fingerprint'],
        ),
    )
    assert set(row['services']) == {'workspace'}
    assert set(row['volumes']) == {'kaori_portable_state'}


@pytest.mark.parametrize('changed', ['source', 'image', 'cluster'])
def test_stale_deployment_does_not_mount(displayed, changed):
    values = {'source': '6' * 40, 'image': 'sha256:' + '6' * 64, 'cluster': '22222222-2222-4222-8222-222222222222'}
    assert read(displayed, **{changed: values[changed]}) is None


@pytest.mark.parametrize('fault', ['digest', 'pointer', 'writable', 'symlink', 'flag', 'extra'])
def test_changed_or_unqualified_public_projection_refuses(displayed, fault):
    _, _, _, _, active, public, selection, status, write = displayed
    if fault == 'digest':
        write(public / 'status.json', dict(status, registry_fingerprint='7' * 64))
    elif fault == 'pointer':
        write(active / 'active.json', dict(selection, package_fingerprint='7' * 64))
    elif fault == 'writable':
        (public / 'status.json').chmod(0o644)
    elif fault == 'symlink':
        (public / 'status.json').rename(public / 'other.json')
        (public / 'status.json').symlink_to('other.json')
    elif fault == 'flag':
        status['execution_authorized'] = True
        selection['status_fingerprint'] = sha256(canonical(status)).hexdigest()
        write(public / 'status.json', status)
        write(active / 'active.json', selection)
        write(active / ('record-' + selection['catalog_fingerprint'] + '.json'), selection)
    elif fault == 'extra':
        (public / 'unreviewed').write_text('extra')
    with pytest.raises(ValueError):
        read(displayed)


def test_expired_status_does_not_mount(displayed):
    display, root, scope, _, _, _, _, status, _ = displayed
    expected = {k: scope[k] for k in ('project', 'cluster', 'source', 'image')}
    assert (
        display.native_setup_display_fragment(root, now=datetime.fromisoformat(status['expires_at']), **expected)
        is None
    )


def test_two_current_connection_scopes_are_ambiguous(displayed):
    _, root, scope, _, _, _, selected, status, write = displayed
    other_scope = dict(scope, connection_id=3)
    reference = sha256(canonical(other_scope)).hexdigest()
    active = root / 'combined-independent-witness' / 'source-active-selection' / reference
    intent = '9' * 64
    public = root / 'combined-independent-witness' / 'setup-status' / intent
    active.mkdir(parents=True)
    public.mkdir(parents=True)
    body = dict(status, scope=other_scope, intent_fingerprint=intent)
    other = dict(
        selected,
        scope=other_scope,
        intent_fingerprint=intent,
        status_fingerprint=sha256(canonical(body)).hexdigest(),
        job_fingerprint=sha256(
            canonical(
                dict(
                    schema='kaori.automation.native_source_owner_renewal_job.v1',
                    operation='initial_enrollment',
                    scope=other_scope,
                    catalog_fingerprint=selected['catalog_fingerprint'],
                )
            )
        ).hexdigest(),
    )
    write(public / 'status.json', body)
    write(active / ('record-' + other['catalog_fingerprint'] + '.json'), other)
    write(active / 'active.json', other)
    with pytest.raises(ValueError):
        read(displayed)
