"""The stock host creates only exact public leaf directories and checks mounts."""

import pytest

from app.infrastructure_automation.remote_combined_technical_witness_authority import PURPOSES
from scripts.devcontainer.combined_native_witness_installer import native_witness_mounts


@pytest.fixture
def plan():
    scope = dict(
        project='kaori-dev-fresh-vscode-' + 'a' * 16,
        cluster='11111111-1111-4111-8111-111111111111',
        source='b' * 40,
        image='sha256:' + 'c' * 64,
        connection_id=2,
        source_review_fingerprint='d' * 64,
        ee_digest='sha256:' + 'e' * 64,
    )
    roles = {
        r: list(native_witness_mounts(scope['project'], r))
        for r in (
            'authority-writer',
            'evidence-writer',
            'result-owner',
            'provider-reader',
            'passive-worker',
            'provider-writer:independent_clock_reference',
        )
    }
    roles['coordinator'] = roles['provider-reader'] + roles['result-owner']
    return scope, roles


def test_exact_role_plan_uses_only_public_leaves(plan):
    from scripts.devcontainer import combined_native_setup_host_mounts as mounts

    scope, roles = plan
    observed = mounts.qualify_public_role_plan(scope, roles)
    assert observed == roles
    leaves = mounts.public_role_leaves(scope, observed)
    assert leaves == {'authority', 'evidence', *('providers/' + p for p in PURPOSES)}
    assert all('identities' not in x and 'source-owner' not in x for x in leaves)


@pytest.mark.parametrize(
    'fault', ['extra', 'writable', 'foreign', 'missing', 'extra_provider', 'private', 'wrong_target', 'order']
)
def test_role_plan_denied_before_any_directory_or_container(plan, fault):
    from scripts.devcontainer import combined_native_setup_host_mounts as mounts

    scope, roles = plan
    if fault == 'extra':
        roles['passive-worker'] = roles['provider-reader'][:1]
    elif fault == 'writable':
        roles['provider-reader'][0] = roles['provider-reader'][0].removesuffix(',readonly')
    elif fault == 'foreign':
        roles['evidence-writer'][0] = roles['evidence-writer'][0].replace(
            scope['project'], 'kaori-dev-fresh-vscode-' + 'f' * 16
        )
    elif fault == 'missing':
        roles.pop('authority-writer')
    elif fault == 'extra_provider':
        roles['provider-writer:dns_resolution'] = list(
            native_witness_mounts(scope['project'], 'provider-writer:dns_resolution')
        )
    elif fault == 'private':
        roles['evidence-writer'][0] = roles['evidence-writer'][0].replace(
            '/combined-independent-witness/evidence,', '/combined-independent-witness/source-owner-job/secret,'
        )
    elif fault == 'wrong_target':
        roles['evidence-writer'][0] = roles['evidence-writer'][0].replace('target=', 'target=/tmp')
    elif fault == 'order':
        roles['coordinator'].reverse()
    with pytest.raises(ValueError):
        mounts.qualify_public_role_plan(scope, roles)


def test_root_claim_and_role_probe_no_network_or_private_mount(plan):
    from scripts.devcontainer import combined_native_setup_host_mounts as mounts

    scope, roles = plan
    cmd = mounts.directory_claim_command(scope, 'installation/' + '1' * 64, device=12, inode=34)
    assert cmd[cmd.index('--network') + 1] == 'none' and cmd[cmd.index('--cap-add') + 1] == 'CHOWN'
    assert cmd.count('--mount') == 1 and '--read-only' in cmd
    assert (
        'volume-subpath=' + scope['project'] + '/combined-independent-witness/installation/' + '1' * 64
        in cmd[cmd.index('--mount') + 1]
    )
    with pytest.raises(ValueError):
        mounts.directory_claim_command(scope, 'source-owner-job/' + '1' * 64, device=12, inode=34)
    for role, rows in roles.items():
        cmd = mounts.role_probe_command(scope, role, roles)
        assert cmd[cmd.index('--network') + 1] == 'none' and '--cap-add' not in cmd and '--read-only' in cmd
        assert [cmd[i + 1] for i, arg in enumerate(cmd) if arg == '--mount'] == rows
        assert all('docker.sock' not in row for row in rows)
        assert cmd[cmd.index('--user') + 1] == ('0:0' if any(',readonly' not in m for m in rows) else '1000:1000')


def test_source_generation_directories_are_exact_scope_and_catalog(plan):
    from datetime import UTC, datetime, timedelta
    from hashlib import sha256

    from scripts.devcontainer import combined_native_setup_host_mounts as mounts
    from scripts.devcontainer.combined_native_setup_launch import PURPOSES, canonical

    scope, _ = plan
    now = datetime.now(UTC)
    wire = b'fixture catalog public only'
    request = dict(
        scope=scope,
        phase='prepare-package',
        catalog_wire=wire.hex(),
        catalog_fingerprint=sha256(wire).hexdigest(),
        predecessor_fingerprint=None,
        predecessor_wire=None,
        issued_at=now.isoformat(),
        expires_at=(now + timedelta(minutes=5)).isoformat(),
        intent_fingerprint=None,
        package_fingerprint=None,
        package_wire=None,
    )
    ref = sha256(canonical(scope)).hexdigest()
    catalog = request['catalog_fingerprint']
    expected = {f'source-identity/{ref}/{catalog}/{p}' for p in PURPOSES}
    initial = sha256(
        canonical(
            dict(
                schema='kaori.automation.native_source_owner_renewal_job.v1',
                operation='initial_enrollment',
                scope=scope,
                catalog_fingerprint=catalog,
            )
        )
    ).hexdigest()
    expected |= {f'source-owner-job/{ref}/{initial}', f'source-active-selection/{ref}'}
    assert set(mounts.source_generation_leaves(request)) == expected
    assert all(mounts._leaf(p) for p in expected)
    with pytest.raises(ValueError):
        mounts.source_generation_leaves(dict(request, phase='publish-package'))
    assert not mounts._leaf(f'source-identity/{ref}/{catalog}/other')
