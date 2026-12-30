"""Check user-visible states without booting an app or accessing credentials."""

from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


@pytest.mark.parametrize(
    ("choices", "ready", "pending", "reauth", "import_status", "title", "action"),
    [
        ([], False, False, True, "approved", "Confirm Identity Required", None),
        ([], False, False, False, None, "SSH credential not available", "Request SSH Import"),
        ([], False, False, False, "approved", "Approved · Awaiting Import", None),
        ([], False, False, False, "pending", "SSH import review pending", None),
        ([], False, False, False, "expired", "SSH Import Review Expired", "Request SSH Import"),
        ([], True, False, False, None, "Request Metadata Visibility", "Request Metadata Review"),
        ([], True, True, False, None, "Waiting for Super Admin", None),
        (
            [{"provider": "OpenBao", "mount": "lab", "fingerprint_hint": "SHA256:test",
              "version": 1, "scope_ref": "example", "secret_identity_id": 1}],
            True, False, False, "approved", "Choose an approved SSH reference", "Link Reference",
        ),
    ],
)
def test_picker_shows_only_the_next_valid_ssh_action(choices, ready, pending, reauth, import_status, title, action):
    template_root = Path(__file__).resolve().parents[2] / "app/templates"
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({
                "layouts/app.html": "{% block dashboard_content %}{% endblock %}",
                "components/action_button.html": "{% macro classes(name) %}x{% endmacro %}",
            }),
            FileSystemLoader(template_root),
        ]),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **_: "/" + view, csrf_token=lambda: "test-token")
    html = env.get_template("infrastructure_automation/_access_reference_picker.html").render(
        choices=choices, metadata_ready=ready, metadata_pending=pending, reauth_required=reauth, ssh_import_status=import_status,
        connection_id=2, host_id="test-host", host_name="k8s-master-01", host_revision="test", confirm_ref="a"*64,
    )

    assert title in html
    if ready and not pending and not choices and not reauth:
        assert "Super Admin reviews reference visibility only." in html
        assert 'class="flex shrink-0 justify-end"' in html
        assert "sm:items-center sm:justify-between" in html
    if import_status == "approved" and not reauth and not choices:
        assert "Reference available after OpenBao import." in html
        assert "Super Admin approved your public key." not in html
    assert "k8s-master-01" in html
    assert "Do not upload or paste a private key" in html
    assert 'data-kaori-ssh-reference-content' in html
    assert 'NEXT STEP' not in html
    if pending:
        assert "Review pending in Access Checker." in html
        assert "Your request is in Work Inbox." not in html
    if import_status == "expired":
        assert "Request a new review when the broker is ready." in html
    if reauth:
        assert 'bg-status-warning-soft' in html
        assert 'Confirm your identity to continue without signing out.' in html
        assert '/auth.login' in html
        assert 'Sign out, sign in' not in html
        assert 'No credential information is shown until' not in html
    assert ("name=\"csrf_token\"" in html) is (action is not None)
    assert ("Request Metadata Review</button>" in html) is (action == "Request Metadata Review")
    assert ("Request SSH Import</button>" in html) is (action == "Request SSH Import")
    assert ("Link Reference</button>" in html) is (action == "Link Reference")
    if action == "Request SSH Import":
        assert "Browse File</button>" in html
        assert 'type="file" accept=".pub"' in html
        assert 'type="hidden" name="public_key"' in html
        assert 'data-kaori-ssh-public-file-submit disabled' in ' '.join(html.split())
        assert 'name="public_key" type="text"' not in html
    else:
        assert "Browse File</button>" not in html


