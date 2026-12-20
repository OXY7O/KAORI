from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

NOW = datetime(2026, 12, 20, tzinfo=UTC)
CLUSTER = 'c4aaae88-0a9c-49d8-95a3-a38b48f46763'
SOURCE = 'a' * 40
IMAGE = 'sha256:' + 'b' * 64
TOOL = 'c' * 40
TARGET = 'kaori-dev-fresh-vscode-' + '1' * 16


@pytest.mark.parametrize(
    'mode', ['valid', 'missing', 'pending', 'wrong_image', 'wrong_key', 'wrong_stage_source', 'wrong_stage_cluster']
)
def test_activation_output_binds_verified_enrollment_and_never_publishes(monkeypatch, tmp_path, mode):
    from scripts.devcontainer import inventory_publisher_activation as activation

    raw = b'admission'
    digest = sha256(raw).hexdigest()
    files = {
        'local-inventory-enrollment-admission.json': raw,
        # Match the on-disk order used by both staging and portable recovery.
        'local-inventory-enrollment-staged': f'{SOURCE} {TOOL} {CLUSTER} {IMAGE} {digest}\n'.encode(),
        f'local-inventory-enrollment-{digest}.verified': f'{CLUSTER} {SOURCE} {digest}\n'.encode(),
    }

    def read(root, name, mode, *, size=32768):
        return files[name], NOW

    monkeypatch.setattr(activation, 'read_protected', read)
    monkeypatch.setattr(
        activation,
        'verify_completed_local_enrollment',
        lambda *_args, **_kw: (SimpleNamespace(connection_id=2, provider_id=1), 'publisher-public'),
    )
    if mode == 'wrong_stage_source':
        files['local-inventory-enrollment-staged'] = files['local-inventory-enrollment-staged'].replace(
            SOURCE.encode(), ('f' * 40).encode()
        )
    if mode == 'wrong_stage_cluster':
        files['local-inventory-enrollment-staged'] = files['local-inventory-enrollment-staged'].replace(
            CLUSTER.encode(), b'ef8d7ea5-367d-4e50-94b7-d37f0080b24b'
        )
    if mode == 'missing':
        del files[f'local-inventory-enrollment-{digest}.verified']
    if mode == 'pending':
        (tmp_path / 'local-inventory-enrollment.pending').touch()
    kwargs = dict(
        target=TARGET,
        source=SOURCE,
        tooling=TOOL,
        cluster=CLUSTER,
        image=IMAGE if mode != 'wrong_image' else 'sha256:' + 'd' * 64,
        public_pem='publisher-public' if mode != 'wrong_key' else 'different',
        now=NOW,
    )
    if mode != 'valid':
        with pytest.raises(ValueError):
            activation.activation_inputs(tmp_path, **kwargs)
        return
    result = activation.activation_inputs(tmp_path, **kwargs)
    assert result['enrollment_sha256'] == digest
    assert result['scope'] == {'connection': 2, 'provider_id': 1, 'cluster': CLUSTER}
    assert result['publication_authorized'] is False
    assert result['execution_authorized'] is False


def test_portable_producer_and_recovery_use_the_same_stage_receipt_field_order():
    scripts = Path(__file__).resolve().parents[2] / 'scripts' / 'devcontainer'
    stage = (scripts / 'lifecycle.sh').read_text()
    recovery = (scripts / 'local-recovery-bootstrap.sh').read_text()
    assert '"$installed_sha" "$source_sha" "$cluster_id" "$workspace_image" "${binding%% *}"' in stage
    assert '"$installed_sha" "$source_sha" "$cluster_id" "$image_id" "$binding"' in recovery
