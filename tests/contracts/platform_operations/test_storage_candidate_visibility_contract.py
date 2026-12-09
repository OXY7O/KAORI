"""Storage configuration visibility and fail-closed rendering (#5762)."""

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from jinja2 import DictLoader, Environment
from sqlalchemy.exc import SQLAlchemyError

from app.artifact_storage.runtime_lock import StorageRuntimeBusy
from app.artifact_storage.runtime_state import StorageRuntimeFenced

ROOT = Path(__file__).resolve().parents[3]
ROUTE = ROOT / 'app/platform_operations/data_lifecycle/routes.py'
SHARED = ROOT / 'app/templates/components/storage_candidate_form.html'


@pytest.mark.parametrize('target', [None, 'data-lifecycle-history', 'data-lifecycle-domain-workspace'])
@pytest.mark.parametrize('allowed', [True, False])
@pytest.mark.parametrize('unavailable', [True, False])
def test_archive_storage_response_retains_permission_scoped_candidate(target, allowed, unavailable):
    source = ast.parse(ROUTE.read_text())
    index = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == 'index')
    index.decorator_list = []
    index.returns = None
    candidate = Mock(side_effect=SQLAlchemyError('unavailable')) if unavailable else Mock(return_value={'revision': ''})
    rollback = Mock()
    render = Mock(side_effect=lambda template, **kwargs: (template, kwargs))
    context = {'active_tab': 'storage'}
    namespace = {
        '_context': lambda: context,
        'request': SimpleNamespace(headers={'HX-Request': 'true', 'HX-Target': target} if target else {}),
        'current_user': SimpleNamespace(has_permission=lambda _: allowed, is_external=False),
        'candidate_presentation': candidate,
        'SQLAlchemyError': SQLAlchemyError,
        'StorageRuntimeBusy': StorageRuntimeBusy,
        'StorageRuntimeFenced': StorageRuntimeFenced,
        'db': SimpleNamespace(session=SimpleNamespace(rollback=rollback)),
        'current_app': SimpleNamespace(logger=Mock()),
        'login_fresh': lambda: True,
        'storage_configuration_available': lambda: False,
        'render_template': render,
        'make_response': lambda *args: args,
    }
    candidate_service = ROOT / 'app/platform_operations/data_lifecycle/storage_candidate.py'
    service_tree = ast.parse(candidate_service.read_text())
    loader = next(
        node
        for node in service_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == 'load_archive_candidate_presentation'
    )
    loader.returns = None
    exec(
        compile(
            ast.Module(body=[loader], type_ignores=[]),
            str(candidate_service),
            'exec',
        ),
        namespace,
    )
    exec(compile(ast.Module(body=[index], type_ignores=[]), str(ROUTE), 'exec'), namespace)
    response = namespace['index']()
    assert response[0][0].endswith('/index.html')
    assert response[2]['Cache-Control'] == 'no-store, max-age=0'
    if allowed:
        candidate.assert_called_once_with()
        assert context['database_candidate'] == (None if unavailable else {'revision': ''})
        assert context['candidate_editable'] is True
        assert rollback.call_count == int(unavailable)
    else:
        candidate.assert_not_called()
        assert 'database_candidate' not in context
        rollback.assert_not_called()


def _storage_form_environment():
    return Environment(
        loader=DictLoader(
            {
                'form': SHARED.read_text(),
                'components/storage_tls_trust.html': (
                    ROOT / 'app/templates/components/storage_tls_trust.html'
                ).read_text(),
                'components/storage_s3_destination.html': (
                    ROOT / 'app/templates/components/storage_s3_destination.html'
                ).read_text(),
                'platform_operations/data_lifecycle/partials/_storage_configuration.html': (
                    ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_configuration.html'
                ).read_text(),
                'platform_operations/data_lifecycle/partials/_storage_cutoff.html': (
                    ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_cutoff.html'
                ).read_text(),
                'reports/storage/_historical_handling.html': (
                    ROOT / 'app/templates/reports/storage/_historical_handling.html'
                ).read_text(),
                'reports/storage/_configuration_rejection.html': (
                    ROOT / 'app/templates/reports/storage/_configuration_rejection.html'
                ).read_text(),
                'components/form_field.html': '{% macro label_row(label) %}{{ label }}{% endmacro %}{% macro input_classes() %}{% endmacro %}{% macro select_classes() %}{% endmacro %}',
                'components/table_label.html': '{% macro status_label(label, tone) %}{{ label }}{% endmacro %}',
                'integrations/components/_workspace.html': '{% macro palette_icon(icon, tone, size) %}{% endmacro %}',
                'components/action_button.html': '{% macro classes(kind) %}{% endmacro %}',
                'components/operational_callout.html': '{% macro render(title, description, icon, tone, extra_classes="", variant="neutral", compact_message=false) %}<article data-callout-variant="{{ variant }}" data-callout-compact="{{ compact_message|lower }}">{{ title }} {{ description }}</article>{% endmacro %}',
            }
        ),
        autoescape=True,
    )


@pytest.mark.parametrize(
    'candidate,editable,active,selected,has_form',
    [
        (None, True, 's3', 's3', False),
        ({'revision': '', 'status': 'Not configured'}, True, 'local', 's3', True),
        ({'revision': '', 'status': 'Not configured'}, False, 's3', 's3', False),
        ({'revision': '', 'status': 'Not configured'}, True, 'local', 'local', False),
        ({'revision': '', 'status': 'Not configured'}, True, 's3', 'local', False),
        ({'revision': '', 'status': 'Not configured'}, True, 'local', 'invalid', False),
        ({'revision': '', 'status': 'Not configured'}, True, 's3', 'invalid', True),
        ({'revision': '', 'status': 'Not configured'}, True, 'unknown', 'invalid', False),
    ],
)
def test_shared_form_distinguishes_configuration_choice_and_active_backend(
    candidate, editable, active, selected, has_form
):
    env = _storage_form_environment()
    html = env.get_template('form').render(
        database_candidate=candidate,
        candidate_editable=editable,
        candidate_title='S3 Configuration Candidate',
        candidate_title_id='candidate',
        candidate_description='Inactive candidate',
        candidate_save_url='/save',
        candidate_active_backend=active,
        candidate_selected_backend=selected,
        candidate_local_url='/storage?configure_backend=local',
        candidate_s3_url='/storage?configure_backend=s3',
        csrf_token=lambda: 'synthetic-csrf',
    )
    assert ('name="access_key_id"' in html) is has_form
    assert ('name="secret_access_key"' in html) is has_form

    from html.parser import HTMLParser

    class CredentialInputs(HTMLParser):
        def __init__(self):
            super().__init__()
            self.fields = {}

        def handle_starttag(self, tag, attrs):
            values = dict(attrs)
            if tag == 'input' and values.get('name') in {
                'access_key_id',
                'secret_access_key',
            }:
                self.fields.setdefault(values['name'], []).append(values)

    parser = CredentialInputs()
    parser.feed(html)

    if has_form:
        assert set(parser.fields) == {
            'access_key_id',
            'secret_access_key',
        }
        for fields in parser.fields.values():
            assert len(fields) == 1
            attributes = fields[0]
            assert attributes['type'] == 'password'
            assert 'required' in attributes
            assert attributes.get('value', '') == ''
    else:
        assert not parser.fields
    assert ('Configuration unavailable' in html) is (candidate is None)
    assert 'data-storage-configuration-dialog' in html
    assert 'data-kaori-dialog-open' in html
    assert 'data-kaori-dialog-close' in html
    assert 'data-kaori-dialog-reset-forms' in html
    assert ('Save Configuration' in html) is has_form
    assert 'data-storage-configuration-choice="local"' in html
    assert 'data-storage-configuration-choice="s3"' in html
    assert 'href="/storage?configure_backend=local"' in html
    assert 'href="/storage?configure_backend=s3"' in html
    assert ('Local Transition Required' in html) is (
        (selected if selected in ('local', 's3') else active) == 'local' and active != 'local'
    )
    assert ('Active: Local' in html) is (active == 'local')
    assert ('Active: S3-compatible' in html) is (active == 's3')
    assert ('Sign out from the account menu' in html) is (not editable and selected == 's3')
    if not editable and selected == 's3':
        assert 'disabled' in html and 'Endpoint URL' in html
        assert 'action="/save"' not in html
    assert 'Selected for configuration' not in html
    assert ('Local Storage Configuration' in html) is ((selected if selected in ('local', 's3') else active) == 'local')