def test_plans_opens_native_ssh_modal_and_scopes_fragment_swaps():
    root = Path(__file__).resolve().parents[2] / "app/templates/infrastructure_automation"
    plans = (root / "_pilot_access_progress.html").read_text()
    modal = (root / "_access_reference_dialog.html").read_text()
    content = (root / "_access_reference_content.html").read_text()
    assert 'data-dialog-target="automation-ssh-reference-dialog"' in plans
    assert 'hx-target="#automation-ssh-reference-slot"' in plans
    assert 'hx-select="[data-kaori-ssh-reference-content]"' in plans
    assert 'id="automation-ssh-reference-slot"' in modal
    assert "data-kaori-native-dialog" in modal
    assert 'aria-describedby="automation-ssh-reference-description"' in modal
    assert 'bg-surface-card' in modal
    assert 'overscroll-contain bg-surface-page p-5 sm:p-6' in modal
    for state in ('loading', 'access', 'error'):
        assert f'data-kaori-ssh-reference-state="{state}"' in modal
    assert 'Access Check Required' in modal and 'Request Could Not Be Completed' in modal
    assert 'Reopen the picker to check sign-in and access.' in modal
    controller = (root.parents[1] / 'static/js/native_dialogs.js').read_text()
    assert 'template.content.cloneNode(true)' in controller
    assert "status === 401 || status === 403 ? 'access' : 'error'" in controller
    assert 'rounded-xl border border-outline-subtle bg-surface-card p-4' in content
    assert content.count('hx-select="[data-kaori-ssh-reference-content]"') == 2
    assert content.count('name="csrf_token"') == 3


@pytest.mark.parametrize(("fragment", "expected_status"), [(False, 200), (True, 200)])
def test_stale_picker_has_no_secret_lookup_and_varies_on_request(fragment, expected_status, monkeypatch):
    from inspect import unwrap
    from unittest.mock import Mock
    from types import SimpleNamespace

    from flask import Flask

    from app.infrastructure_automation import host_routes

    app = Flask(__name__)
    connection = SimpleNamespace(id=2)
    lookup = Mock(return_value=connection)
    choices = Mock(side_effect=AssertionError("stale requests must not enumerate credentials"))
    render = Mock(return_value="<div data-kaori-ssh-reference-content>Sign in again</div>")
    monkeypatch.setattr(host_routes, "local_security_review_enabled", lambda: True)
    monkeypatch.setattr(host_routes, "login_fresh", lambda: False)
    monkeypatch.setattr(host_routes, "get_enrollment_connection", lookup)
    monkeypatch.setattr(host_routes, "is_source_only_inventory_preparation", lambda _: True)
    monkeypatch.setattr(host_routes, "_scoped_assignment", lambda *_: SimpleNamespace(id="assignment", host=SimpleNamespace(name="Host")))
    monkeypatch.setattr(host_routes.db.session, "get", lambda *_: None)
    monkeypatch.setattr(host_routes, "reference_confirmation_ref", lambda *_: "a"*64)
    monkeypatch.setattr(host_routes, "available_host_access_references", choices)
    monkeypatch.setattr(host_routes, "current_user", SimpleNamespace(id=1))
    monkeypatch.setattr(host_routes, "render_template", render)
    headers = {"HX-Request": "true"} if fragment else {}
    with app.test_request_context(headers=headers):
        response = unwrap(host_routes.access_reference_picker)(2, "test-host")
    assert response.status_code == expected_status
    assert response.cache_control.no_store
    assert "HX-Request" in response.vary
    assert render.call_args.kwargs["choices"] == ()
    assert render.call_args.kwargs["reauth_required"] is True
    assert render.call_args.args[0].endswith(
        "_access_reference_content.html" if fragment else "_access_reference_picker.html"
    )
    lookup.assert_called_once_with(2)
    choices.assert_not_called()
    assert render.call_args.kwargs["confirm_ref"] == "a"*64


