"""Synthetic independent observations only; no real OpenBao unseal."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest

from scripts.devcontainer import fresh_native_custody_public as public
from tests.unit.test_fresh_encrypted_custody_5636 import external_directory as external_directory
from tests.unit.test_fresh_encrypted_recipient_5636 import setup


def context(tmp_path,monkeypatch,external_directory):
    from scripts.devcontainer import fresh_external_decrypt as decrypt
    from scripts.devcontainer import fresh_native_unseal_quorum as quorum

    _,gate,keys,_,state,_,_=setup(tmp_path,monkeypatch,external_directory)
    binding=gate.dispatch.binding
    complete=sha256((state/'fresh-encrypted-custody.complete.json').read_bytes()).hexdigest()
    scope=quorum.UnsealScope(binding,gate.saved.dispatch_sha256,complete,gate.roster.fingerprint,gate.roster.quorum,gate.target.readiness)
    starts=quorum.SealObservation(binding,True,0,'',None)
    values=[starts]
    calls=[]
    def observe():
        return values[0]
    def submit(slot,value):
        assert type(value) is bytearray and value
        calls.append(slot)
        if len(calls)==3:
            values[0]=quorum.SealObservation(binding,False,0,'','11111111-2222-4333-8444-555555555555')
        else:
            values[0]=quorum.SealObservation(binding,True,len(calls),'22222222-3333-4444-8555-666666666666',None)
        return values[0]
    now=datetime.now(UTC)
    def admit(slot):
        receipt=decrypt.DecryptDelivery(format(slot,'064x'),format(slot+100,'064x'),slot)
        return quorum.ShareAdmission(sha256(public.canonical(quorum.asdict(scope))).hexdigest(),receipt,now,now+timedelta(seconds=90))
    controller=quorum.NativeUnsealQuorum(state,scope,qualify_scope=lambda:scope,qualify_share=admit,
        observe=observe,submit=submit,clock=lambda:now)
    controller.fixture_roster=gate.roster
    controller.fixture_gate=gate
    controller.fixture_owner_sign=keys[0].sign
    return quorum,controller,admit,calls,state,values


def test_native_quorum_requires_three_exact_original_slots(tmp_path,monkeypatch,external_directory):
    quorum,controller,admit,calls,state,_=context(tmp_path,monkeypatch,external_directory)
    for slot in (2,4,5):
        material=bytearray(b'synthetic fixture only')
        controller.apply(admit(slot),material)
        assert not any(material)
    assert calls==[2,4,5]
    assert controller.cluster().cluster_id=='11111111-2222-4333-8444-555555555555'
    assert (state/quorum.COMPLETE).is_file()
    with pytest.raises(ValueError):
        controller.apply(admit(5),bytearray(b'dummy'))


@pytest.mark.parametrize('fault',['wrong-slot','wrong-receipt','progress-drift','nonce-drift'])
def test_native_quorum_refuses_foreign_or_drifted_step(tmp_path,monkeypatch,external_directory,fault):
    quorum,controller,admit,calls,state,values=context(tmp_path,monkeypatch,external_directory)
    if fault=='nonce-drift':
        controller.apply(admit(2),bytearray(b'synthetic'))
        values[0]=replace(values[0],nonce='33333333-4444-4555-8666-777777777777')
        attempt=admit(4)
    elif fault=='wrong-slot':
        attempt=admit(6)
    elif fault=='wrong-receipt':
        attempt=replace(admit(2),scope_sha256='f'*64)
    else:
        values[0]=replace(values[0],progress=1,nonce='22222222-3333-4444-8555-666666666666')
        attempt=admit(2)
    material=bytearray(b'synthetic fixture')
    with pytest.raises(ValueError):
        controller.apply(attempt,material)
    assert not any(material)
    assert calls==([2] if fault=='nonce-drift' else [])
    assert not (state/quorum.COMPLETE).exists()


def test_unseal_status_exact_threshold_and_actual_uuid(tmp_path,monkeypatch,external_directory):
    quorum,controller,_,_,_,_=context(tmp_path,monkeypatch,external_directory)
    binding=controller.scope.binding
    status={'type':'shamir','initialized':True,'sealed':True,'t':3,'n':5,'progress':0,'nonce':'',
            'storage_type':'postgresql','migration':False,'recovery_seal':False}
    assert quorum.seal_observation(binding,status,2).progress==0
    for bad in (status|{'t':2},status|{'n':3},status|{'storage_type':'file'},status|{'migration':True},
                status|{'progress':1},status|{'initialized':False}):
        with pytest.raises(ValueError):
            quorum.seal_observation(binding,bad,2)
    with pytest.raises(ValueError):
        quorum.seal_observation(binding,status|{'sealed':False},0)
    cluster='11111111-2222-4333-8444-555555555555'
    assert quorum.seal_observation(binding,status|{'sealed':False,'cluster_id':cluster},0).cluster_id==cluster


def test_uncertain_native_dispatch_preserves_hold(tmp_path,monkeypatch,external_directory):
    quorum,controller,admit,calls,state,_=context(tmp_path,monkeypatch,external_directory)
    def uncertain(slot,_material):
        calls.append(slot)
        raise TimeoutError()
    controller.submit=uncertain
    material=bytearray(b'dummy')
    with pytest.raises(ValueError):
        controller.apply(admit(2),material)
    assert not any(material)
    assert calls==[2] and (state/quorum.PENDING).is_file()
    with pytest.raises(ValueError):
        controller.apply(admit(2),bytearray(b'dummy'))
    assert calls==[2]


def test_expired_share_before_native_dispatch_is_not_submitted(tmp_path,monkeypatch,external_directory):
    quorum,controller,admit,calls,state,_=context(tmp_path,monkeypatch,external_directory)
    admission=admit(2)
    original=controller.qualify_share
    times=[]
    def current(slot):
        times.append(slot)
        if len(times)>1:
            controller.clock=lambda:admission.expires
        return original(slot)
    controller.qualify_share=current
    with pytest.raises(ValueError):
        controller.apply(admission,bytearray(b'dummy'))
    assert not calls and (state/quorum.PENDING).is_file()


@pytest.mark.parametrize('fault',['expiry','revocation'])
def test_third_final_observation_cannot_commit_stale_share(tmp_path,monkeypatch,external_directory,fault):
    quorum,controller,admit,calls,state,_=context(tmp_path,monkeypatch,external_directory)
    controller.apply(admit(2),bytearray(b'dummy'))
    controller.apply(admit(4),bytearray(b'dummy'))
    original=controller.observe
    last=admit(5)
    seen=[]
    def observe():
        value=original()
        if (state/'fresh-native-unseal-5.verified').exists():
            seen.append(1)
            if len(seen)>=2:
                if fault=='expiry':
                    controller.clock=lambda:last.expires
                else:
                    controller.qualify_share=lambda _:None
        return value
    controller.observe=observe
    with pytest.raises(ValueError):
        controller.apply(last,bytearray(b'dummy'))
    assert calls==[2,4,5]
    assert not (state/quorum.COMPLETE).exists()
    assert (state/quorum.PENDING).exists()