def test_both_storage_templates_include_defined_candidate_even_on_metadata_failure():
    report = (ROOT / 'app/templates/reports/storage/index.html').read_text()
    archive = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage.html').read_text()
    assert '{% if database_candidate is defined %}' in report
    assert "{% include 'reports/storage/_database_candidate.html' %}" in report
    assert '{% if lifecycle.database_candidate is defined %}' in archive


def test_configuration_choice_preserves_domain_routes_and_post_redirects():
    report = (ROOT / 'app/templates/reports/storage/_database_candidate.html').read_text()
    archive = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_candidate.html').read_text()
    for template in (report, archive):
        assert "request.args.get('configure_backend', candidate_active_backend)" in template
        assert "configure_backend='local'" in template
        assert "configure_backend='s3'" in template
    assert 'payload.active_backend' in report
    assert 'lifecycle.storage.backend' in archive
    assert "config.get('ARCHIVE_STORAGE_BACKEND'" not in archive
    report_routes = (ROOT / 'app/reports/storage/routes.py').read_text()
    archive_routes = ROUTE.read_text()
    report_tree = ast.parse(report_routes)

    for name in (
        '_configure_development_s3',
        'save_database_storage_candidate',
        'verify_database_storage_candidate',
    ):
        handler = next(node for node in report_tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        destinations = [
            node
            for node in ast.walk(handler)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func) == 'url_for'
            and node.args
            and ast.unparse(node.args[0]) == "'reports.storage'"
            and {kw.arg: ast.unparse(kw.value) for kw in node.keywords}.get('workspace') == "'overview'"
            and {kw.arg: ast.unparse(kw.value) for kw in node.keywords}.get('configure_backend') == "'s3'"
        ]
        assert destinations, f'Missing S3 destination: {name}'
    archive_tree = ast.parse(archive_routes)

    for name in (
        'save_storage_candidate',
        'verify_storage_candidate',
    ):
        handler = next(node for node in archive_tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
        destinations = [
            node
            for node in ast.walk(handler)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func) == 'url_for'
            and node.args
            and ast.unparse(node.args[0]) == "'platform_operations.data_lifecycle.index'"
            and {kw.arg: ast.unparse(kw.value) for kw in node.keywords}.get('tab') == "'storage'"
            and {kw.arg: ast.unparse(kw.value) for kw in node.keywords}.get('configure_backend') == "'s3'"
        ]
        assert destinations, f'Missing Archive S3 destination: {name}'
    assert 'fresh=login_fresh()' in report_routes
    assert 'not fresh' in _report_service_function('_candidate_actor')
    assert 'fresh=login_fresh()' in archive_routes
    assert 'not fresh' in _archive_service_function('_storage_candidate_actor')


@pytest.mark.parametrize(
    'status,approved,editable,verify,refresh',
    [
        ('Verification required', True, True, True, False),
        ('Verified candidate', True, True, True, False),
        ('Synthetic candidate verified', True, True, True, False),
        ('Target approval required', False, True, False, False),
        ('Queued', True, True, False, True),
        ('Verifying', True, True, False, True),
        ('Verification required', True, False, False, False),
    ],
)
def test_saved_revision_verification_controls_are_authority_scoped(status, approved, editable, verify, refresh):
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={
                'revision': 'a' * 32,
                'selected_revision': 'b' * 32,
                'status': status,
                'target_approved': approved,
                'endpoint_url': 'https://storage.example.test',
                'bucket': 'candidate-bucket',
                'region': 'us-east-1',
            },
            candidate_editable=editable,
            candidate_title_id='candidate',
            candidate_description='Inactive configuration',
            candidate_save_url='/save',
            candidate_verify_url='/verify',
            candidate_active_backend='local',
            candidate_selected_backend='s3',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_approval_message='Approval required.',
            csrf_token=lambda: 'synthetic-csrf',
        )
    )
    assert ('action="/verify"' in html) is verify
    assert ('Refresh Verification' in html) is refresh
    assert ('Target Approval Required' in html) is (not approved)
    assert ('action="/save"' in html) is editable
    assert 'Saved Revision' in html and 'Active Database Revision' in html
    assert 'a' * 32 in html and 'b' * 32 in html
    assert 'Backend transition is not available' in html
    assert 'Apply Backend' not in html


@pytest.mark.parametrize('active', ['local', 's3'])
def test_local_view_only_exposes_active_verification_link(active):
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured'},
            candidate_editable=True,
            candidate_title_id='candidate',
            candidate_active_backend=active,
            candidate_selected_backend='local',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_local_location='/managed/storage' if active == 'local' else None,
            candidate_local_verify_href='/evidence',
            candidate_local_verify_label='View Evidence',
        )
    )
    assert 'Local Storage Configuration' in html
    assert ('href="/evidence"' in html) is (active == 'local')
    assert ('/managed/storage' in html) is (active == 'local')
    assert 'name="access_key_id"' not in html
    assert 'Apply Backend' not in html


def test_modal_feedback_preserves_atomic_save_and_sanitized_rejection():
    report = (ROOT / 'app/reports/storage/routes.py').read_text()
    archive = ROUTE.read_text()
    save = _report_service_function('save_report_storage_candidate')
    handler = _report_route_function('save_database_storage_candidate')

    assert save.index('feedback = stage_operational_activity(') < save.index('db.session.commit()')
    assert save.index('db.session.commit()') < save.index('return feedback')
    assert save.index('with rollback_incomplete_storage_transaction(db.session.rollback):') < save.index(
        'feedback = stage_operational_activity('
    )
    transactions = (ROOT / 'app/reports/storage/transactions.py').read_text()
    assert 'finally:\n        if not completed:\n            rollback()' in transactions
    assert handler.index('feedback = save_report_storage_candidate(') < handler.index(
        'queue_operational_feedback(feedback)'
    )
    for source in (report, archive):
        assert "'outcome': 'save_rejected'" in source
        assert "'outcome': 'verification_rejected'" in source
        assert "'feedback_delivery': 'activity_center'" in source
        assert 'code=303' in source
    assert "'feedback_delivery': 'toast'" not in archive
    assert 'queue_feedback=True' not in archive
    assert "with_for_update={'of': User}" in _archive_service_function('_storage_candidate_actor')


def test_archive_storage_dispatch_rejection_is_actionable_and_redacted():
    source = ast.parse(ROUTE.read_text())
    helper = next(
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == '_archive_submit_failure'
    )
    classes = {
        name: type(name, (RuntimeError,), {})
        for name in (
            'JobWorkerUnavailable',
            'JobQuotaExceeded',
            'StorageJobDispatchDeferred',
        )
    }
    namespace = {'current_app': SimpleNamespace(logger=Mock()), **classes}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    message = namespace['_archive_submit_failure']('dispatch', classes['JobWorkerUnavailable']('private-value'))
    assert 'maintenance worker' in message
    assert 'private-value' not in message
    assert 'writable Archive folder' not in message


def test_legacy_adoption_is_explicit_and_uses_existing_atomic_save():
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured', 'legacy_adoption_available': True},
            candidate_editable=True,
            candidate_title_id='candidate',
            candidate_active_backend='s3',
            candidate_selected_backend='s3',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_save_url='/save',
            csrf_token=lambda: 'synthetic-csrf',
        )
    )
    assert 'Adopt Existing Configuration' in html
    assert 'name="adopt_existing" value="true"' in html
    for route in ('app/reports/storage/configuration_service.py', 'app/platform_operations/data_lifecycle/service.py'):
        source = (ROOT / route).read_text()
        assert 'revision = save_candidate(legacy_adoption_values(' in source
        assert "'legacy_adopted' if adopting else 'saved'" in source


@pytest.mark.parametrize('active', ['local', 's3'])
def test_report_managed_destination_is_visible_without_claiming_activation(active):
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured'},
            candidate_editable=True,
            candidate_title_id='candidate',
            candidate_active_backend=active,
            candidate_selected_backend='local',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_local_location='/instance/artifact-storage/report',
            candidate_local_location_label='Managed Destination (Planned)',
            candidate_local_active_location='/legacy' if active == 'local' else None,
        )
    )
    assert '/instance/artifact-storage/report' in html
    assert 'Managed Destination (Planned)' in html
    assert ('Current Active Local Location' in html) is (active == 'local')
    assert ('/legacy' in html) is (active == 'local')
    assert 'Apply Backend' not in html
    assert 'name="access_key_id"' not in html


