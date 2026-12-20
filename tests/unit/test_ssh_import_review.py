from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def test_ssh_import_review_accepts_public_key_only():
    from app.infrastructure_automation.ssh_import_review import ImportReviewDenied, public_fingerprint

    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode()
    result = public_fingerprint(public + " user-provided-comment")
    assert result.startswith("SHA256:") and len(result) == 50
    with pytest.raises(ImportReviewDenied):
        public_fingerprint("-----BEGIN OPENSSH PRIVATE KEY-----")


def test_ssh_import_review_requires_current_independent_approval():
    from app.infrastructure_automation.ssh_import_review import ImportReviewDenied, require_reviewable

    now = datetime.now(UTC)
    data = {
        "requester": 7, "reviewer": 1, "cluster": "cluster-a", "source": "c" * 40,
        "expires": (now + timedelta(minutes=10)).isoformat(),
    }
    require_reviewable(data, actor=1, cluster="cluster-a", source="c" * 40, now=now)
    for actor, cluster, source, when in [
        (7, "cluster-a", "c" * 40, now),
        (8, "cluster-a", "c" * 40, now),
        (1, "cluster-b", "c" * 40, now),
        (1, "cluster-a", "d" * 40, now),
        (1, "cluster-a", "c" * 40, now + timedelta(minutes=10)),
    ]:
        with pytest.raises(ImportReviewDenied):
            require_reviewable(data, actor=actor, cluster=cluster, source=source, now=when)


def test_work_inbox_ssh_review_uses_standard_modal():
    from pathlib import Path

    templates = Path(__file__).resolve().parents[2] / 'app/templates/infrastructure_automation'
    workspace = (templates / '_lifecycle_workspace.html').read_text()
    fragment = (templates / '_ssh_import_review.html').read_text()
    assert '_ssh_import_review_dialog.html' in workspace
    modal = (templates / '_ssh_import_review_dialog.html').read_text()
    assert 'data-kaori-dialog-auto-open' in modal
    assert 'data-kaori-native-dialog' in modal
    assert 'data-kaori-dialog-close' in modal
    assert 'hx-select="[data-ssh-import-review-fragment]"' in modal
    assert 'extends' not in fragment
    assert 'data-kaori-dialog-close' in fragment
    assert 'name="csrf_token"' in fragment


def test_existing_inbox_link_opens_plans_without_deciding(monkeypatch):
    from inspect import unwrap
    from types import SimpleNamespace
    from unittest.mock import Mock

    from flask import Flask

    from app.access.rbac import policy
    from app.infrastructure_automation import host_routes

    app = Flask(__name__)
    action = Mock(side_effect=AssertionError('Inbox navigation must not inspect or decide a request'))
    monkeypatch.setattr(policy, 'is_local_break_glass', lambda _: True)
    monkeypatch.setattr(host_routes, 'current_user', SimpleNamespace(username='super'))
    monkeypatch.setattr(host_routes, 'local_security_review_enabled', lambda: True)
    monkeypatch.setattr(host_routes, 'review_import', action)
    app.add_url_rule('/automation/', 'platform_operations.infrastructure_automation.index', lambda: '')
    with app.test_request_context('/automation/2/ssh-import-review/42'):
        response = unwrap(host_routes.ssh_import_review)(2, 42)
    assert response.status_code == 303
    assert response.location == '/automation/?tab=plans&connection_id=2&ssh_import_event=42'
    assert response.cache_control.no_store
    action.assert_not_called()
