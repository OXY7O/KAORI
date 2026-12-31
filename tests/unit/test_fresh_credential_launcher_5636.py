"""Selected host launcher sequencing, with fixed public records and no runtime."""
import pytest

from scripts.devcontainer import fresh_credential_announcement as mailbox
from scripts.devcontainer import fresh_installer_credential_sequence as sequence


def test_launcher_services_only_current_announced_request_and_marks_delivery(monkeypatch,tmp_path):
    from scripts.devcontainer import fresh_credential_launcher as launcher

    directory=tmp_path/'exchange'
    directory.mkdir(mode=0o700)
    seq=sequence.CredentialSequence('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32)
    requests=[]
    for phase,_,_ in sequence.STEPS:
        request=seq.begin(phase)
        seq.complete(request)
        requests.append(request)
    observed=[]
    class Secure:
        def require_browser_trust(self,nonce):
            assert nonce=='c'*32
    public=object()
    channel=object()
    secure=Secure()
    def wait_for(index):
        mailbox.announce(directory,requests[index-1])
    def serve(*args,**kwargs):
        observed.append(args[3])
        assert kwargs['custodian_gate']=='fixture'
    monkeypatch.setattr(launcher.bridge,'serve_protected_input',serve)
    monkeypatch.setattr(launcher.bridge,'serve_protected_share',serve)
    # Low-level synthetic driver does not claim to be a real browser/identity.
    launcher.service_sequence(public,secure,channel,directory,project=requests[0].project,
        source=requests[0].source,session_nonce=requests[0].session_nonce,
        custodian_gate='fixture',qualify=lambda *_:None,live=lambda:None,
        authenticate=lambda *_:b'fixture',deadline=1e20,wait_for=wait_for,
        refresh_trust=lambda:pytest.fail('existing browser proof'))
    assert observed==requests
    assert len(list(directory.glob('*.delivered.json')))==15