@pytest.mark.parametrize(
    'editable,active_job,committed',
    [(True, False, False), (False, False, False), (True, True, False), (True, False, True)],
)
def test_report_recovery_form_respects_verified_authority(editable, active_job, committed):
    candidate = {'revision': 'a' * 32, 'status': 'Verified candidate', 'target_approved': True}
    if not committed:
        candidate['same_target_recovery'] = {
            'epoch': 0,
            'references': [{'id': 3, 'key': 'reports/old.pdf', 'size': 10}],
            'job_active': active_job,
            'job_status': 'Running' if active_job else '',
        }
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate=candidate,
            candidate_editable=editable,
            candidate_title_id='candidate',
            candidate_active_backend='s3',
            candidate_selected_backend='s3',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_save_url='/save',
            candidate_verify_url='/verify',
            candidate_recovery_url='/recover',
            candidate_configuration_committed=committed,
            csrf_token=lambda: 'synthetic-csrf',
        )
    )
    assert ('action="/recover"' in html) is (editable and not active_job and not committed)
    assert 'name="sha256_3"' not in html
    assert ('Refresh Apply' in html) is active_job
    assert ('Committed Storage' in html) is committed


@pytest.mark.parametrize('editable', [True, False])
def test_local_operator_apply_control(editable):
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured'},
            candidate_editable=editable,
            candidate_title_id='candidate',
            candidate_active_backend='s3',
            candidate_selected_backend='local',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_recovery_url='/apply',
            candidate_local_apply={'epoch': 2},
            csrf_token=lambda: 'synthetic-csrf',
        )
    )
    assert ('action="/apply"' in html) is editable
    assert ('name="backend" value="local"' in html) is editable
    assert 'Local Transition Required' not in html
    assert 'name="access_key_id"' not in html


@pytest.mark.parametrize('editable', [True, False])
@pytest.mark.parametrize('posture', [{'epoch': 0}, {}])
def test_report_local_controls_remain_visible_for_nonfresh_session(editable, posture):
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured'},
            candidate_editable=editable,
            candidate_title_id='candidate',
            candidate_active_backend='local',
            candidate_selected_backend='local',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            candidate_local_verify_url='/verify',
            candidate_recovery_url='/apply',
            candidate_local_controls=True,
            candidate_local_apply=posture,
            csrf_token=lambda: 'synthetic-csrf',
        )
    )
    assert 'action="/verify"' in html
    assert 'Apply Configuration' in html
    assert ('action="/apply"' in html) is (editable and bool(posture))
    assert ('Authentication Required' in html) is (not editable and bool(posture))
    assert ('Local Apply information could not be loaded' in html) is (not posture)


@pytest.mark.parametrize(
    'development,fresh,allowed,external,valid_password,accepted',
    [
        (True, False, True, False, True, True),
        (True, False, True, False, False, False),
        (True, False, False, False, True, False),
        (True, False, True, True, True, False),
        (False, False, True, False, True, False),
        (False, True, True, False, True, True),
    ],
)
def test_report_storage_dev_current_password_is_request_scoped(
    monkeypatch,
    development,
    fresh,
    allowed,
    external,
    valid_password,
    accepted,
):
    from flask import Flask, session
    from werkzeug.datastructures import MultiDict

    from app.reports.storage import configuration_service as service

    actor = SimpleNamespace(
        id=1,
        is_active=True,
        is_external=external,
        auth_session_version=2,
        has_permission=lambda permission: allowed and permission == 'reports.manage_storage',
    )

    store = Mock()
    store.get.return_value = actor
    assure = Mock(side_effect=None if valid_password else ValueError('Wrong password'))

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(service, 'validate_csrf', Mock())
    monkeypatch.setattr(service, 'development_report_storage', lambda: development)
    monkeypatch.setattr(service, 'storage_configuration_available', lambda: development)
    monkeypatch.setattr(service, 'require_personal_factor_assurance', assure)

    app = Flask(__name__)
    app.secret_key = 'synthetic-test-only'

    with app.test_request_context():
        session['_user_id'] = '1:2'
        session['_fresh'] = fresh
        original_session = dict(session)

        def invoke(*, allow=False):
            return service._candidate_actor(
                actor_id=1,
                session_identifier=session['_user_id'],
                fresh=fresh,
                values=MultiDict(
                    {
                        'csrf_token': 'synthetic',
                        'current_password': 'test',
                    }
                ),
                allow_development_reauthentication=allow,
            )

        if accepted:
            assert invoke(allow=True) is actor
            assert assure.call_args.kwargs['strict_primary'] is True
            assert assure.call_args.args == (actor, 'test')
        else:
            with pytest.raises(ValueError):
                invoke(allow=True)

        if not fresh:
            with pytest.raises(ValueError):
                invoke()

        assert dict(session) == original_session

    assert store.get.call_args.kwargs == {
        'with_for_update': {'of': service.User},
        'populate_existing': True,
    }
    store.commit.assert_not_called()


@pytest.mark.parametrize('backend', ['local', 's3'])
def test_development_report_storage_single_action(backend):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend=backend,
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_recovery_url='/apply',
        candidate_local_apply={'epoch': 0},
        candidate_local_location='/instance/artifact-storage/report',
        csrf_token=lambda: 'synthetic',
    )
    assert 'Verify &amp; Save' in html
    assert 'data-storage-configuration-clean-url' in html
    assert 'id="candidate-configuration-form"' in html
    footer = html.split('<footer', 1)[1].split('</footer>', 1)[0]
    assert 'form="candidate-configuration-form"' in footer
    assert 'Verify &amp; Save' in footer
    assert 'Cancel' in footer
    assert 'Current KAORI Password' not in html
    assert 'Apply Configuration' not in html
    assert 'Saved Revision' not in html
    assert ('name="access_key_id"' in html) is (backend == 's3')
    assert ('name="local_path"' in html) is (backend == 'local')


def test_report_storage_modal_close_cleans_navigation_parameters():
    source = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert "dialog.matches('[data-storage-configuration-clean-url]')" in source
    assert "[ 'open_configuration', 'configure_backend', 'configuration_job', 'configuration_failed', ]" in ' '.join(
        source.split()
    )
    assert 'window.history.replaceState(window.history.state' in source
    assert "dialog.removeAttribute('data-kaori-dialog-auto-open')" in source
    assert "'htmx:abort'" in source


def test_report_storage_modal_waits_for_actual_worker_outcome():
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_configuration_status.html'] = (
        ROOT / 'app/templates/reports/storage/_configuration_status.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend='local',
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_local_apply={'epoch': 0},
        configuration_job=SimpleNamespace(id=12, status='running'),
        url_for=lambda *_a, **_kw: '/status?job_id=12',
    )
    assert 'data-report-storage-configuration-poll' in html
    assert 'hx-get="/status?job_id=12"' in html
    assert 'Verifying Storage' in html
    assert 'Verify &amp; Save' not in html
    assert 'name="local_path"' not in html


@pytest.mark.parametrize(
    ('stage', 'exception', 'expected'),
    [
        ('authorization', ValueError, 'session'),
        ('input', ValueError, 'settings'),
        ('selection', ValueError, 'Refresh'),
        ('audit', RuntimeError, 'PostgreSQL'),
        ('dispatch', RuntimeError, 'dispatcher'),
        ('dispatch', type('JobWorkerUnavailable', (RuntimeError,), {}), 'maintenance worker'),
        ('dispatch', type('JobQuotaExceeded', (RuntimeError,), {}), 'active job limit'),
        ('dispatch', type('StorageJobDispatchDeferred', (RuntimeError,), {}), 'Storage is busy'),
    ],
)
def test_report_configuration_submission_failure_is_actionable_and_redacted(stage, exception, expected):
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == '_configuration_submit_failure'
    )
    logger = Mock()
    classes = {
        name: type(name, (RuntimeError,), {})
        for name in (
            'JobWorkerUnavailable',
            'JobQuotaExceeded',
            'StorageJobDispatchDeferred',
        )
    }
    if exception.__name__ in classes:
        classes[exception.__name__] = exception
    namespace = {'logger': logger, **classes}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    result = namespace['_configuration_submit_failure'](stage, exception('synthetic-private-value'))
    assert expected in result
    assert 'synthetic-private-value' not in result
    assert 'synthetic-private-value' not in repr(logger.warning.call_args)


