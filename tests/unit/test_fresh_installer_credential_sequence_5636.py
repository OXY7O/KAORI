import pytest


def test_exact_sequence_separates_initial_delivery_and_two_recovery_proof_rounds():
    from scripts.devcontainer import fresh_installer_credential_sequence as seq

    value=seq.CredentialSequence('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32)
    seen=[]
    for i,(phase,kind,ordinal) in enumerate(seq.STEPS,1):
        with pytest.raises(ValueError):
            value.begin('wrong-phase')
        request=value.begin(phase)
        assert (request.sequence,request.kind,request.ordinal)==(i,kind,ordinal)
        with pytest.raises(ValueError):
            value.begin(phase)
        if seen:
            with pytest.raises(ValueError):
                value.complete(seen[-1])
        value.complete(request)
        seen.append(request)
    assert len(seen)==15 and len({r.request_nonce for r in seen})==15
    assert value.complete_all
    with pytest.raises(ValueError):
        value.begin('post-retirement')


def test_native_request_rejects_cross_round_or_wrong_kind():
    from dataclasses import replace

    from scripts.devcontainer import fresh_installer_credential_sequence as seq
    from scripts.devcontainer import fresh_installer_native_input as native

    value=seq.CredentialSequence('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32)
    request=value.begin('initial-custody')
    assert native._wire(request)
    for forged in (replace(request, sequence=6),replace(request,kind='admin-password',ordinal=0)):
        with pytest.raises(ValueError):
            native._wire(forged)
