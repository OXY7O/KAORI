"""Local installer must rederive the candidate and use its pinned public key."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('bad_pin', [False, True])
def test_intake_rederives_candidate_and_uses_protected_pin(monkeypatch, bad_pin):
    from scripts.devcontainer import inventory_enrollment_intake as stage

    seen = []
    public = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    monkeypatch.setattr(stage, 'read_authority_file', lambda *a, **k: b'invalid' if bad_pin else public.hex().encode())
    monkeypatch.setattr(stage, 'prepare_candidate', lambda **kwargs: seen.append(kwargs) or {'fresh': True})

    def verify(candidate, decision, *, verification_key, **_):
        assert candidate == {'fresh': True}
        assert decision == {'signed': True}
        assert verification_key.public_bytes_raw() == public
        return {'intake': True}

    monkeypatch.setattr(stage, 'verify_local_enrollment_decision', verify)
    kwargs = dict(target='local', source='sha', image='image', cluster='cluster', now=datetime.now(UTC))
    payload = (
        b'{"connection":2,"provider":1,"requester":3,"review_event":4,"public_pem":"pub","decision":{"signed":true}}'
    )
    if bad_pin:
        with pytest.raises(ValueError):
            stage.materialize_intake(payload, **kwargs)
        assert not seen
        return
    assert stage.materialize_intake(payload, **kwargs) == {'intake': True}
    assert seen[0] == dict(kwargs, connection=2, provider=1, requester=3, review_event=4, public_pem='pub')
    with pytest.raises(ValueError):
        stage.materialize_intake(payload.replace(b'"connection":2', b'"connection":2,"connection":3'), **kwargs)


def test_lifecycle_stages_public_intake_without_enrolling_or_overwriting():
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  inventory-publisher-stage)\n', 1)[1].split('\n    ;;', 1)[0]
    assert action.index('require_publisher_enrollment_source') < action.index('inventory_enrollment_intake') < action.index('ln -T')
    assert 'recover-inventory-publisher' not in action
    assert 'verify_native_ready' in action
    assert 'local-inventory-enrollment.pending' in action


def test_host_publisher_stage_uses_stdin_without_tty_or_egress():
    import runpy

    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    args = host['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'publisher-stage')
    assert args[args.index('--network') + 1] == 'none'
    assert '--interactive' in args and '--tty' not in args
    assert args[-1] == 'publisher-stage'


def test_portable_recovery_stays_interactive_and_uses_existing_scoped_runner():
    import runpy

    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    args = host['operator_args']('/var/run/docker.sock', 'a' * 64, 'operator:sha', 'publisher-recover')
    assert '--interactive' in args and '--tty' in args
    assert args[-1] == 'publisher-recover'
    runner = (ROOT / 'scripts/devcontainer/local-recovery-bootstrap.sh').read_text()
    section = runner.split('enroll_local_inventory_writer_with_recovery() {', 1)[1].split('\n}', 1)[0]
    assert 'require_publisher_enrollment_source' in section
    assert '"$image_id" = "$publisher_admitted_workspace_image"' in section
    assert 'if [[ -z "$publisher_admitted_workspace_image" ]]; then' in section
    assert '"${source_mounts[@]}"' in section

    assert ('APP_BUILD_SHA=$admission_source' in section and 'admission_source="$installed_sha"' in section)
    assert section.index('qualified portable publisher intake receipt') < section.index("confirm 'Enroll")
    assert 'readonly' in section and 'recover-inventory-publisher' in section


def test_setup_stages_only_through_immutable_installer_and_keeps_provenance():
    import runpy

    host = runpy.run_path(str(ROOT / '.devcontainer/initialize-portable.py'))
    image = 'sha256:'+'b'*64
    args = host['operator_args']('/var/run/docker.sock', 'a'*64, 'operator:sha',
                                 'publisher-setup-stage', workspace_image=image)
    assert args[args.index('--network')+1] == 'none'
    assert '--interactive' in args and '--tty' not in args
    assert args[-2:] == ['publisher-setup-stage', image]
    source = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    action = source.split('  inventory-publisher-setup-stage)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'publisher-setup-intake' in action
    assert 'exec -T -u vscode workspace' not in action
    assert action.index('ln -T -- "$setup_stamp"') < action.index('ln -T -- "$temp"')
    assert 'local-inventory-setup-intake.verified' in action
    recovery = (ROOT / 'scripts/devcontainer/local-recovery-bootstrap.sh').read_text()
    assert 'cmp -s "$setup_origin" "$state/local-inventory-enrollment-staged"' in recovery
    assert 'publisher_admitted_workspace_image="$image_id"' in recovery


@pytest.mark.parametrize('query,accepted', [
    ('', True),
    ('?sslmode=verify-full&sslrootcert=/run/kaori/postgres-ca.crt', True),
    ('?sslmode=disable', False),
    ('?sslrootcert=/untrusted/ca.crt', False),
    ('?connect_timeout=30', False),
])
def test_setup_observer_enforces_pinned_tls_for_native_runtime_material(monkeypatch, query, accepted):
    import os
    from types import SimpleNamespace

    from app.security import protected_startup_material
    from app.security.runtime_connection_contract import DATABASE_SCHEMA
    from scripts.devcontainer.inventory_enrollment_intake import create_setup_observation_app

    monkeypatch.setenv('APP_ENV', 'development')
    for key in ('DATABASE_URL', 'SECRET_KEY', 'POSTGRES_PASSWORD', 'KAORI_MIGRATOR_PASSWORD'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(os, 'statvfs', lambda _: SimpleNamespace(f_flag=os.ST_RDONLY))
    monkeypatch.setattr(protected_startup_material, 'read_protected_material', lambda *a, **k: {
        'schema': DATABASE_SCHEMA,
        'DATABASE_URL': 'postgresql://kaori_runtime:fixture-only@db:5432/kaori' + query,
    })
    if not accepted:
        with pytest.raises(ValueError, match='Exact local database observation transport required'):
            create_setup_observation_app(1)
        return
    app = create_setup_observation_app(1)
    url = app.config['SQLALCHEMY_DATABASE_URI']
    assert dict(url.query) == {'sslmode': 'verify-full', 'sslrootcert': '/run/kaori/postgres-ca.crt'}
    assert app.config['SQLALCHEMY_ENGINE_OPTIONS']['connect_args']['options'] == '-c default_transaction_read_only=on'