@pytest.mark.parametrize(
    'relative_path',
    [
        'app/reports/storage/configuration_service.py',
        'app/reports/storage/recovery.py',
    ],
)
def test_report_storage_actor_lock_targets_only_users(relative_path):
    """PostgreSQL must not lock the nullable eager-loaded role join."""
    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import Session

    from app.models.user import User

    tree = ast.parse((ROOT / relative_path).read_text())
    scope = tree
    if relative_path.endswith('/configuration_service.py'):
        scope = next(
            node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_candidate_actor'
        )
    actor_get = next(
        node
        for node in ast.walk(scope)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == 'db.session.get'
        and len(node.args) >= 2
        and ast.unparse(node.args[0]) == 'User'
        and ast.unparse(node.args[1]) == 'actor_id'
        and any(keyword.arg == 'with_for_update' for keyword in node.keywords)
    )
    kwargs = {keyword.arg: ast.unparse(keyword.value) for keyword in actor_get.keywords}
    assert kwargs['with_for_update'] == "{'of': User}"
    assert kwargs['populate_existing'] == 'True'

    class StatementCaptured(Exception):
        pass

    with Session() as store:

        @event.listens_for(store, 'do_orm_execute')
        def capture(state):
            sql = str(state.statement.compile(dialect=postgresql.dialect()))
            assert 'LEFT OUTER JOIN roles' in sql
            assert sql.endswith('FOR UPDATE OF users')
            raise StatementCaptured

        with pytest.raises(StatementCaptured):
            store.get(User, 1, with_for_update={'of': User}, populate_existing=True)


@pytest.mark.parametrize(
    ('state', 'title'),
    [
        ('success', 'Report Storage Saved'),
        ('warning', 'Report Storage Verification Incomplete'),
        ('failed', 'Report Storage Configuration Failed'),
    ],
)
def test_report_storage_terminal_modal_stops_polling(state, title):
    env = _storage_form_environment()
    html = env.get_template('form').render(
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend='local',
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_local_apply={'epoch': 0},
        candidate_editable=True,
        configuration_result={
            'state': state,
            'title': title,
            'message': 'Persisted result',
            'icon': 'info',
            'tone': 'info',
        },
    )
    assert title in html
    assert 'data-report-storage-configuration-terminal' in html
    assert 'data-report-storage-configuration-poll' not in html
    assert 'Verify &amp; Save' not in html
    assert '>Done</button>' in html
    assert ('Edit Settings' in html) is (state != 'success')


@pytest.mark.parametrize(
    ('status', 'summary', 'expected'),
    [
        ('succeeded', {'outcome': 'committed', 'active_verification_required': False}, 'success'),
        ('succeeded', {'outcome': 'committed', 'active_verification_required': True}, 'warning'),
        ('succeeded', {'active_verification_required': False}, 'failed'),
        ('failed', {}, 'failed'),
    ],
)
def test_report_storage_terminal_result_requires_committed_evidence(status, summary, expected):
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == '_configuration_result'
    )
    namespace = {'JobExecution': object}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    result = namespace['_configuration_result'](
        SimpleNamespace(status=status, result_summary_json=summary, error_code=None)
    )
    assert result['state'] == expected


def test_report_storage_capacity_feedback_uses_bounded_job_code():
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == '_configuration_result'
    )
    namespace = {'JobExecution': object}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    result = namespace['_configuration_result'](
        SimpleNamespace(
            status='failed',
            result_summary_json={},
            error_code='report_local_relocation_capacity',
            error_message='synthetic-private-value',
        )
    )
    assert 'insufficient free space' in result['message']
    assert 'synthetic-private-value' not in repr(result)


@pytest.mark.parametrize(
    'epoch, revision, accepted',
    [
        (3, 'new', True),
        (4, 'new', False),
        (3, 'old', False),
    ],
)
def test_report_configuration_post_commit_proof_matches_exact_local_identity(monkeypatch, epoch, revision, accepted):
    from app.artifact_storage import local_profile, runtime_lock
    from app.reports.storage import tasks

    monkeypatch.setattr(
        runtime_lock,
        'runtime_selection',
        lambda _: SimpleNamespace(
            epoch=epoch,
            source='committed',
            revision=None,
        ),
    )
    monkeypatch.setattr(local_profile, 'require_local_profile', lambda _: SimpleNamespace(revision=revision))
    monkeypatch.setattr(tasks, 'get_configured_storage_backend_name', lambda: 'local')
    verify = Mock(return_value={'verified': True, 'readback_verified': True, 'cleanup_confirmed': True})
    monkeypatch.setattr(tasks, 'verify_active_report_storage', verify)
    receipt = {'backend': 'local', 'epoch': 3, 'target_revision': 'new', 'revision': None}
    if accepted:
        assert tasks._verify_applied_report_storage(receipt)
        verify.assert_called_once()
    else:
        with pytest.raises(tasks.ReportStorageConfigurationChanged):
            tasks._verify_applied_report_storage(receipt)
        verify.assert_not_called()


def test_invalid_local_path_is_checked_before_dispatch_and_rechecked_in_worker():
    handler = _report_service_function('submit_report_local_configuration')
    assert handler.index('validate_local_directory_boundary(local_path') < handler.index(
        'enqueue_report_storage_recovery('
    )
    worker = (ROOT / 'app/reports/storage/local_configuration.py').read_text()
    assert 'root = validate_local_directory_boundary(value)' in worker
    assert worker.index('root = validate_local_directory_boundary(value)') < worker.index('root.mkdir(')


def test_degraded_storage_keeps_permission_guarded_existing_modal():
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    template = (ROOT / 'app/templates/reports/_unavailable.html').read_text()
    assert 'recovery_context = _development_storage_recovery_context(' in source
    assert 'recovery_context=recovery_context' in source
    assert "recovery_context and current_user.has_permission('reports.manage_storage')" in template
    assert "{% include 'components/storage_candidate_form.html' %}" in template


@pytest.mark.parametrize('active', ['local', 's3'])
@pytest.mark.parametrize('selected', ['local', 's3'])
def test_degraded_report_configuration_keeps_both_backend_choices(active, selected):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True,
        candidate_title_id='recovery',
        candidate_simple_flow=True,
        candidate_active_backend=active,
        candidate_selected_backend=selected,
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_recovery_url='/apply',
        candidate_local_apply={'epoch': 0},
        candidate_local_location='/instance/artifact-storage/report',
        csrf_token=lambda: 'synthetic',
    )
    assert 'data-storage-configuration-choice="local"' in html
    assert 'data-storage-configuration-choice="s3"' in html
    assert ('action="/save"' in html) is (selected == 's3')
    assert ('action="/apply"' in html) is (selected == 'local')
    assert ('name="secret_access_key"' in html) is (selected == 's3')
    assert 'Verify &amp; Save' in html


def test_degraded_backend_choice_uses_metadata_and_existing_save_route():
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    helper = source.split('def _development_storage_recovery_context(', 1)[1].split('@permission_required', 1)[0]
    assert 'load_report_recovery_metadata()' in helper

    service_source = (ROOT / 'app/reports/storage/service.py').read_text()

    service_tree = ast.parse(service_source)

    recovery = next(
        node
        for node in service_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == 'load_report_recovery_metadata'
    )

    candidate = next(
        node
        for node in service_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == 'load_report_candidate_metadata'
    )

    recovery_code = ast.unparse(recovery)

    assert 'load_report_candidate_metadata(recovery=True)' in recovery_code
    assert 'candidate_presentation()' in ast.unparse(candidate)
    assert 'get_report_storage_payload(' not in recovery_code
    assert "request.args.get('configure_backend', active_backend)" in helper
    assert "url_for('reports.save_database_storage_candidate')" in helper
    assert 'get_report_storage_payload(' not in helper
    template = (ROOT / 'app/templates/reports/_unavailable.html').read_text()
    assert 'database_candidate=recovery_context.database_candidate' in template
    assert 'candidate_local_recovery_only' not in template