@pytest.mark.parametrize('fresh', [True, False])
def test_access_checker_uses_standard_hero_tables_and_preserves_review_guards(fresh):
    template_root = Path(__file__).resolve().parents[2] / "app/templates"
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({"layouts/app.html": "{% block dashboard_content %}{% endblock %}"}),
            FileSystemLoader(template_root),
        ]),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **_: "/" + view, csrf_token=lambda: "test-token")
    env.filters['user_datetime'] = lambda _: '25 Dec 2026 22:25 WIB'
    env.filters['environment_name'] = lambda value, **_: value
    from app.infrastructure_automation.host_routes import _checker_registry
    metadata_rows = [{"id": "metadata-test", "username": "maker", "revision_number": 1,
                      "effective_until": "raw-timestamp"}]
    html = env.get_template("infrastructure_automation/access_checker.html").render(
        connection={"id": 2, "name": "Kubespray X300"},
        metadata_rows=metadata_rows, rows=[], fresh=fresh, confirm_ref="a" * 64,
        metadata_registry=_checker_registry(metadata_rows, 'metadata', ('username',), args={}),
        credential_registry=_checker_registry([], 'credential', ('host', 'principal', 'state'), args={}),
    )
    assert 'data-kaori-hero-header-accessory="status"' in html
    assert 'Access Review' in html and 'Execution Not Admitted' in html
    assert 'Independent Access Review' in html and 'Metadata Visibility' in html
    assert 'data-kaori-metadata-review-table' not in html
    assert 'data-kaori-metadata-compact-list' in html
    assert html.count('data-kaori-canonical-registry-footer=') == 1
    assert 'checker-metadata-guide' in html and 'checker-credential-guide' in html
    assert 'name="credential_state"' in html
    assert 'id="metadata-review-expiry"' not in html
    assert 'SEARCH' in html.upper()
    assert 'Review current requests and independently verified host evidence.' not in html
    assert '25 Dec 2026 22:25 WIB' in html and 'raw-timestamp' not in html
    assert 'data-kaori-empty-state' in html
    assert 'No Local Credential Records' in html
    assert ('Approve Metadata Visibility</button>' in html) is fresh
    assert ('name="csrf_token"' in html) is fresh
    assert ('name="revision" value="1"' in ' '.join(html.split())) is fresh
    assert ('Confirm Identity Required' in html) is not fresh
    assert ('/auth.login' in html) is not fresh
    assert 'Sign out and sign in again' not in html


def test_access_checker_breadcrumb_matches_infrastructure_automation_navigation():
    from app.common.navigation import build_navigation_breadcrumb

    result = build_navigation_breadcrumb('platform_operations.infrastructure_automation_hosts.access_checker')
    assert [item['label'] for item in result] == ['Operations Center', 'Infrastructure Automation', 'Access Checker']


def test_access_checker_registry_filters_and_paginates_only_visible_rows():
    from app.infrastructure_automation.host_routes import _checker_registry

    rows = [{'username': f'maker-{n:02d}'} for n in range(32)]
    result = _checker_registry(rows, 'metadata', ('username',), args={'metadata_page': 2, 'metadata_per_page': 10})
    assert result['rows'] == rows[10:20]
    assert result['pagination']['total_items'] == 32
    filtered = _checker_registry(rows, 'metadata', ('username',), args={'metadata_q': 'Maker-01', 'metadata_page': 20})
    assert filtered['rows'] == [rows[1]]
    assert filtered['pagination']['page'] == 1
    assert filtered['total_count'] == 32


def test_access_checker_registry_filters_expiry_and_credential_state():
    from datetime import UTC, datetime, timedelta

    from app.infrastructure_automation.host_routes import _checker_registry

    now = datetime.now(UTC)
    metadata = [
        {'username': 'one', 'effective_until': now + timedelta(minutes=1)},
        {'username': 'two', 'effective_until': now + timedelta(minutes=10)},
    ]
    assert _checker_registry(metadata, 'metadata', ('username',), args={'metadata_expiry': 'soon'})['rows'] == metadata[:1]
    assert _checker_registry(metadata, 'metadata', ('username',), args={'metadata_expiry': 'later'})['rows'] == metadata[1:]
    rows = [{'state': 'draft'}, {'state': 'active'}]
    assert _checker_registry(rows, 'credential', ('state',), args={'credential_state': 'active'})['rows'] == rows[1:]
    assert _checker_registry(rows, 'credential', ('state',), args={'credential_state': 'unknown'})['rows'] == rows

