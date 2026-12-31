from dataclasses import asdict

import pytest
from test_fresh_native_custody_bootstrap_4800 import keys as keys
from test_fresh_native_custody_bootstrap_4800 import setup as setup

from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer.portable_worker_custody_setup import MANAGED_TECHNICAL_CLAIM


@pytest.mark.parametrize('orphan', [False, True])
def test_existing_managed_technical_claim_refuses_before_preparation(setup, tmp_path, monkeypatch, orphan):
    binding, *_ = setup
    claim = tmp_path / MANAGED_TECHNICAL_CLAIM
    if orphan:
        claim.symlink_to(tmp_path / 'missing')
    else:
        claim.write_bytes(b'previous reservation')
    monkeypatch.setattr(exchange.finish, '_state', lambda project: tmp_path)

    def never_create(*args, **kwargs):
        pytest.fail('preparation attempted over managed technical custody reservation')

    monkeypatch.setattr(exchange.finish, '_create_once', never_create)
    with pytest.raises(ValueError):
        exchange.prepare_public(public.Binding(**asdict(binding)), '/home/fixture/KAORI', lambda: None)
    assert not (tmp_path / records.PREPARATION_CLAIM).exists()