@pytest.mark.parametrize('backend', ['local', 's3'])
def test_storage_modal_rejection_keeps_compact_feedback_and_editable_form(backend):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True,
        candidate_title_id='recovery',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend=backend,
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_recovery_url='/apply',
        candidate_local_apply={'epoch': 0},
        candidate_local_location='/instance/artifact-storage/report',
        csrf_token=lambda: 'synthetic',
        configuration_failed=True,
        configuration_failure_message='Review the destination.',
    )
    assert 'data-storage-configuration-feedback="rejected"' in html
    assert 'role="alert"' in html
    assert 'data-callout-variant="semantic"' in html
    assert 'data-callout-compact="true"' in html
    assert html.index('data-storage-configuration-feedback="rejected"') < html.index('id="recovery-configuration-form"')
    assert 'data-storage-configuration-choice="local"' in html
    assert 'data-storage-configuration-choice="s3"' in html
    assert 'Verify &amp; Save' in html
    if backend == 'local':
        assert 'aria-describedby="recovery-local-path-help"' in html
        assert 'id="recovery-local-path-help"' in html
    else:
        assert 'name="secret_access_key"' in html


@pytest.mark.parametrize('backend', ['local', 's3'])
@pytest.mark.parametrize('simple', [True, False])
def test_storage_backend_selection_swaps_only_dialog_content(backend, simple):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=simple,
        candidate_active_backend='local',
        candidate_selected_backend=backend,
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_recovery_url='/apply',
        candidate_local_apply={'epoch': 0} if simple else {},
        candidate_local_location='/instance/artifact-storage/report',
        csrf_token=lambda: 'synthetic',
    )
    assert html.count('id="candidate-content"') == 1
    assert 'data-storage-configuration-content' in html
    assert 'hx-get="/local"' in html and 'hx-get="/s3"' in html
    assert html.count('hx-target="#candidate-content"') == 2
    assert html.count('hx-select="#candidate-content"') == 2
    assert html.count('hx-swap="outerHTML show:none"') == 2
    navigation = html.split('aria-label="Storage configuration backend">', 1)[1].split('</nav>', 1)[0]

    assert navigation.count('hx-push-url="false"') == 2

    if simple and backend == 's3':
        submission = html.split('hx-post="/save"', 1)[1].split('>', 1)[0]
        assert 'hx-push-url="false"' in submission
    assert html.count('hx-sync="closest dialog:replace"') == 2
    assert html.index('id="candidate-content"') < html.index('<footer') < html.index('</dialog>')
    assert ('name="secret_access_key"' in html) is (backend == 's3')


def test_degraded_storage_htmx_selection_preserves_fragment_identity():
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    assert "request.headers.get('HX-Target') == 'report-database-candidate-title-content'" in source
    assert "render_template('components/storage_candidate_form.html', **recovery_context)" in source
    assert "'candidate_title_id': 'report-database-candidate-title'" in source
    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert '[data-storage-configuration-choice][hx-get]' in script
    assert "window.htmx?.trigger(choice, 'htmx:abort')" in script


@pytest.mark.parametrize('style, expected', [(None, 'true'), (True, 'true'), (False, 'false')])
def test_simple_s3_form_defaults_path_style_without_overriding_saved_style(style, expected):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    candidate = {'revision': '', 'status': 'Not configured'}
    if style is not None:
        candidate['force_path_style'] = style
    html = env.get_template('form').render(
        database_candidate=candidate,
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend='s3',
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_local_apply={'epoch': 0},
        csrf_token=lambda: 'synthetic',
    )
    assert f'<option value="{expected}" selected>' in html
    assert 'hx-post="/save"' in html
    assert 'hx-target="#candidate-feedback"' in html
    assert 'id="candidate-feedback"' in html
    assert 'data-report-s3-configuration-submit' in html


@pytest.mark.parametrize(
    'reason, expected',
    [
        ('Storage addressing style differs from the deployment target.', 'Addressing Style differs'),
        ('Storage bucket differs from the deployment target.', 'Bucket differs'),
        ('Storage endpoint is outside approved outbound origins.', 'approved outbound origin'),
        ('Archive and Report targets must be independent.', 'separate buckets'),
        ('synthetic-private-value', 'could not be qualified'),
    ],
)
def test_s3_target_rejection_uses_allowlisted_public_reason(reason, expected):
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == '_configuration_submit_failure'
    )
    logger = Mock()
    namespace = {
        'logger': logger,
        **{
            name: type(name, (RuntimeError,), {})
            for name in (
                'JobWorkerUnavailable',
                'JobQuotaExceeded',
                'StorageJobDispatchDeferred',
            )
        },
    }
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    message = namespace['_configuration_submit_failure']('candidate_target', ValueError(reason))
    assert expected in message
    assert 'synthetic-private-value' not in message
    assert reason not in repr(logger.warning.call_args)


def test_s3_precommit_rejection_swaps_feedback_without_echoing_form():
    helper = _report_route_function('_configure_development_s3')
    service = _report_service_function('submit_report_s3_configuration')
    assert "stage = 'candidate_save'" in service
    assert "stage = 'candidate_target'" in service
    assert 'submit_report_s3_configuration(' in helper
    assert 'except ReportStorageSubmissionError as submission_error:' in helper
    assert 'stage, exc = (submission_error.stage, submission_error.error)' in helper
    assert "if partial_feedback and stage not in {'audit', 'dispatch'}:" in helper
    assert "'reports/storage/_configuration_rejection.html', configuration_failure_message=message" in ' '.join(
        helper.split()
    )
    assert "'HX-Redirect': destination" in helper
    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert '[data-report-s3-configuration-submit].htmx-request' in script
    assert 'form.querySelectorAll(\'input[type="password"]\')' in script


def test_simple_s3_form_does_not_require_original_reader():
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    candidate = {
        'revision': '',
        'status': 'Not configured',
        'historical_reader': {
            'required': True,
            'endpoint_url': 'https://storage.example.invalid',
            'bucket': 'old-bucket',
            'prefix': 'reports',
        },
    }
    html = env.get_template('form').render(
        database_candidate=candidate,
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend='s3',
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_local_apply={'epoch': 0},
        csrf_token=lambda: 'synthetic',
    )
    assert 'Original S3 Reports' not in html
    assert 'name="legacy_access_key_id"' not in html
    assert 'name="legacy_secret_access_key"' not in html
    assert 'old-bucket' not in html
    assert 'name="secret_access_key"' in html


@pytest.mark.parametrize('backend', ['local', 's3'])
def test_configuration_does_not_present_historical_disposition(backend):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    historical = {
        'count': 2,
        'scope': 'a' * 64,
        'endpoint_url': 'https://storage.example.invalid',
        'bucket': 'previous-bucket',
        'prefix': 'reports',
    }
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'historical_handling': historical},
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='s3',
        candidate_selected_backend=backend,
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_recovery_url='/apply',
        candidate_local_apply={'epoch': 1, 'historical_handling': historical},
        candidate_local_location='/instance/artifact-storage/report',
        csrf_token=lambda: 'synthetic',
    )
    assert 'Historical Artifact Handling' not in html
    assert 'name="historical_ack"' not in html
    assert 'previous-bucket' not in html
    assert 'Verify &amp; Save' in html


def test_s3_configuration_verifies_target_without_historical_acknowledgement():
    source = ast.parse((ROOT / 'app/reports/storage/configuration_service.py').read_text())
    configure = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == 'submit_report_s3_configuration'
    )
    calls = {
        node.func.id: node.lineno
        for node in ast.walk(configure)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert 'validate_historical_acknowledgement' not in calls
    assert 'parse_historical_choice' not in calls
    assert calls['save_candidate'] < calls['stage_candidate_target']
    assert calls['stage_candidate_target'] < calls['enqueue_report_storage_recovery']


def test_local_configuration_validates_path_without_historical_acknowledgement():
    source = ast.parse((ROOT / 'app/reports/storage/configuration_service.py').read_text())
    configure = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == 'submit_report_local_configuration'
    )
    calls = {
        node.func.id: node.lineno
        for node in ast.walk(configure)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert 'validate_historical_acknowledgement' not in calls
    assert 'parse_historical_choice' not in calls
    assert calls['validate_local_directory_boundary'] < calls['enqueue_report_storage_recovery']


def test_acknowledgement_failure_uses_specific_redacted_feedback():
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == '_configuration_submit_failure'
    )
    logger = Mock()
    namespace = {
        'logger': logger,
        **{
            name: type(name, (RuntimeError,), {})
            for name in ('JobWorkerUnavailable', 'JobQuotaExceeded', 'StorageJobDispatchDeferred')
        },
    }
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    feedback = namespace['_configuration_submit_failure']
    message = 'Acknowledge the loss of historical download access.'
    assert feedback('historical_acknowledgement', ValueError(message)) == message
    assert feedback('candidate_target', ValueError('Unexpected ambient AWS trust configuration.')) == (
        'Review the deployment AWS TLS trust configuration.'
    )
    assert 'synthetic-private-value' not in feedback(
        'historical_acknowledgement', ValueError('synthetic-private-value')
    )


