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


@pytest.mark.parametrize('candidate,editable,has_form', [
    (None, True, False),
    ({'revision': '', 'status': 'Not configured'}, True, True),
    ({'revision': '', 'status': 'Not configured'}, False, False),
])
def test_shared_form_distinguishes_unavailable_empty_and_read_only(candidate, editable, has_form):
    env = Environment(loader=DictLoader({
        'form': SHARED.read_text(),
        'components/form_field.html': '{% macro label_row(label) %}{{ label }}{% endmacro %}{% macro input_classes() %}{% endmacro %}',
        'components/action_button.html': '{% macro classes(kind) %}{% endmacro %}',
        'components/operational_callout.html': '{% macro render(title, description, icon, tone, extra_classes) %}{{ title }} {{ description }}{% endmacro %}',
    }), autoescape=True)
    html = env.get_template('form').render(
        database_candidate=candidate, candidate_editable=editable,
        candidate_title='S3 Configuration Candidate', candidate_title_id='candidate',
        candidate_description='Inactive candidate', candidate_save_url='/save',
        csrf_token=lambda: 'synthetic-csrf',
    )
    assert ('name="access_key_id"' in html) is has_form
    assert ('name="secret_access_key"' in html) is has_form
    assert ('Configuration unavailable' in html) is (candidate is None)
    assert ('Save Candidate' in html) is has_form


def test_both_storage_templates_include_defined_candidate_even_on_metadata_failure():
    report = (ROOT / 'app/templates/reports/storage/index.html').read_text()
    archive = (ROOT / 'app/templates/platform_operations/data_lifecycle/partials/_storage.html').read_text()
    assert '{% if database_candidate is defined %}' in report
    assert '{% if lifecycle.database_candidate is defined %}' in archive
