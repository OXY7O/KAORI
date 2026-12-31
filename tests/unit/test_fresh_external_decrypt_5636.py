"""Synthetic adapter races; no real external key or provider."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_external_decrypt as decrypt


@pytest.mark.parametrize('fault',['claim-drift','post-delivery-drift'])
def test_decrypt_cannot_commit_after_durable_or_authority_drift(tmp_path,monkeypatch,fault):
    home=tmp_path/'home'
    home.mkdir(mode=0o700)
    claim=tmp_path/'claim'
    claim.mkdir(mode=0o700)
    now=datetime.now(UTC)
    raw=b'synthetic ciphertext only'
    req=decrypt.DecryptRequest('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,2,(2,4,5),'d'*64,
        sha256(raw).hexdigest(),'A'*40,'A'*40,'e'*64,home,custody.observe_directory(home),
        claim,custody.observe_directory(claim),now,now+timedelta(seconds=90))
    name=f'fresh-decrypt-{req.session_nonce}-2.claim'
    expected=decrypt.DecryptDelivery(req.challenge_sha256,req.sink_ref,req.slot)
    decrypted=[]
    calls=[]
    checked=[]
    material=bytearray(b'dummy')
    monkeypatch.setattr(custody,'inspect_ciphertext',lambda *_:None)
    def native(*_):
        decrypted.append(1)
        return material
    monkeypatch.setattr(decrypt,'_decrypt',native)
    def qualify():
        if decrypted:
            checked.append(1)
            if fault=='claim-drift' and len(checked)==2:
                (claim/name).write_bytes(b'foreign')
        if fault=='post-delivery-drift' and ((claim/(name+'.delivery-pending')).exists() or (claim/(name+'.delivered')).exists()):
            return replace(req,sink_ref='f'*64)
        return req
    def sink(*_):
        calls.append(1)
        return expected
    with pytest.raises(ValueError):
        decrypt.decrypt_to_sink(req,raw,clock=lambda:now,qualify=qualify,deliver=sink,qualify_delivery=lambda _:expected)
    assert calls==([] if fault=='claim-drift' else [1])
    assert not (claim/(name+'.delivered')).exists()
    assert not any(material)