def test_native_dialog_acknowledgement_gate_uses_form_associated_submit_and_reset():
    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert 'ack.required = disconnect' in script
    assert 'ack.disabled = !disconnect' in script
    assert 'if (!disconnect) ack.checked = false' in script
    assert 'for (const control of form.elements)' in script
    assert 'control.disabled = disconnect && !ack.checked' in script
    assert 'ack.reportValidity()' in script
    assert "['historical_handling', 'historical_ack'].includes(input.name)" in script


@pytest.mark.parametrize('mode', ['', 'system', 'custom'])
def test_simple_s3_form_exposes_only_approved_tls_modes(mode):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured', 'trust_mode': mode},
        candidate_editable=True,
        candidate_title_id='candidate',
        candidate_simple_flow=True,
        candidate_active_backend='local',
        candidate_selected_backend='s3',
        candidate_local_url='/local',
        candidate_s3_url='/s3',
        candidate_save_url='/save',
        candidate_local_apply={'epoch': 0},
        csrf_token=lambda: 'synthetic',
    )
    html = ' '.join(html.split())
    assert 'System CA Trust' in html and 'Custom CA Trust' in html
    assert 'Certificate and hostname verification are always required.' in html
    assert 'enctype="multipart/form-data"' in html
    assert 'hx-encoding="multipart/form-data"' in html
    assert 'type="file" name="ca_file"' in html
    if mode:
        assert f'name="trust_mode" value="{mode}" required checked' in html
    else:
        assert 'name="trust_mode" value="system" required checked' not in html
        assert 'name="trust_mode" value="custom" required checked' not in html
    panel = html.split('data-storage-custom-ca', 1)[1].split('>', 1)[0]
    assert ('hidden' in panel) == (mode != 'custom')
    file_tag = html.split('type="file" name="ca_file"', 1)[1].split('>', 1)[0]
    assert ('disabled' in file_tag) == (mode != 'custom')
    assert 'name="ca_bundle"' not in html
    assert 'name="verify_ssl"' not in html


def test_simple_s3_dispatch_passes_expected_trust_to_admission():
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    route = _report_route_function('_configure_development_s3')
    helper = _report_service_function('submit_report_s3_configuration')

    assert 'load_uploaded_ca=_submitted_storage_ca' in route
    assert "trust_mode=values['trust_mode']" in helper
    assert 'uploaded_ca=uploaded_ca' in helper
    assert 'require_custom_ca_file=True' in helper

    assert helper.index('load_uploaded_ca()') < helper.index('save_candidate(values)')
    assert helper.index('stage_candidate_target(') < helper.index('db.session.commit()')
    assert helper.index('db.session.commit()') < helper.index('enqueue_report_storage_recovery(')

    assert 'Storage TLS trust mode differs from approved endpoint trust.' in source


def test_storage_file_control_is_reset_when_system_trust_selected():
    source = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert 'panel.hidden = !custom' in source
    assert 'file.disabled = !custom' in source
    assert "if (!custom) file.value = ''" in source
    assert 'form.reset() syncStorageTrust(form)' in ' '.join(source.split())


def test_report_domain_policy_uses_password_proven_dev_reauthentication():
    route = _report_route_function('save_report_domain_policy')
    code = _report_service_function('save_report_policy_configuration')
    tree = ast.parse(code)

    actor = next(
        node for node in ast.walk(tree) if isinstance(node, ast.Call) and ast.unparse(node.func) == '_candidate_actor'
    )

    keywords = {kw.arg: ast.unparse(kw.value) for kw in actor.keywords}

    assert keywords == {
        'actor_id': 'actor_id',
        'session_identifier': 'session_identifier',
        'fresh': 'fresh',
        'values': 'values',
        'allow_development_reauthentication': 'True',
    }

    assert "actor.has_permission('reports.manage_schedules')" in code
    assert "expected_revision=int(values['revision'])" in code
    assert 'REPORT_DOMAIN_POLICY_SAVE=FAIL stage=%s error=%s' in route
    assert 'save_report_policy_configuration(' in route
    assert 'db.session.rollback()' in code
    assert 'db.session.commit()' in code
    assert code.index('stage_operational_activity(') < code.index('db.session.commit()')


@pytest.mark.parametrize('mode', ['system', 'custom'])
def test_archive_explicit_tls_reuses_shared_public_ca_controls(mode):
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured', 'trust_mode': mode},
            candidate_editable=True,
            candidate_explicit_tls=True,
            candidate_archive_flow=True,
            archive_apply_epoch=19,
            candidate_title_id='archive',
            candidate_domain_label='Archive Storage',
            candidate_active_backend='s3',
            candidate_selected_backend='s3',
            candidate_save_url='/save',
            candidate_verify_url='/verify',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            csrf_token=lambda: 'synthetic',
        )
    )
    html = ' '.join(html.split())
    assert 'enctype="multipart/form-data"' in html
    assert f'name="trust_mode" value="{mode}" required checked' in html
    assert 'type="file" name="ca_file"' in html
    panel = html.split('data-storage-custom-ca', 1)[1].split('>', 1)[0]
    assert ('hidden' in panel) == (mode != 'custom')
    assert 'Verify &amp; Save' in html
    assert 'name="activate_storage" value="true"' in html
    assert 'name="historical_ack"' not in html
    assert 'name="configure_and_verify" value="true"' in html
    assert 'name="current_password"' not in html
    assert 'form="archive-configuration-form"' in html


def test_archive_candidate_uses_runtime_backend_and_explicit_trust_before_commit():
    source = ROUTE.read_text()
    handler = _archive_service_function('save_archive_storage_configuration')

    assert 'load_uploaded_ca=submitted_storage_ca' in source
    assert 'uploaded_ca = load_uploaded_ca() if explicit_tls else None' in handler
    assert handler.index('stage_candidate_target(') < handler.index('db.session.commit()')
    assert "trust_mode=values['trust_mode']" in handler
    assert 'uploaded_ca=uploaded_ca' in handler
    assert 'require_custom_ca_file=True' in handler

    template = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_candidate.html').read_text()

    assert 'lifecycle.storage.backend' in template
    assert "config.get('ARCHIVE_STORAGE_BACKEND'" not in template


def test_archive_local_configuration_is_read_only_without_transition_authority():
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured'},
            candidate_editable=True,
            candidate_archive_flow=True,
            candidate_title_id='archive',
            candidate_domain_label='Archive Storage',
            candidate_active_backend='s3',
            candidate_selected_backend='local',
            candidate_local_location='/managed/archive',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            csrf_token=lambda: 'synthetic',
        )
    )
    assert 'Storage Location' in html and '/managed/archive' in html
    assert 'Storage Configuration Unavailable' in html
    assert 'name="local_path"' not in html
    assert 'Verify &amp; Save' not in html


def test_archive_combined_candidate_dispatch_follows_save_commit():
    source = ROUTE.read_text()
    handler = source.split('def save_storage_candidate()', 1)[1].split('def verify_storage_candidate()', 1)[0]

    save = _archive_service_function('save_archive_storage_configuration')
    dispatch = _archive_service_function('dispatch_archive_candidate_configuration')

    assert 'simple_storage_configuration=combined' in save
    assert "combined = explicit_tls and values.get('configure_and_verify') == 'true'" in save
    assert save.index('stage_operational_activity(') < save.index('db.session.commit()')
    assert handler.index('save_archive_storage_configuration(') < handler.index(
        'dispatch_archive_candidate_configuration('
    )

    assert '_enqueue_archive_configuration(' in dispatch
    assert '_enqueue_storage_candidate_verification(revision, actor_id)' in dispatch
    assert '_enqueue_storage_candidate_verification(' not in save
    assert '_enqueue_archive_configuration(' not in save
    assert 'Archive Candidate Saved; Verification Not Queued' in handler
    assert 'commit_prepared_selection' not in save
    assert 'commit_prepared_selection' not in dispatch
    assert 'commit_prepared_selection' not in handler