def test_reference_picker_has_one_form_and_explicit_credential_selection():
    import re

    root = Path(__file__).resolve().parents[2] / "app/templates"
    env = Environment(loader=FileSystemLoader(root), autoescape=select_autoescape())
    env.globals.update(url_for=lambda view, **_: "/" + view, csrf_token=lambda: "test-token")
    choices = [
        {"provider": "openbao", "mount": "lab", "fingerprint_hint": f"ref-{index}",
         "ssh_enrollment": index == 2, "version": index, "scope_ref": f"scope-{index}", "secret_identity_id": f"identity-{index}"}
        for index in (1, 2)
    ]
    html = env.get_template("infrastructure_automation/_access_reference_content.html").render(
        choices=choices, connection_id=2, host_id="test-host", host_name="master", host_revision="test",
        ssh_reference_modal=True,
    )
    assert html.count("<form ") == 1
    assert html.count('name="host_key_digest"') == 1
    assert html.count('type="submit"') == 1
    assert "<details " not in html
    options = re.findall(r"<option[^>]+data-scope-ref[^>]*>", html)
    assert len(options) == 2
    assert 'data-secret-identity-id="identity-1"' in options[0]
    assert 'data-secret-version="2"' in options[1]
    assert not any("selected" in option for option in options)
    assert re.search(r'<button type="submit"[^>]+disabled', html)
    assert "Select a reference and confirm the reviewed host fingerprint." in html
    assert "SSH Enrollment · Ref ref-2" in html
    assert "Provider Metadata · Ref ref-1" in html


@pytest.mark.parametrize('fresh', [True, False])
@pytest.mark.parametrize('approval_ready', [True, False])
@pytest.mark.parametrize('trust_ready', [True, False])
def test_credential_checker_table_displays_review_and_trust_separately(fresh, approval_ready, trust_ready):
    from datetime import UTC, datetime

    from app.infrastructure_automation.host_routes import _checker_registry

    template_root = Path(__file__).resolve().parents[2] / 'app/templates'
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
            FileSystemLoader(template_root),
        ]),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **_: '/' + view, csrf_token=lambda: 'test-token')
    env.filters['user_datetime'] = lambda _: '26 Dec 2026 05:30 WIB'
    env.filters['environment_name'] = lambda value, **_: value
    rows = [
        dict(host='pilot-master', principal='maker', state='draft', revision=1, policy_id='p1',
             expires=datetime.now(UTC), trust_revision=0, trust_available=True, approval_ready=approval_ready),
        dict(host='pilot-worker', principal='maker', state='active', revision=2, policy_id='p2',
             expires=datetime.now(UTC), trust_revision=1, trust_available=True, trust_ready=trust_ready),
        dict(host='pilot-trusted', principal='maker', state='active', revision=2, policy_id='p3',
             expires=datetime.now(UTC), trust_revision=2, trust_available=False),
    ]
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Kubespray'},
        metadata_rows=[], rows=rows, fresh=fresh, form={'csrf_token': '<token>'},
        metadata_registry=_checker_registry([], 'metadata', ('username',), args={}),
        credential_registry=_checker_registry(rows, 'credential', ('host', 'principal', 'state'), args={}),
    )
    table = html.split('data-kaori-credential-review-table', 1)[1].split('</table>', 1)[0]
    assert '>Revision</th>' in table
    assert '>SSH Trust Record</th>' in table
    assert 'Credential Principal' in table
    assert 'Not Recorded' in table and 'Revoked' in table and 'Record Exists' in table
    assert ('Awaiting Approval' in table) is approval_ready
    assert ('Evidence Required' in table.replace('Console Evidence Required', '')) is not approval_ready
    assert ('name="operation" value="approve"' in ' '.join(table.split())) is (fresh and approval_ready)
    assert ('name="operation" value="trust"' in ' '.join(table.split())) is (fresh and trust_ready)
    assert ('Approve Local Draft' in table) is (fresh and approval_ready)
    assert ('Record Console Trust' in table) is (fresh and trust_ready)
    assert ('Console Evidence Required' in table) is not trust_ready
    assert ('data-kaori-credential-action-state="console-evidence-required"' in table) is not trust_ready
    assert ('Confirm Identity Required' in table) is (not fresh and (approval_ready or trust_ready))
    assert 'name="requester_id"' not in table and 'name="verifier_id"' not in table


