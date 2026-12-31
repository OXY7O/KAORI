"""Source fixture admission and read-only default; no Docker mutation."""
import json
import stat
import sys

import pytest

from tests.integrations import fresh_provider_wire_fixture_5636 as fixture


def test_default_prepares_only(monkeypatch,capsys):
    calls=[]
    monkeypatch.setattr(sys,'argv',['fixture'])
    monkeypatch.setattr(fixture,'image_ready',lambda:calls.append('ready'))
    monkeypatch.setattr(fixture,'fixture',lambda:pytest.fail('execution must not occur without explicit option'))
    fixture.main()
    assert calls==['ready'] and 'no resources created' in capsys.readouterr().out


def test_pinned_image_readback_drift_refuses(monkeypatch):
    monkeypatch.setattr(fixture,'run',lambda *_,**__: (b'sha256:foreign linux/amd64',0))
    with pytest.raises(RuntimeError):
        fixture.image_ready()


def test_exact_nonce_and_identifier_required(monkeypatch):
    raw={'Id':'a'*64,'Config':{'Labels':{fixture.LABEL:'fixture'}}}
    monkeypatch.setattr(fixture,'run',lambda *_args,**_kwargs:(json.dumps([raw]).encode(),0))
    assert fixture.inspect_resource('container','a'*64,'fixture')==raw
    with pytest.raises(RuntimeError):
        fixture.inspect_resource('container','b'*64,'fixture')
    with pytest.raises(RuntimeError):
        fixture.inspect_resource('container','a'*64,'foreign')


def test_protected_fixture_file_is_create_only(tmp_path):
    path=tmp_path/'fixture'
    fixture.protected_write(path,b'dummy')
    assert stat.S_IMODE(path.stat().st_mode)==0o600
    with pytest.raises(FileExistsError):
        fixture.protected_write(path,b'foreign')
    assert path.read_bytes()==b'dummy'


def test_supervised_preparation_never_dispatches_provider(monkeypatch,capsys):
    from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised
    calls=[]
    monkeypatch.setattr(sys,'argv',['fixture','--prepare-supervised-provider'])
    monkeypatch.setattr(supervised,'prepare_only',lambda:calls.append('ready'))
    monkeypatch.setattr(fixture,'fixture',lambda **_:pytest.fail('preparation cannot create provider resources'))
    fixture.main()
    assert calls==['ready'] and 'no resources created' in capsys.readouterr().out


def test_supervised_explicit_execution_is_separate_mode(monkeypatch):
    from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised
    calls=[]
    monkeypatch.setattr(sys,'argv',['fixture','--execute-supervised-provider'])
    monkeypatch.setattr(supervised,'prepare_only',lambda:calls.append('ready'))
    monkeypatch.setattr(fixture,'fixture',lambda *,supervised=False:calls.append(supervised))
    fixture.main()
    assert calls==['ready',True]


def test_supervised_fixture_refuses_nonisolated_target_before_any_operation(tmp_path):
    from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised
    with pytest.raises(RuntimeError):
        supervised.run_lab(folder=tmp_path,nonce='a'*32,provider='1'*64,provider_image='sha256:'+'a'*64,
            database='2'*64,database_image='sha256:'+'b'*64,operator='3'*64,operator_image=supervised.OPERATOR_IMAGE,
            fingerprints=(),recipient_dir=tmp_path,ca=tmp_path)


def test_supervised_rejects_foreign_provider_pin_before_callbacks():
    from pathlib import Path

    from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised

    folder=Path('/dev/shm/kaori-wire-fixture-'+'a'*32+'-test')
    with pytest.raises(RuntimeError):
        supervised.run_lab(folder=folder,nonce='a'*32,provider='1'*64,provider_image='sha256:'+'a'*64,
            database='2'*64,database_image=fixture.PG,operator='3'*64,operator_image=supervised.OPERATOR_IMAGE,
            fingerprints=(),recipient_dir=folder/'bao-input/installer-custody',ca=folder/'tls/ca.crt',
            )


def test_cleanup_recovers_untracked_exact_nonce_resources(monkeypatch):
    nonce='a'*32
    name='kaori-wire-fixture-'+nonce
    container='1'*64
    network='2'*64
    state={'container':[container],'network':[network]}
    calls=[]
    monkeypatch.setattr(fixture,'fixture_ids',lambda kind,_nonce:list(state[kind]))
    monkeypatch.setattr(fixture,'inspect_resource',lambda kind,_identifier,_nonce:
        {'Name':'/'+name+'-operator'} if kind=='container' else {'Name':name,'Internal':True})
    def remove(argv):
        calls.append(argv)
        state[argv[1]].remove(argv[-1])
        return b'',0
    monkeypatch.setattr(fixture,'run',remove)
    fixture.cleanup_fixture(nonce)
    assert calls==[['docker','container','rm','--force',container],['docker','network','rm',network]]


def test_cleanup_refuses_foreign_name_even_with_nonce(monkeypatch):
    nonce='a'*32
    monkeypatch.setattr(fixture,'fixture_ids',lambda kind,_nonce:['1'*64] if kind=='container' else [])
    monkeypatch.setattr(fixture,'inspect_resource',lambda *_args:{'Name':'/existing'})
    monkeypatch.setattr(fixture,'run',lambda *_args:pytest.fail('unknown resource cannot be removed'))
    with pytest.raises(RuntimeError):
        fixture.cleanup_fixture(nonce)


def test_supervised_unseal_requires_explicit_separate_mode(monkeypatch):
    from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised

    calls=[]
    monkeypatch.setattr(sys,'argv',['fixture','--execute-supervised-unseal'])
    monkeypatch.setattr(supervised,'prepare_only',lambda:calls.append('ready'))
    monkeypatch.setattr(fixture,'fixture',lambda **flags:calls.append(flags))
    fixture.main()
    assert calls==['ready',{'supervised':True,'unseal':True}]
