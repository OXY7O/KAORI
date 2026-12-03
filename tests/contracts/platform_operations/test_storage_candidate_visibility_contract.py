"""Storage configuration visibility and fail-closed rendering (#5762)."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from jinja2 import DictLoader, Environment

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
    candidate = Mock(side_effect=RuntimeError('unavailable')) if unavailable else Mock(return_value={'revision': ''})
    rollback = Mock()
    render = Mock(side_effect=lambda template, **kwargs: (template, kwargs))
    context = {'active_tab': 'storage'}
    namespace = {
        '_context': lambda: context,
        'request': SimpleNamespace(headers={'HX-Request': 'true', 'HX-Target': target} if target else {}),
        'current_user': SimpleNamespace(has_permission=lambda _: allowed, is_external=False),
        'candidate_presentation': candidate,
        'db': SimpleNamespace(session=SimpleNamespace(rollback=rollback)),
        'current_app': SimpleNamespace(logger=Mock()),
        'login_fresh': lambda: True,
        'storage_configuration_available': lambda: False,
        'render_template': render,
        'make_response': lambda *args: args,
    }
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
    return Environment(loader=DictLoader({
        'form': SHARED.read_text(),
        'components/storage_tls_trust.html': (ROOT / 'app/templates/components/storage_tls_trust.html').read_text(),
        'components/storage_s3_destination.html': (ROOT / 'app/templates/components/storage_s3_destination.html').read_text(),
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
    }), autoescape=True)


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
def test_shared_form_distinguishes_configuration_choice_and_active_backend(candidate, editable, active, selected, has_form):
    env = _storage_form_environment()
    html = env.get_template('form').render(
        database_candidate=candidate, candidate_editable=editable,
        candidate_title='S3 Configuration Candidate', candidate_title_id='candidate',
        candidate_description='Inactive candidate', candidate_save_url='/save',
        candidate_active_backend=active, candidate_selected_backend=selected,
        candidate_local_url='/storage?configure_backend=local', candidate_s3_url='/storage?configure_backend=s3',
        csrf_token=lambda: 'synthetic-csrf',
    )
    assert ('name="access_key_id"' in html) is has_form
    assert ('name="secret_access_key"' in html) is has_form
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
    assert ('Local Transition Required' in html) is ((selected if selected in ('local', 's3') else active) == 'local' and active != 'local')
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
    assert "{% if database_candidate is defined %}" in report
    assert "{% include 'reports/storage/_database_candidate.html' %}" in report
    assert '{% if lifecycle.database_candidate is defined %}' in archive


def test_configuration_choice_preserves_domain_routes_and_post_redirects():
    report = (ROOT / 'app/templates/reports/storage/_database_candidate.html').read_text()
    archive = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_candidate.html').read_text()
    for template in (report, archive):
        assert "request.args.get('configure_backend', candidate_active_backend)" in template
        assert "configure_backend='local'" in template
        assert "configure_backend='s3'" in template
    assert "payload.active_backend" in report
    assert 'lifecycle.storage.backend' in archive
    assert "config.get('ARCHIVE_STORAGE_BACKEND'" not in archive
    report_routes = (ROOT / 'app/reports/storage/routes.py').read_text()
    archive_routes = ROUTE.read_text()
    assert report_routes.count("workspace='overview', configure_backend='s3'") == 2
    assert archive_routes.count("tab='storage', configure_backend='s3'") >= 2
    assert 'not login_fresh()' in report_routes and 'not login_fresh()' in archive_routes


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
    html = _storage_form_environment().get_template('form').render(
        database_candidate={
            'revision': 'a' * 32, 'selected_revision': 'b' * 32,
            'status': status, 'target_approved': approved,
            'endpoint_url': 'https://storage.example.test',
            'bucket': 'candidate-bucket', 'region': 'us-east-1',
        },
        candidate_editable=editable,
        candidate_title_id='candidate',
        candidate_description='Inactive configuration',
        candidate_save_url='/save', candidate_verify_url='/verify',
        candidate_active_backend='local', candidate_selected_backend='s3',
        candidate_local_url='/local', candidate_s3_url='/s3',
        candidate_approval_message='Approval required.',
        csrf_token=lambda: 'synthetic-csrf',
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
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True, candidate_title_id='candidate',
        candidate_active_backend=active, candidate_selected_backend='local',
        candidate_local_url='/local', candidate_s3_url='/s3',
        candidate_local_location='/managed/storage' if active == 'local' else None,
        candidate_local_verify_href='/evidence', candidate_local_verify_label='View Evidence',
    )
    assert 'Local Storage Configuration' in html
    assert ('href="/evidence"' in html) is (active == 'local')
    assert ('/managed/storage' in html) is (active == 'local')
    assert 'name="access_key_id"' not in html
    assert 'Apply Backend' not in html


def test_modal_feedback_preserves_atomic_save_and_sanitized_rejection():
    report = (ROOT / 'app/reports/storage/routes.py').read_text()
    archive = ROUTE.read_text()
    assert 'feedback = stage_operational_activity(' in report
    assert 'queue_operational_feedback(feedback)' in report
    assert report.index('db.session.commit()', report.index('feedback = stage_operational_activity(')) < report.index('queue_operational_feedback(feedback)')
    for source in (report, archive):
        assert "'outcome': 'save_rejected'" in source
        assert "'outcome': 'verification_rejected'" in source
        assert "'feedback_delivery': 'activity_center'" in source
        assert 'code=303' in source
    assert "'feedback_delivery': 'toast'" not in archive
    assert 'queue_feedback=True' not in archive
    assert "with_for_update={'of': User}" in archive


def test_archive_storage_dispatch_rejection_is_actionable_and_redacted():
    source = ast.parse(ROUTE.read_text())
    helper = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                  and node.name == '_archive_submit_failure')
    classes = {name: type(name, (RuntimeError,), {}) for name in (
        'JobWorkerUnavailable', 'JobQuotaExceeded', 'StorageJobDispatchDeferred',
    )}
    namespace = {'current_app': SimpleNamespace(logger=Mock()), **classes}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    message = namespace['_archive_submit_failure']('dispatch', classes['JobWorkerUnavailable']('private-value'))
    assert 'maintenance worker' in message
    assert 'private-value' not in message
    assert 'writable Archive folder' not in message


def test_legacy_adoption_is_explicit_and_uses_existing_atomic_save():
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured', 'legacy_adoption_available': True},
        candidate_editable=True, candidate_title_id='candidate',
        candidate_active_backend='s3', candidate_selected_backend='s3',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        csrf_token=lambda: 'synthetic-csrf',
    )
    assert 'Adopt Existing Configuration' in html
    assert 'name="adopt_existing" value="true"' in html
    for route in ('app/reports/storage/routes.py', 'app/platform_operations/data_lifecycle/routes.py'):
        source = (ROOT / route).read_text()
        assert "revision = save_candidate(legacy_adoption_values(" in source
        assert "'legacy_adopted' if adopting else 'saved'" in source


@pytest.mark.parametrize('active', ['local', 's3'])
def test_report_managed_destination_is_visible_without_claiming_activation(active):
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True, candidate_title_id='candidate',
        candidate_active_backend=active, candidate_selected_backend='local',
        candidate_local_url='/local', candidate_s3_url='/s3',
        candidate_local_location='/instance/artifact-storage/report',
        candidate_local_location_label='Managed Destination (Planned)',
        candidate_local_active_location='/legacy' if active == 'local' else None,
    )
    assert '/instance/artifact-storage/report' in html
    assert 'Managed Destination (Planned)' in html
    assert ('Current Active Local Location' in html) is (active == 'local')
    assert ('/legacy' in html) is (active == 'local')
    assert 'Apply Backend' not in html
    assert 'name="access_key_id"' not in html

@pytest.mark.parametrize('editable,active_job,committed', [(True, False, False), (False, False, False),
                                                        (True, True, False), (True, False, True)])
def test_report_recovery_form_respects_verified_authority(editable, active_job, committed):
    candidate = {'revision': 'a' * 32, 'status': 'Verified candidate', 'target_approved': True}
    if not committed:
        candidate['same_target_recovery'] = {
            'epoch': 0, 'references': [{'id': 3, 'key': 'reports/old.pdf', 'size': 10}],
            'job_active': active_job, 'job_status': 'Running' if active_job else '',
        }
    html = _storage_form_environment().get_template('form').render(
        database_candidate=candidate, candidate_editable=editable, candidate_title_id='candidate',
        candidate_active_backend='s3', candidate_selected_backend='s3',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_verify_url='/verify', candidate_recovery_url='/recover',
        candidate_configuration_committed=committed, csrf_token=lambda: 'synthetic-csrf',
    )
    assert ('action="/recover"' in html) is (editable and not active_job and not committed)
    assert 'name="sha256_3"' not in html
    assert ('Refresh Apply' in html) is active_job
    assert ('Committed Storage' in html) is committed

@pytest.mark.parametrize('editable', [True, False])
def test_local_operator_apply_control(editable):
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=editable, candidate_title_id='candidate',
        candidate_active_backend='s3', candidate_selected_backend='local',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_recovery_url='/apply',
        candidate_local_apply={'epoch': 2}, csrf_token=lambda: 'synthetic-csrf',
    )
    assert ('action="/apply"' in html) is editable
    assert ('name="backend" value="local"' in html) is editable
    assert 'Local Transition Required' not in html
    assert 'name="access_key_id"' not in html

@pytest.mark.parametrize('editable', [True, False])
@pytest.mark.parametrize('posture', [{'epoch': 0}, {}])
def test_report_local_controls_remain_visible_for_nonfresh_session(editable, posture):
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=editable, candidate_title_id='candidate',
        candidate_active_backend='local', candidate_selected_backend='local',
        candidate_local_url='/local', candidate_s3_url='/s3',
        candidate_local_verify_url='/verify', candidate_recovery_url='/apply',
        candidate_local_controls=True, candidate_local_apply=posture,
        csrf_token=lambda: 'synthetic-csrf',
    )
    assert 'action="/verify"' in html
    assert 'Apply Configuration' in html
    assert ('action="/apply"' in html) is (editable and bool(posture))
    assert ('Authentication Required' in html) is (not editable and bool(posture))
    assert ('Local Apply information could not be loaded' in html) is (not posture)

@pytest.mark.parametrize('development,fresh,allowed,external,valid_password,accepted', [
    (True, False, True, False, True, True),
    (True, False, True, False, False, False),
    (True, False, False, False, True, False),
    (True, False, True, True, True, False),
    (False, False, True, False, True, False),
    (False, True, True, False, True, True),
])
def test_report_storage_dev_current_password_is_request_scoped(
    development, fresh, allowed, external, valid_password, accepted,
):
    from datetime import UTC, datetime

    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    actor_function = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                          and node.name == '_candidate_actor')
    actor_function.returns = None
    actor = SimpleNamespace(id=1, is_active=True, is_external=external, auth_session_version=2,
                            has_permission=lambda _: allowed)
    assure = Mock(side_effect=None if valid_password else ValueError('Wrong password'))
    namespace = {
        'validate_csrf': Mock(),
        'request': SimpleNamespace(form={'csrf_token': 'synthetic', 'current_password': 'test'}),
        'current_user': actor,
        'session': {'_user_id': '1:2'},
        'parse_authenticated_user_identifier': lambda _: (1, 2),
        'db': SimpleNamespace(session=SimpleNamespace(get=lambda *_a, **_kw: actor)),
        'User': object,
        'login_fresh': lambda: fresh,
        'development_report_storage': lambda: development,
        'require_personal_factor_assurance': assure,
        'datetime': datetime, 'UTC': UTC,
    }
    exec(compile(ast.Module(body=[actor_function], type_ignores=[]), 'routes.py', 'exec'), namespace)
    invoke = namespace['_candidate_actor']
    if accepted:
        assert invoke(allow_development_reauthentication=True) is actor
        assert assure.call_args.kwargs['strict_primary'] is True
    else:
        with pytest.raises(ValueError):
            invoke(allow_development_reauthentication=True)
    if not fresh:
        with pytest.raises(ValueError):
            invoke()
    assert namespace['session'] == {'_user_id': '1:2'}

@pytest.mark.parametrize('backend', ['local', 's3'])
def test_development_report_storage_single_action(backend):
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True, candidate_title_id='candidate', candidate_simple_flow=True,
        candidate_active_backend='local', candidate_selected_backend=backend,
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_recovery_url='/apply', candidate_local_apply={'epoch': 0},
        candidate_local_location='/instance/artifact-storage/report', csrf_token=lambda: 'synthetic',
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
    assert "['open_configuration', 'configure_backend', 'configuration_job', 'configuration_failed']" in source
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
        candidate_editable=True, candidate_title_id='candidate', candidate_simple_flow=True,
        candidate_active_backend='local', candidate_selected_backend='local',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_local_apply={'epoch': 0},
        configuration_job=SimpleNamespace(id=12, status='running'),
        url_for=lambda *_a, **_kw: '/status?job_id=12',
    )
    assert 'data-report-storage-configuration-poll' in html
    assert 'hx-get="/status?job_id=12"' in html
    assert 'Verifying Storage' in html
    assert 'Verify &amp; Save' not in html
    assert 'name="local_path"' not in html

@pytest.mark.parametrize(('stage', 'exception', 'expected'), [
    ('authorization', ValueError, 'session'),
    ('input', ValueError, 'settings'),
    ('selection', ValueError, 'Refresh'),
    ('audit', RuntimeError, 'PostgreSQL'),
    ('dispatch', RuntimeError, 'dispatcher'),
    ('dispatch', type('JobWorkerUnavailable', (RuntimeError,), {}), 'maintenance worker'),
    ('dispatch', type('JobQuotaExceeded', (RuntimeError,), {}), 'active job limit'),
    ('dispatch', type('StorageJobDispatchDeferred', (RuntimeError,), {}), 'Storage is busy'),
])
def test_report_configuration_submission_failure_is_actionable_and_redacted(stage, exception, expected):
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                  and node.name == '_configuration_submit_failure')
    logger = Mock()
    classes = {name: type(name, (RuntimeError,), {}) for name in (
        'JobWorkerUnavailable', 'JobQuotaExceeded', 'StorageJobDispatchDeferred',
    )}
    if exception.__name__ in classes:
        classes[exception.__name__] = exception
    namespace = {'logger': logger, **classes}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    result = namespace['_configuration_submit_failure'](stage, exception('synthetic-private-value'))
    assert expected in result
    assert 'synthetic-private-value' not in result
    assert 'synthetic-private-value' not in repr(logger.warning.call_args)


@pytest.mark.parametrize('relative_path', [
    'app/reports/storage/routes.py',
    'app/reports/storage/recovery.py',
])
def test_report_storage_actor_lock_targets_only_users(relative_path):
    """PostgreSQL must not lock the nullable eager-loaded role join."""
    from sqlalchemy import event
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import Session

    from app.models.user import User

    tree = ast.parse((ROOT / relative_path).read_text())
    scope = tree
    if relative_path.endswith('/routes.py'):
        scope = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name == '_candidate_actor')
    actor_get = next(
        node for node in ast.walk(scope)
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


@pytest.mark.parametrize(('state', 'title'), [
    ('success', 'Report Storage Saved'),
    ('warning', 'Report Storage Verification Incomplete'),
    ('failed', 'Report Storage Configuration Failed'),
])
def test_report_storage_terminal_modal_stops_polling(state, title):
    env = _storage_form_environment()
    html = env.get_template('form').render(
        candidate_title_id='candidate', candidate_simple_flow=True,
        candidate_active_backend='local', candidate_selected_backend='local',
        candidate_local_url='/local', candidate_s3_url='/s3',
        candidate_local_apply={'epoch': 0}, candidate_editable=True,
        configuration_result={'state': state, 'title': title, 'message': 'Persisted result',
                              'icon': 'info', 'tone': 'info'},
    )
    assert title in html
    assert 'data-report-storage-configuration-terminal' in html
    assert 'data-report-storage-configuration-poll' not in html
    assert 'Verify &amp; Save' not in html
    assert '>Done</button>' in html
    assert ('Edit Settings' in html) is (state != 'success')


@pytest.mark.parametrize(('status', 'summary', 'expected'), [
    ('succeeded', {'outcome': 'committed', 'active_verification_required': False}, 'success'),
    ('succeeded', {'outcome': 'committed', 'active_verification_required': True}, 'warning'),
    ('succeeded', {'active_verification_required': False}, 'failed'),
    ('failed', {}, 'failed'),
])
def test_report_storage_terminal_result_requires_committed_evidence(status, summary, expected):
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                  and node.name == '_configuration_result')
    namespace = {'JobExecution': object}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    result = namespace['_configuration_result'](SimpleNamespace(status=status, result_summary_json=summary, error_code=None))
    assert result['state'] == expected


def test_report_storage_capacity_feedback_uses_bounded_job_code():
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                  and node.name == '_configuration_result')
    namespace = {'JobExecution': object}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    result = namespace['_configuration_result'](SimpleNamespace(
        status='failed', result_summary_json={}, error_code='report_local_relocation_capacity',
        error_message='synthetic-private-value',
    ))
    assert 'insufficient free space' in result['message']
    assert 'synthetic-private-value' not in repr(result)


@pytest.mark.parametrize('epoch, revision, accepted', [
    (3, 'new', True),
    (4, 'new', False),
    (3, 'old', False),
])
def test_report_configuration_post_commit_proof_matches_exact_local_identity(monkeypatch, epoch, revision, accepted):
    from app.artifact_storage import local_profile, runtime_lock
    from app.reports.storage import tasks

    monkeypatch.setattr(runtime_lock, 'runtime_selection', lambda _: SimpleNamespace(
        epoch=epoch, source='committed', revision=None,
    ))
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
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    handler = source.split('def apply_database_storage_recovery()', 1)[1]
    assert handler.index('validate_local_directory_boundary(local_path') < handler.index('enqueue_report_storage_recovery(')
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
        candidate_editable=True, candidate_title_id='recovery', candidate_simple_flow=True,
        candidate_active_backend=active, candidate_selected_backend=selected,
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_recovery_url='/apply', candidate_local_apply={'epoch': 0},
        candidate_local_location='/instance/artifact-storage/report', csrf_token=lambda: 'synthetic',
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
    assert 'candidate_presentation()' in helper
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
        candidate_editable=True, candidate_title_id='recovery', candidate_simple_flow=True,
        candidate_active_backend='local', candidate_selected_backend=backend,
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_recovery_url='/apply', candidate_local_apply={'epoch': 0},
        candidate_local_location='/instance/artifact-storage/report', csrf_token=lambda: 'synthetic',
        configuration_failed=True, configuration_failure_message='Review the destination.',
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
        candidate_editable=True, candidate_title_id='candidate', candidate_simple_flow=simple,
        candidate_active_backend='local', candidate_selected_backend=backend,
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_recovery_url='/apply', candidate_local_apply={'epoch': 0} if simple else {},
        candidate_local_location='/instance/artifact-storage/report', csrf_token=lambda: 'synthetic',
    )
    assert html.count('id="candidate-content"') == 1
    assert 'data-storage-configuration-content' in html
    assert 'hx-get="/local"' in html and 'hx-get="/s3"' in html
    assert html.count('hx-target="#candidate-content"') == 2
    assert html.count('hx-select="#candidate-content"') == 2
    assert html.count('hx-swap="outerHTML show:none"') == 2
    assert html.count('hx-push-url="false"') == 2
    assert html.count('hx-sync="closest dialog:replace"') == 2
    assert html.index('id="candidate-content"') < html.index('<footer') < html.index('</dialog>')
    assert ('name="secret_access_key"' in html) is (backend == 's3')


def test_degraded_storage_htmx_selection_preserves_fragment_identity():
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    assert "request.headers.get('HX-Target') == 'report-database-candidate-title-content'" in source
    assert "render_template('components/storage_candidate_form.html', **recovery_context)" in source
    assert "'candidate_title_id': 'report-database-candidate-title'" in source
    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert "[data-storage-configuration-choice][hx-get]" in script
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
        database_candidate=candidate, candidate_editable=True, candidate_title_id='candidate',
        candidate_simple_flow=True, candidate_active_backend='local', candidate_selected_backend='s3',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_local_apply={'epoch': 0}, csrf_token=lambda: 'synthetic',
    )
    assert f'<option value="{expected}" selected>' in html
    assert 'hx-post="/save"' in html
    assert 'hx-target="#candidate-feedback"' in html
    assert 'id="candidate-feedback"' in html
    assert 'data-report-s3-configuration-submit' in html


@pytest.mark.parametrize('reason, expected', [
    ('Storage addressing style differs from the deployment target.', 'Addressing Style differs'),
    ('Storage bucket differs from the deployment target.', 'Bucket differs'),
    ('Storage endpoint is outside approved outbound origins.', 'approved outbound origin'),
    ('Archive and Report targets must be independent.', 'separate buckets'),
    ('synthetic-private-value', 'could not be qualified'),
])
def test_s3_target_rejection_uses_allowlisted_public_reason(reason, expected):
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    helper = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                  and node.name == '_configuration_submit_failure')
    logger = Mock()
    namespace = {'logger': logger, **{name: type(name, (RuntimeError,), {}) for name in (
        'JobWorkerUnavailable', 'JobQuotaExceeded', 'StorageJobDispatchDeferred',
    )}}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'routes.py', 'exec'), namespace)
    message = namespace['_configuration_submit_failure']('candidate_target', ValueError(reason))
    assert expected in message
    assert 'synthetic-private-value' not in message
    assert reason not in repr(logger.warning.call_args)


def test_s3_precommit_rejection_swaps_feedback_without_echoing_form():
    source = (ROOT / 'app/reports/storage/routes.py').read_text()
    helper = source.split('def _configure_development_s3()', 1)[1].split('def _candidate_actor', 1)[0]
    assert "stage = 'candidate_save'" in helper
    assert "stage = 'candidate_target'" in helper
    assert "if partial_feedback and stage not in {'audit', 'dispatch'}:" in helper
    assert "'reports/storage/_configuration_rejection.html', configuration_failure_message=message" in helper
    assert "'HX-Redirect': destination" in helper
    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert "[data-report-s3-configuration-submit].htmx-request" in script
    assert "form.querySelectorAll('input[type=\"password\"]')" in script


def test_simple_s3_form_does_not_require_original_reader():
    env = _storage_form_environment()
    env.loader.mapping['reports/storage/_simple_configuration.html'] = (
        ROOT / 'app/templates/reports/storage/_simple_configuration.html'
    ).read_text()
    candidate = {'revision': '', 'status': 'Not configured', 'historical_reader': {
        'required': True, 'endpoint_url': 'https://storage.example.invalid',
        'bucket': 'old-bucket', 'prefix': 'reports',
    }}
    html = env.get_template('form').render(
        database_candidate=candidate, candidate_editable=True, candidate_title_id='candidate',
        candidate_simple_flow=True, candidate_active_backend='local', candidate_selected_backend='s3',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_local_apply={'epoch': 0}, csrf_token=lambda: 'synthetic',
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
    historical = {'count': 2, 'scope': 'a' * 64, 'endpoint_url': 'https://storage.example.invalid',
                  'bucket': 'previous-bucket', 'prefix': 'reports'}
    html = env.get_template('form').render(
        database_candidate={'revision': '', 'historical_handling': historical},
        candidate_editable=True, candidate_title_id='candidate', candidate_simple_flow=True,
        candidate_active_backend='s3', candidate_selected_backend=backend,
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_recovery_url='/apply', candidate_local_apply={'epoch': 1, 'historical_handling': historical},
        candidate_local_location='/instance/artifact-storage/report', csrf_token=lambda: 'synthetic',
    )
    assert 'Historical Artifact Handling' not in html
    assert 'name="historical_ack"' not in html
    assert 'previous-bucket' not in html
    assert 'Verify &amp; Save' in html


def test_s3_configuration_verifies_target_without_historical_acknowledgement():
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    configure = next(
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == '_configure_development_s3'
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
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    configure = next(
        node for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == 'apply_database_storage_recovery'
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
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == '_configuration_submit_failure'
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
    assert 'synthetic-private-value' not in feedback('historical_acknowledgement', ValueError('synthetic-private-value'))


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
        candidate_editable=True, candidate_title_id='candidate', candidate_simple_flow=True,
        candidate_active_backend='local', candidate_selected_backend='s3',
        candidate_local_url='/local', candidate_s3_url='/s3', candidate_save_url='/save',
        candidate_local_apply={'epoch': 0}, csrf_token=lambda: 'synthetic',
    )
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
    helper = source.split('def _configure_development_s3()', 1)[1].split('def _candidate_actor', 1)[0]
    assert "trust_mode=request.form['trust_mode']" in helper
    assert 'uploaded_ca=uploaded_ca, require_custom_ca_file=True' in helper
    assert helper.index('_submitted_storage_ca()') < helper.index('save_candidate(request.form)')
    assert helper.index('stage_candidate_target(') < helper.index('enqueue_report_storage_recovery(')
    assert "Storage TLS trust mode differs from approved endpoint trust." in source


def test_storage_file_control_is_reset_when_system_trust_selected():
    source = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert 'panel.hidden = !custom' in source
    assert 'file.disabled = !custom' in source
    assert "if (!custom) file.value = ''" in source
    assert 'form.reset()\n            syncStorageTrust(form)' in source


def test_report_domain_policy_uses_password_proven_dev_reauthentication():
    source = ast.parse((ROOT / 'app/reports/storage/routes.py').read_text())
    route = next(
        node for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == 'save_report_domain_policy'
    )
    calls = [node for node in ast.walk(route) if isinstance(node, ast.Call)]
    actor = next(node for node in calls if ast.unparse(node.func) == '_candidate_actor')
    assert len(actor.keywords) == 1
    assert actor.keywords[0].arg == 'allow_development_reauthentication'
    assert isinstance(actor.keywords[0].value, ast.Constant) and actor.keywords[0].value.value is True
    code = ast.unparse(route)
    assert "actor.has_permission('reports.manage_schedules')" in code
    assert "expected_revision=int(request.form['revision'])" in code
    assert 'REPORT_DOMAIN_POLICY_SAVE=FAIL stage=%s error=%s' in code
    assert 'db.session.rollback()' in code and 'db.session.commit()' in code


@pytest.mark.parametrize('mode', ['system', 'custom'])
def test_archive_explicit_tls_reuses_shared_public_ca_controls(mode):
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured', 'trust_mode': mode},
        candidate_editable=True, candidate_explicit_tls=True, candidate_archive_flow=True,
        archive_apply_epoch=19, candidate_title_id='archive', candidate_domain_label='Archive Storage',
        candidate_active_backend='s3', candidate_selected_backend='s3',
        candidate_save_url='/save', candidate_verify_url='/verify',
        candidate_local_url='/local', candidate_s3_url='/s3',
        csrf_token=lambda: 'synthetic',
    )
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
    source = (ROOT / 'app/platform_operations/data_lifecycle/routes.py').read_text()
    handler = source.split('def save_storage_candidate()', 1)[1].split('def verify_storage_candidate()', 1)[0]
    assert 'uploaded_ca = submitted_storage_ca() if explicit_tls else None' in handler
    assert handler.index('stage_candidate_target(') < handler.index('db.session.commit()')
    assert 'uploaded_ca=uploaded_ca, require_custom_ca_file=True' in handler
    template = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_candidate.html').read_text()
    assert 'lifecycle.storage.backend' in template
    assert "config.get('ARCHIVE_STORAGE_BACKEND'" not in template


def test_archive_local_configuration_is_read_only_without_transition_authority():
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True, candidate_archive_flow=True,
        candidate_title_id='archive', candidate_domain_label='Archive Storage',
        candidate_active_backend='s3', candidate_selected_backend='local',
        candidate_local_location='/managed/archive', candidate_local_url='/local',
        candidate_s3_url='/s3', csrf_token=lambda: 'synthetic',
    )
    assert 'Storage Location' in html and '/managed/archive' in html
    assert 'Storage Configuration Unavailable' in html
    assert 'name="local_path"' not in html
    assert 'Verify &amp; Save' not in html


def test_archive_combined_candidate_dispatch_follows_save_commit():
    source = ROUTE.read_text()
    handler = source.split('def save_storage_candidate()', 1)[1].split('def verify_storage_candidate()', 1)[0]
    assert 'actor = _storage_candidate_actor(simple_storage_configuration=combined)' in handler
    assert "combined = explicit_tls and request.form.get('configure_and_verify') == 'true'" in handler
    assert handler.index('db.session.commit()') < handler.index('_enqueue_storage_candidate_verification(revision, actor_id)')
    assert 'Archive Candidate Saved; Verification Not Queued' in handler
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
    development, simple, fresh, active, external, generation, allowed, accepted, proof,
):
    from datetime import UTC, datetime

    source = ast.parse(ROUTE.read_text())
    actor_function = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                          and node.name == '_storage_candidate_actor')
    actor_function.returns = None
    actor = SimpleNamespace(id=1, is_active=active, is_external=external, auth_session_version=2,
                            has_permission=lambda permission: allowed and permission == 'platform_operations.manage_data_lifecycle')
    assure = Mock()
    csrf = Mock()
    namespace = {
        'validate_csrf': csrf,
        'request': SimpleNamespace(form={'csrf_token': 'synthetic', 'current_password': 'test'}),
        'current_user': actor,
        'session': {'_user_id': '1:2'},
        'parse_authenticated_user_identifier': lambda _: (1, generation),
        'db': SimpleNamespace(session=SimpleNamespace(get=lambda *_a, **_kw: actor)),
        'User': object,
        'login_fresh': lambda: fresh,
        'storage_configuration_available': lambda: development,
        'require_personal_factor_assurance': assure,
        'datetime': datetime, 'UTC': UTC,
    }
    exec(compile(ast.Module(body=[actor_function], type_ignores=[]), str(ROUTE), 'exec'), namespace)
    invoke = namespace['_storage_candidate_actor']
    if accepted:
        assert invoke(simple_storage_configuration=simple) is actor
    else:
        with pytest.raises(ValueError):
            invoke(simple_storage_configuration=simple)
    csrf.assert_called_once_with('synthetic')
    assert assure.call_count == int(proof)
    if proof:
        assert assure.call_args.kwargs['strict_primary'] is True
    assert namespace['session'] == {'_user_id': '1:2'}


def test_archive_password_exception_is_explicit_and_capability_scoped():
    source = ROUTE.read_text()
    save = source.split('def save_storage_candidate()', 1)[1].split('def verify_storage_candidate()', 1)[0]
    verify = source.split('def verify_storage_candidate()', 1)[1]
    assert "combined = explicit_tls and request.form.get('configure_and_verify') == 'true'" in save
    assert "explicit_tls = storage_configuration_available()" in save
    assert "fields.add('current_password')" in save
    assert 'if storage_configuration_available() and adopting:' in save
    assert "simple_retry = storage_configuration_available() and request.form.get('simple_configuration') == 'true'" in verify
    assert "fields.add('simple_configuration' if simple_retry else 'current_password')" in verify


def test_archive_local_configuration_has_real_form_and_footer_action():
    html = _storage_form_environment().get_template('form').render(
        database_candidate={'revision': '', 'status': 'Not configured'},
        candidate_editable=True, candidate_archive_flow=True, archive_apply_epoch=0,
        candidate_title_id='archive', candidate_domain_label='Archive Storage',
        candidate_active_backend='s3', candidate_selected_backend='local',
        candidate_local_location='/managed/archive', candidate_local_apply_url='/apply',
        candidate_local_url='/local', candidate_s3_url='/s3', csrf_token=lambda: 'synthetic',
    )
    assert 'action="/apply"' in html
    assert 'type="text" name="local_path" value="/managed/archive" required maxlength="1024"' in html
    assert 'name="historical_ack"' not in html
    assert 'form="archive-configuration-form" disabled' not in html
    assert 'name="epoch" value="0"' in html
    assert 'form="archive-configuration-form"' in html
    assert 'Verify &amp; Save' in html
    assert 'name="current_password"' not in html


def test_archive_apply_uses_global_configuration_capability():
    source = ROUTE.read_text()
    local = source.split('def apply_local_storage()', 1)[1].split('def save_storage_candidate()', 1)[0]
    assert 'if not storage_configuration_available():' in local
    assert "actor = _storage_candidate_actor(simple_storage_configuration=True)" in local
    assert '_archive_configuration_epoch()' in local
    assert '_enqueue_archive_configuration(' in local
    assert "activate = combined and request.form.get('activate_storage') == 'true'" in source


def test_archive_local_path_is_validated_and_carried_to_worker():
    source = ROUTE.read_text()
    local = source.split('def apply_local_storage()', 1)[1].split('def save_storage_candidate()', 1)[0]
    assert "validate_managed_local_directory(request.form['local_path'].strip(), domain='archive')" in local
    assert 'backend=\'local\', revision=None, local_path=local_path' in local
    worker = (ROOT / 'app/platform_operations/data_lifecycle/storage_apply.py').read_text()
    shared = (ROOT / 'app/artifact_storage/configuration.py').read_text()
    assert "local_path = payload['local_path']" in shared
    assert "stage_configured_local_profile(domain, local_path, actor_id=actor.id)" in shared
    assert "stage_storage_configuration('archive', job)" in worker
    assert 'with storage_runtime_pair_lock():' in worker
    script = (ROOT / 'app/static/js/native_dialogs.js').read_text()
    assert 'data-archive-historical-cutoff' not in script


def test_archive_s3_submission_preserves_unsaved_fields_on_precommit_rejection():
    source = ROUTE.read_text()
    handler = source.split('def save_storage_candidate()', 1)[1].split('def verify_storage_candidate()', 1)[0]
    assert "request.headers.get('HX-Target') == 'archive-database-candidate-title-feedback'" in handler
    assert "if partial_feedback and stage != 'audit':" in handler
    assert "'reports/storage/_configuration_rejection.html', configuration_failure_message=message" in handler
    assert "'HX-Redirect': destination" in handler
    assert "queue_feedback=True" not in handler
    template = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage_configuration.html').read_text()
    assert 'data-report-s3-configuration-submit hx-post="{{ candidate_save_url }}"' in template
    assert 'hx-target="#{{ candidate_title_id }}-feedback"' in template
    assert 'hx-encoding="multipart/form-data"' in template
    assert 'hx-sync="closest dialog:drop"' in template
