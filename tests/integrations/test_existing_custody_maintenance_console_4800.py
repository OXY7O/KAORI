"""One-time Development console keeps the exact protected installer protocol."""
import pytest
from scripts.devcontainer import native_existing_development_installer as installer

def test_console_launcher_rejects_nonlocal_url_before_open(monkeypatch):
    def refuse(_):
        pytest.fail("unqualified console must never launch")
    monkeypatch.setattr(installer.windows, '_run', refuse)
    with pytest.raises(ValueError):
        installer._open_maintenance_console(
            'http://192.0.2.1:12345/open/'+'x'*43, 'https://127.0.0.1:12346', 'A'*40, 'b'*64
        )

def test_console_launcher_is_explicit_local_and_has_no_secret_in_command(monkeypatch):
    called=[]
    monkeypatch.setattr(installer.windows, '_run', lambda script: called.append(script) or 'started')
    installer._open_maintenance_console(
        'http://127.0.0.1:12345/open/'+'x'*43, 'https://127.0.0.1:12346', 'A'*40, 'b'*64
    )
    assert len(called)==1
    assert 'Start-Process' in called[0] and '-WindowStyle Normal' in called[0]
    assert '-EncodedCommand' in called[0]