@pytest.mark.parametrize(
    'development,simple,fresh,active,external,generation,allowed,accepted,proof',
    [
        (True, True, False, True, False, 2, True, True, False),
        (True, True, True, True, False, 2, True, True, False),
        (True, True, False, False, False, 2, True, False, False),
        (True, True, False, True, True, 2, True, False, False),
        (True, True, False, True, False, 1, True, False, False),
        (True, True, False, True, False, 2, False, False, False),
        (False, True, False, True, False, 2, True, False, False),
        (False, True, True, True, False, 2, True, True, True),
        (True, False, False, True, False, 2, True, True, True),
    ],
)
def test_archive_configuration_session_preserves_actor_and_native_proof(
    monkeypatch,
    development,
    simple,
    fresh,
    active,
    external,
    generation,
    allowed,
    accepted,
    proof,
):
    from flask import Flask, session
    from werkzeug.datastructures import MultiDict

    from app.platform_operations.data_lifecycle import service

    actor = SimpleNamespace(
        id=1,
        is_active=active,
        is_external=external,
        auth_session_version=2,
        has_permission=lambda permission: allowed and permission == 'platform_operations.manage_data_lifecycle',
    )

    store = Mock()
    store.get.return_value = actor

    assure = Mock()
    csrf = Mock()

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(service, 'validate_csrf', csrf)
    monkeypatch.setattr(service, 'require_personal_factor_assurance', assure)
    monkeypatch.setattr(
        service,
        'storage_configuration_available',
        lambda: development,
    )

    app = Flask(__name__)
    app.secret_key = 'synthetic-test-only'

    with app.test_request_context():
        session['_user_id'] = f'1:{generation}'
        session['_fresh'] = fresh
        original_session = dict(session)

        def invoke():
            return service._storage_candidate_actor(
                actor_id=1,
                session_identifier=session['_user_id'],
                fresh=fresh,
                values=MultiDict(
                    {
                        'csrf_token': 'synthetic',
                        'current_password': 'test',
                    }
                ),
                simple_storage_configuration=simple,
            )

        if accepted:
            assert invoke() is actor
        else:
            with pytest.raises(ValueError):
                invoke()

        assert dict(session) == original_session

    csrf.assert_called_once_with('synthetic')

    store.get.assert_called_once_with(
        service.User,
        1,
        with_for_update={'of': service.User},
        populate_existing=True,
    )

    assert assure.call_count == int(proof)

    if proof:
        assert assure.call_args.kwargs['strict_primary'] is True
        assert assure.call_args.args == (actor, 'test')


def test_archive_password_exception_is_explicit_and_capability_scoped():
    save = _archive_service_function('save_archive_storage_configuration')
    verify = _archive_service_function('submit_archive_candidate_verification')
    actor = _archive_service_function('_storage_candidate_actor')

    assert "combined = explicit_tls and values.get('configure_and_verify') == 'true'" in save
    assert 'explicit_tls = storage_configuration_available()' in save
    assert "fields.add('current_password')" in save
    assert 'if storage_configuration_available() and adopting:' in save
    assert "simple_retry = storage_configuration_available() and values.get('simple_configuration') == 'true'" in verify
    assert "fields.add('simple_configuration' if simple_retry else 'current_password')" in verify
    assert 'simple_storage_configuration=combined' in save
    assert 'simple_storage_configuration=simple_retry' in verify
    assert 'if not (simple_storage_configuration and storage_configuration_available()):' in actor
    assert 'require_personal_factor_assurance(' in actor
    assert 'strict_primary=True' in actor


def test_archive_local_configuration_has_real_form_and_footer_action():
    html = (
        _storage_form_environment()
        .get_template('form')
        .render(
            database_candidate={'revision': '', 'status': 'Not configured'},
            candidate_editable=True,
            candidate_archive_flow=True,
            archive_apply_epoch=0,
            candidate_title_id='archive',
            candidate_domain_label='Archive Storage',
            candidate_active_backend='s3',
            candidate_selected_backend='local',
            candidate_local_location='/managed/archive',
            candidate_local_apply_url='/apply',
            candidate_local_url='/local',
            candidate_s3_url='/s3',
            csrf_token=lambda: 'synthetic',
        )
    )
    html = ' '.join(html.split())
    assert 'action="/apply"' in html
    assert 'type="text" name="local_path" value="/managed/archive" required maxlength="1024"' in html
    assert 'name="historical_ack"' not in html
    assert 'form="archive-configuration-form" disabled' not in html
    assert 'name="epoch" value="0"' in html
    assert 'form="archive-configuration-form"' in html
    assert 'Verify &amp; Save' in html
    assert 'name="current_password"' not in html


def test_archive_apply_uses_global_configuration_capability():
    local = _archive_service_function('submit_archive_local_configuration')
    save = _archive_service_function('save_archive_storage_configuration')

    assert 'if not storage_configuration_available():' in local
    assert 'simple_storage_configuration=True' in local
    assert '_archive_configuration_epoch(values)' in local
    assert '_enqueue_archive_configuration(' in local
    assert "activate = combined and values.get('activate_storage') == 'true'" in save
    assert local.index('db.session.commit()') < local.index('_enqueue_archive_configuration(')


def test_archive_local_path_is_validated_and_carried_to_worker():
    local = _archive_service_function('submit_archive_local_configuration')

    assert "validate_managed_local_directory(values['local_path'].strip(), domain='archive')" in local
    assert "backend='local', revision=None, local_path=local_path" in local

    worker = (ROOT / 'app/platform_operations/data_lifecycle/storage_apply.py').read_text()

    shared = (ROOT / 'app/artifact_storage/configuration.py').read_text()

    assert "local_path = payload['local_path']" in shared
    assert 'stage_configured_local_profile(domain, local_path, actor_id=actor.id)' in shared
    assert "stage_storage_configuration('archive', job)" in worker
    assert 'with storage_runtime_pair_lock():' in worker

    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert 'data-archive-historical-cutoff' not in script


def test_archive_s3_submission_preserves_unsaved_fields_on_precommit_rejection():
    source = ROUTE.read_text()
    handler = source.split('def save_storage_candidate()', 1)[1].split('def verify_storage_candidate()', 1)[0]
    assert "request.headers.get('HX-Target') == 'archive-database-candidate-title-feedback'" in handler
    assert "if partial_feedback and stage != 'audit':" in handler
    assert "'reports/storage/_configuration_rejection.html', configuration_failure_message=message" in ' '.join(
        handler.split()
    )
    assert "'HX-Redirect': destination" in handler
    assert 'queue_feedback=True' not in handler
    template = (
        ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_configuration.html'
    ).read_text()
    assert 'data-report-s3-configuration-submit hx-post="{{ candidate_save_url }}"' in ' '.join(template.split())
    assert 'hx-target="#{{ candidate_title_id }}-feedback"' in template
    assert 'hx-encoding="multipart/form-data"' in template
    assert 'hx-sync="closest dialog:drop"' in template


def _archive_service_function(name: str) -> str:
    path = ROOT / 'app/platform_operations/data_lifecycle/service.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))

    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)

    return ast.unparse(function)