def test_expired_console_trust_action_requires_fresh_session_and_native_confirmation():
    from datetime import UTC, datetime

    from app.infrastructure_automation.host_routes import _checker_registry

    template_root = Path(__file__).resolve().parents[2] / 'app/templates'
    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(template_root),
            ]
        ),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **_: '/' + view, csrf_token=lambda: 'test-token')
    env.filters['user_datetime'] = lambda _: '26 Dec 2026 05:30 WIB'
    env.filters['environment_name'] = lambda value, **_: value
    rows = [
        dict(
            host='pilot-worker',
            principal='maker',
            state='trust_only',
            assignment_id=8,
            trust_revision=1,
            trust_available=False,
            trust_expired=True,
            renewal_ready=True,
            trust_expires=datetime.now(UTC),
            expires=None,
            revision=0,
            policy_id='',
        )
    ]
    for fresh in (False, True):
        html = env.get_template('infrastructure_automation/access_checker.html').render(
            connection={'id': 2, 'name': 'Fixture'},
            metadata_rows=[],
            rows=rows,
            fresh=fresh,
            form={'csrf_token': '<token>'},
            metadata_registry=_checker_registry([], 'metadata', ('username',), args={}),
            credential_registry=_checker_registry(rows, 'credential', ('host', 'principal', 'state'), args={}),
        )
        assert 'Expired' in html and 'Trust Requester' in html and 'Credential Not Current' in html
        assert ('Prepare Renewal' in html) is fresh
        assert ('name="expected_revision" value="1"' in ' '.join(html.split())) is fresh
        assert ('name="confirm_renewal"' in html) is fresh
        assert ('data-kaori-native-dialog' in html) is fresh
        assert ('data-kaori-dialog-open' in html and 'data-dialog-target="expired-console-renewal-8"' in html) is fresh
        assert 'name="requester_id"' not in html and 'name="verifier_id"' not in html
        if fresh:
            from re import search
            dialog = search(r'<dialog[^>]+id="expired-console-renewal-8"[^>]*>', html)
            assert dialog and 'text-left' in dialog.group(0)
            assert 'History retained; fresh console proof required.' in html
            assert 'Retires trust only; no grant, SSH connection, or execution.' in html
            assert 'Fresh console review required.' in html


@pytest.mark.parametrize('count,query,compact', [(0, '', True), (3, '', True), (7, '', False), (3, 'unknown', False)])
def test_metadata_queue_adapts_to_volume_without_hiding_filtered_results(count, query, compact):
    from datetime import UTC, datetime, timedelta
    from app.infrastructure_automation.host_routes import _checker_registry

    env = Environment(
        loader=ChoiceLoader(
            [
                DictLoader({'layouts/app.html': '{% block dashboard_content %}{% endblock %}'}),
                FileSystemLoader(Path(__file__).resolve().parents[2] / 'app/templates'),
            ]
        ),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **kw: '/' + view, csrf_token=lambda: 'fixture')
    env.filters.update(user_datetime=lambda _: 'fixture-time', environment_name=lambda value, **kw: value)
    rows = [
        dict(
            id=f'p{i}',
            username=f'maker-{i}',
            revision_number=1,
            effective_until=datetime.now(UTC) + timedelta(minutes=10),
        )
        for i in range(count)
    ]
    html = env.get_template('infrastructure_automation/access_checker.html').render(
        connection={'id': 2, 'name': 'Fixture'},
        metadata_rows=rows,
        rows=[],
        fresh=True,
        metadata_registry=_checker_registry(rows, 'metadata', ('username',), args={'metadata_q': query}),
        credential_registry=_checker_registry([], 'credential', ('host', 'principal', 'state'), args={}),
    )
    assert ('data-kaori-metadata-compact-list' in html) is (compact and count > 0)
    assert ('data-kaori-metadata-empty' in html) is (compact and count == 0)
    assert ('data-kaori-metadata-review-table' in html) is not compact
    assert ('id="metadata-review-expiry"' in html) is not compact
    assert html.count('Approve Metadata Visibility</button>') == (min(count, 5) if not query else 0)
    assert 'data-kaori-independent-review-guide' in html
