"""Public native-to-host request announcements; never credential payloads."""
import pytest

from scripts.devcontainer import fresh_installer_credential_sequence as sequence
from scripts.devcontainer import fresh_installer_native_input as native


def test_public_announcement_requires_exact_sequential_delivery(tmp_path):
    from scripts.devcontainer import fresh_credential_announcement as mailbox

    directory=tmp_path/'exchange'
    directory.mkdir(mode=0o700)
    project='kaori-dev-fresh-vscode-'+'a'*16
    seq=sequence.CredentialSequence(project,'b'*40,'c'*32)
    first=seq.begin('initial-custody')
    seq.complete(first)
    second=seq.begin('initial-custody')
    mailbox.announce(directory,first)
    assert mailbox.read_next(directory,project=project,source='b'*40,session_nonce='c'*32,index=1)==first
    with pytest.raises(ValueError):
        mailbox.announce(directory,second)
    with pytest.raises(ValueError):
        mailbox.announce(directory,first)
    mailbox.mark_delivered(directory,first)
    with pytest.raises(ValueError):
        mailbox.mark_delivered(directory,first)
    mailbox.announce(directory,second)
    assert mailbox.read_next(directory,project=project,source='b'*40,session_nonce='c'*32,index=2)==second
    with pytest.raises(ValueError):
        mailbox.read_next(directory,project=project,source='b'*40,session_nonce='e'*32,index=2)


def test_public_announcement_refuses_fixture_and_tampering(tmp_path):
    from scripts.devcontainer import fresh_credential_announcement as mailbox

    directory=tmp_path/'exchange'
    directory.mkdir(mode=0o700)
    request=native.Request('kaori-dev-fresh-vscode-'+'a'*16,'b'*40,'c'*32,'d'*32,'admin-password',0)
    with pytest.raises(ValueError):
        mailbox.announce(directory,request)
    seq=sequence.CredentialSequence(request.project,request.source,request.session_nonce)
    first=seq.begin('initial-custody')
    mailbox.announce(directory,first)
    mailbox.mark_delivered(directory,first)
    (directory/'credential-01.delivered.json').write_bytes(b'tampered')
    seq.complete(first)
    second=seq.begin('initial-custody')
    with pytest.raises(ValueError):
        mailbox.announce(directory,second)
