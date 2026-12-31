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