@pytest.mark.parametrize('activate', (True, False))
@pytest.mark.parametrize(
    'failure',
    ('none', 'actor', 'target', 'audit', 'commit', 'dispatch'),
)
def test_archive_application_commit_and_dispatch_boundary(
    monkeypatch,
    activate,
    failure,
):
    from werkzeug.datastructures import MultiDict

    from app.platform_operations.data_lifecycle import service

    events = []
    error = RuntimeError('Synthetic transaction failure')

    actor = SimpleNamespace(id=17, auth_session_version=8)
    job = SimpleNamespace(id=25)
    revision = 'a' * 32

    def step(name, result=None):
        def execute(*args, **kwargs):
            events.append(name)
            if failure == name:
                raise error
            return result

        return Mock(side_effect=execute)

    store = Mock()
    store.flush = step('flush')
    store.commit = step('commit')
    store.rollback = step('rollback')

    actor_gate = step('actor', actor)
    epoch_gate = step('epoch', 19)
    upload = step('ca', b'synthetic-public-ca')
    save = step('save', revision)
    target = step('target', True)
    audit = step('audit')
    apply = step('dispatch', (job, True))
    verify = step('dispatch', (job, True))

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(service, 'storage_configuration_available', lambda: True)
    monkeypatch.setattr(service, '_storage_candidate_actor', actor_gate)
    monkeypatch.setattr(service, '_archive_configuration_epoch', epoch_gate)
    monkeypatch.setattr(service, 'save_candidate', save)
    monkeypatch.setattr(service, 'stage_candidate_target', target)
    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    monkeypatch.setattr(service, '_enqueue_archive_configuration', apply)
    monkeypatch.setattr(service, '_enqueue_storage_candidate_verification', verify)

    values = MultiDict(
        {
            'csrf_token': 'synthetic',
            'revision': '',
            'endpoint_url': 'https://storage.example.invalid',
            'bucket': 'archives',
            'region': 'us-east-1',
            'prefix': 'archive',
            'force_path_style': 'true',
            'access_key_id': 'synthetic-access',
            'secret_access_key': 'synthetic-secret',
            'trust_mode': 'custom',
            'configure_and_verify': 'true',
        }
    )

    if activate:
        values['activate_storage'] = 'true'
        values['epoch'] = '19'

    def execute():
        result = service.save_archive_storage_configuration(
            actor_id=17,
            session_identifier='17:8',
            fresh=True,
            values=values,
            has_files=True,
            load_uploaded_ca=upload,
        )

        assert result == (
            17,
            8,
            revision,
            True,
            activate,
            19 if activate else None,
        )

        return service.dispatch_archive_candidate_configuration(
            actor_id=result[0],
            generation=result[1],
            revision=result[2],
            activate=result[4],
            epoch=result[5],
        )

    expected = ['actor']

    if activate:
        expected.append('epoch')

    expected.extend(
        [
            'ca',
            'save',
            'flush',
            'target',
            'audit',
            'commit',
            'dispatch',
        ]
    )

    if failure == 'none':
        assert execute() == (job, True)
        assert events == expected
        store.rollback.assert_not_called()
    else:
        with pytest.raises(service.ArchiveStorageSubmissionError) as exc:
            execute()

        assert exc.value.error is error

        stages = {
            'actor': 'authorization',
            'target': 'candidate_target',
            'audit': 'audit',
            'commit': 'audit',
            'dispatch': 'dispatch',
        }

        assert exc.value.stage == stages[failure]
        assert events == expected[: expected.index(failure) + 1] + ['rollback']
        store.rollback.assert_called_once_with()

    if 'target' in events:
        target.assert_called_once_with(
            'archive',
            revision,
            trust_mode='custom',
            uploaded_ca=b'synthetic-public-ca',
            require_custom_ca_file=True,
        )

    if 'dispatch' in events:
        store.commit.assert_called_once_with()

        if activate:
            apply.assert_called_once_with(
                actor_id=17,
                auth_generation=8,
                epoch=19,
                backend='s3',
                revision=revision,
            )
            verify.assert_not_called()
        else:
            verify.assert_called_once_with(revision, 17)
            apply.assert_not_called()
    else:
        apply.assert_not_called()
        verify.assert_not_called()


@pytest.mark.parametrize(
    'condition,accepted',
    [
        ('qualified', True),
        ('missing_id', False),
        ('missing_job', False),
        ('foreign_actor', False),
        ('foreign_job_type', False),
        ('foreign_operation', False),
        ('foreign_scope', False),
        ('historical_reconnect', False),
    ],
)
def test_report_configuration_job_scope(monkeypatch, condition, accepted):
    from app.reports.storage import verification

    job = SimpleNamespace(
        id=42,
        requested_by_user_id=17,
        job_type='report_storage',
        operation='recover_same_target',
        scope_key='s3-recovery',
        payload_json={'backend': 's3'},
    )

    job_id = 42

    if condition == 'missing_id':
        job_id = None
    elif condition == 'missing_job':
        job = None
    elif condition == 'foreign_actor':
        job.requested_by_user_id = 18
    elif condition == 'foreign_job_type':
        job.job_type = 'data_lifecycle'
    elif condition == 'foreign_operation':
        job.operation = 'verify'
    elif condition == 'foreign_scope':
        job.scope_key = 'another-scope'
    elif condition == 'historical_reconnect':
        job.payload_json['reconnect_report_id'] = 99

    store = Mock()
    store.get.return_value = job

    monkeypatch.setattr(verification, 'db', SimpleNamespace(session=store))

    result = verification.get_report_configuration_job(
        job_id,
        actor_id=17,
    )

    if accepted:
        assert result is job
    else:
        assert result is None

    if job_id is None:
        store.get.assert_not_called()
    else:
        store.get.assert_called_once_with(verification.JobExecution, job_id)

    store.commit.assert_not_called()


def _report_service_function(name: str) -> str:
    path = ROOT / 'app/reports/storage/configuration_service.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    return ast.unparse(next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name))


def _report_route_function(name: str) -> str:
    path = ROOT / 'app/reports/storage/routes.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    return ast.unparse(next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name))


@pytest.mark.parametrize(
    'failure',
    ('none', 'actor', 'ca', 'selection', 'save', 'flush', 'target', 'audit', 'commit', 'dispatch'),
)
def test_report_application_commit_and_dispatch_boundary(monkeypatch, failure):
    from werkzeug.datastructures import MultiDict

    from app.reports.storage import configuration_service as service

    events = []
    error = RuntimeError('Synthetic transaction failure')
    actor = SimpleNamespace(id=17, auth_session_version=8)
    job = SimpleNamespace(id=25)
    revision = 'a' * 32

    def step(name, result=None):
        def execute(*args, **kwargs):
            events.append(name)
            if name == failure:
                raise error
            return result

        return Mock(side_effect=execute)

    store = Mock()
    store.flush = step('flush')
    store.commit = step('commit')
    store.rollback = step('rollback')

    actor_gate = step('actor', actor)
    upload = step('ca', b'synthetic-public-ca')
    selection = step('selection', SimpleNamespace(source='committed', epoch=19))
    save = step('save', revision)
    target = step('target', True)
    audit = step('audit')
    dispatch = step('dispatch', SimpleNamespace(job=job))

    monkeypatch.setattr(service, 'db', SimpleNamespace(session=store))
    monkeypatch.setattr(service, '_candidate_actor', actor_gate)
    monkeypatch.setattr(service, 'runtime_status_selection', selection)
    monkeypatch.setattr(service, 'save_candidate', save)
    monkeypatch.setattr(service, 'stage_candidate_target', target)
    monkeypatch.setattr(service, 'stage_operational_activity', audit)
    monkeypatch.setattr(service, 'enqueue_report_storage_recovery', dispatch)

    values = MultiDict(
        {
            'csrf_token': 'synthetic',
            'configure_and_verify': 'true',
            'revision': '',
            'endpoint_url': 'https://storage.example.invalid',
            'bucket': 'reports',
            'region': 'us-east-1',
            'prefix': 'reports',
            'force_path_style': 'true',
            'access_key_id': 'synthetic-access',
            'secret_access_key': 'synthetic-secret',
            'trust_mode': 'custom',
            'epoch': '19',
        }
    )

    def execute():
        return service.submit_report_s3_configuration(
            actor_id=17,
            session_identifier='17:8',
            fresh=True,
            values=values,
            load_uploaded_ca=upload,
        )

    expected = [
        'actor',
        'ca',
        'selection',
        'save',
        'flush',
        'target',
        'audit',
        'commit',
        'dispatch',
    ]

    if failure == 'none':
        assert execute() == (17, 25)
        assert events == expected
        store.rollback.assert_not_called()
    else:
        with pytest.raises(service.ReportStorageSubmissionError) as exc:
            execute()

        stages = {
            'actor': 'authorization',
            'ca': 'candidate_target',
            'selection': 'selection',
            'save': 'candidate_save',
            'flush': 'candidate_save',
            'target': 'candidate_target',
            'audit': 'audit',
            'commit': 'audit',
            'dispatch': 'dispatch',
        }

        assert exc.value.error is error
        assert exc.value.stage == stages[failure]
        assert events == expected[: expected.index(failure) + 1] + ['rollback']
        store.rollback.assert_called_once_with()

    if 'target' in events:
        target.assert_called_once_with(
            'report',
            revision,
            trust_mode='custom',
            uploaded_ca=b'synthetic-public-ca',
            require_custom_ca_file=True,
        )

    if 'dispatch' in events:
        store.commit.assert_called_once_with()

        dispatch.assert_called_once_with(
            revision=revision,
            epoch=19,
            backend='s3',
            requested_by_user_id=17,
            auth_generation=8,
            options=service.ReportStorageRecoveryOptions(verify_candidate=True, configuration_only=True),
        )
    else:
        dispatch.assert_not_called()
