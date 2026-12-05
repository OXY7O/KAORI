from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text()


def test_access_overview_workspace_posture_matches_kaori_operational_card_grammar() -> None:
    template = read('app/templates/access/overview/index.html')
    assert '{% import "components/table_label.html" as table_label %}' in template
    assert "'Workspace Posture'" in template
    assert 'table_label.status_indicator_label(access_overview.overall_status_label' in template
    assert 'table_label.status_indicator_label(workspace.status_label, workspace.status_tone)' in template
    assert 'Control {{' not in template
    assert 'workspace.metrics' in template
    assert 'workspace.supporting_text' in template
    assert 'workspace.boundary_label' not in template
    assert 'grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3' in template
    assert 'workspace.grid_classes' not in template
    assert 'md:row-span-5 md:grid md:grid-rows-subgrid md:gap-y-0' in template


def test_access_overview_metric_labels_preserve_local_super_admin_semantics() -> None:
    source = read('app/access/overview/presentation.py')
    template = read('app/templates/access/overview/index.html')

    assert "('shield-check', 'Super Admins', users['active_super_admins'], 'Local Super Admins')" in source
    assert "('users-round', 'Active Users', users['active'], 'Active Users')" in source
    assert "('contact-round', 'External Users', users['external'], 'External Users')" in source
    assert 'active Local DB break-glass admin' in source
    assert '{% for icon, label, value, full_label in workspace.metrics %}' in template
    assert 'title="{{ full_label }}"' in template
    assert '<span class="min-w-0 break-words" aria-hidden="true">{{ label }}</span>' in template
    assert '<span class="sr-only">{{ full_label }}</span>' in template
    assert '{{ value }}' in template
    assert 'whitespace-nowrap' not in template

    import ast

    metric_groups = [
        value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values, strict=True)
        if isinstance(key, ast.Constant) and key.value == 'metrics'
    ]
    assert len(metric_groups) == 6
    assert all(isinstance(group, ast.Tuple) and len(group.elts) == 3 for group in metric_groups)
    assert all(
        isinstance(metric, ast.Tuple) and len(metric.elts) == 4 for group in metric_groups for metric in group.elts
    )


def test_access_overview_composes_domain_owned_posture_contracts() -> None:
    presentation = read('app/access/overview/presentation.py')
    for token in (
        'build_user_access_summary',
        'build_identity_provider_summary',
        'build_authentication_security_summary',
        'build_roles_overview_summary',
        'build_permission_registry_summary',
        'get_activity_audit_summary',
    ):
        assert token in presentation
    for forbidden in (
        'User.query',
        'IdentityProvider.query',
        'Role.query',
        'Permission.query',
        'Notification.query',
        'db.session',
    ):
        assert forbidden not in presentation
    assert "permission_summary['drift_count']" in presentation
    assert "users['active_super_admins']" in presentation
    user_summary = read('app/access/users/access_summary.py')
    assert "'unassigned_active_users': unassigned_active_users" in user_summary
    assert "summary['inactive_assigned_users']" in presentation
    assert "activity['attention_24h']" in presentation


def test_access_overview_uses_uniform_geometry_for_any_permission_scope() -> None:
    presentation = read('app/access/overview/presentation.py')
    template = read('app/templates/access/overview/index.html')
    assert '_workspace_grid_classes' not in presentation
    assert 'col-span' not in template.split('Workspace Posture', 1)[1].split('Access Boundaries', 1)[0]
    assert 'grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3' in template


def test_access_overview_explains_permission_scoped_control_boundaries() -> None:
    template = read('app/templates/access/overview/index.html')
    presentation = read('app/access/overview/presentation.py')
    assert "'Access Boundaries'" in template
    assert (
        'Identity, authentication, authorization, and audit remain separate authorities with their own '
        'posture evidence.' in template
    )
    assert 'table_label.status_indicator_label(boundary.status_label, boundary.status_tone)' in template
    for boundary in (
        'Identity Lifecycle',
        'Authentication Sources',
        'Authorization Policy',
        'Audit Evidence',
    ):
        assert boundary in presentation
    assert "'boundaries': boundaries" in presentation


def test_uat_14_inch_access_overview_card_copy_is_concise() -> None:
    source = read('app/access/overview/presentation.py')
    assert "return 'Protected defaults aligned; delegation capped.'" in source
    assert "'Audit actor snapshots; other sources stay gated.'" in source
    assert "summary['baseline_drift_count']" in source
    assert "summary['inactive_assigned_users']" in source
    assert 'get_activity_audit_summary()' in source
    # These are display-only copy changes; no presentation truncation.
    template = read('app/templates/access/overview/index.html')
    assert '{{ workspace.supporting_text }}' in template
    assert '{{ boundary.description }}' in template
    assert 'whitespace-nowrap' not in template


def test_uat_access_boundaries_intro_precedes_one_accessible_card() -> None:
    template = read('app/templates/access/overview/index.html')
    assert '{% import "components/section_intro.html" as section_intro %}' in template
    anchor = template.split('{% if access_overview.boundaries %}', 1)[1]
    assert "section_intro.render('Access Boundaries'," in anchor
    assert "id='access-boundaries-heading'" in anchor
    assert 'aria-labelledby="access-boundaries-heading"' in anchor
    assert 'operational_section.shell_classes()' in anchor
    assert anchor.index("section_intro.render('Access Boundaries'") < anchor.index(
        '<section class="{{ operational_section.shell_classes() }}"'
    )
    assert "'Access Boundaries'" not in anchor.split('<section class=', 1)[1]
    assert "operational_section.render(\n                'Access Boundaries'" not in anchor
    assert '{% for boundary in access_overview.boundaries %}' in anchor
    assert 'table_label.status_indicator_label(boundary.status_label, boundary.status_tone)' in anchor
    assert 'xl:grid-cols-4' in anchor
    assert anchor.count('<h2') == 0


def test_uat_review2_user_account_counts_keep_dynamic_break_glass_evidence() -> None:
    import ast
    from typing import Any

    source = read('app/access/overview/presentation.py')
    module = ast.parse(source)
    function = next(
        node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == '_user_supporting_text'
    )
    namespace: dict[str, Any] = {'Any': Any}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<user-posture>', 'exec'), namespace)
    supporting_text = namespace['_user_supporting_text']

    baseline = {'active': 2, 'total': 2, 'active_super_admins': 1, 'access_review': 0}
    assert supporting_text(baseline) == '2 accounts · 1 active Local DB break-glass admin.'
    assert len(supporting_text(baseline)) < 55
    assert supporting_text({**baseline, 'total': 1, 'active_super_admins': 2}) == (
        '1 account · 2 active Local DB break-glass admins.'
    )
    assert 'No active break-glass super admin' in supporting_text({**baseline, 'active_super_admins': 0})
    assert 'account admission issue(s)' in supporting_text({**baseline, 'access_review': 3})
    assert 'No active user account' in supporting_text({**baseline, 'active': 0})
    assert 'registered account(s) with' not in source


def test_access_overview_highlighted_descriptions_preserve_sources_and_rbac() -> None:
    source = read('app/access/overview/presentation.py')
    assert 'User lifecycle, source, activation, and roles.' in source
    assert 'Enabled: stored setup and admission complete.' in source
    assert 'Code RBAC; inactive roles deny access.' in source
    assert "if summary['enabled_incomplete']:" in source
    assert "if summary['jit_policy_review']:" in source
    assert "summary['inactive_assigned_users']" in source
    assert "permission_summary['posture_tone']" in source


@pytest.mark.parametrize('permission_allowed', [False, True])
def test_authentication_security_summary_read_is_permission_scoped(permission_allowed: bool) -> None:
    import ast
    from typing import Any

    source = ast.parse(read('app/access/overview/presentation.py'))
    functions = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name != '_can']
    reads: list[str] = []

    def security_summary() -> dict[str, str]:
        reads.append('security')
        return {
            'mfa': 'Required · Privileged',
            'bot': 'Disabled',
            'login_protection': 'Monitor Only',
            'posture_label': 'Controls Enabled',
            'posture_tone': 'info',
        }

    namespace: dict[str, Any] = {
        'Any': Any,
        '_can': lambda permission: permission_allowed and permission == 'identity_providers.view',
        'build_identity_provider_summary': lambda: {
            'total': 0,
            'enabled': 0,
            'configured': 0,
            'identity_links': 0,
            'posture_label': 'Not Configured',
            'posture_tone': 'unknown',
        },
        'build_authentication_security_summary': security_summary,
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), '<access-overview-scope>', 'exec'), namespace)
    result = namespace['build_access_overview']()
    assert reads == (['security'] if permission_allowed else [])
    assert [row['key'] for row in result['workspaces']] == (
        ['identity-providers', 'authentication-security'] if permission_allowed else []
    )
    assert result['workspace_count'] == (2 if permission_allowed else 0)
    assert result['attention_workspace_count'] == 0
    if permission_allowed:
        assert result['workspaces'][1]['action_endpoint'] == 'access.authentication_security.index'
        assert result['workspaces'][1]['metrics'][0][2] == 'Required · Privileged'


def test_activity_attention_highlight_does_not_redefine_workspace_availability() -> None:
    template = read('app/templates/access/overview/index.html')
    assert "workspace.key == 'activity-audit' and label == 'Attention · 24H' and value > 0" in template
    assert 'table_label.status_indicator_label(workspace.status_label, workspace.status_tone)' in template


def test_full_access_scope_has_six_sidebar_ordered_workspaces() -> None:
    import ast
    from typing import Any

    source = ast.parse(read('app/access/overview/presentation.py'))
    functions = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name != '_can']
    namespace: dict[str, Any] = {
        'Any': Any,
        '_can': lambda _permission: True,
        'build_user_access_summary': lambda: {
            'active': 4,
            'total': 4,
            'external': 1,
            'active_super_admins': 1,
            'access_review': 0,
            'posture_label': 'Ready',
            'posture_tone': 'normal',
        },
        'build_identity_provider_summary': lambda: {
            'total': 1,
            'enabled': 1,
            'configured': 1,
            'identity_links': 1,
            'enabled_incomplete': 0,
            'jit_policy_review': 0,
            'posture_label': 'Enabled',
            'posture_tone': 'normal',
        },
        'build_authentication_security_summary': lambda: {
            'mfa': 'Optional',
            'bot': 'Disabled',
            'login_protection': 'Monitor Only',
            'posture_label': 'Controls Enabled',
            'posture_tone': 'info',
        },
        'build_roles_overview_summary': lambda: {
            'active_roles': 5,
            'system_roles': 5,
            'custom_roles': 0,
            'baseline_drift_count': 0,
            'inactive_assigned_users': 0,
            'posture_label': 'Ready',
            'posture_tone': 'normal',
        },
        'build_permission_registry_summary': lambda: {
            'canonical_permissions': 72,
            'control_modules': 20,
            'drift_count': 0,
            'role_mappings': 192,
            'unused_contracts': 5,
            'posture_label': 'Synchronized',
            'posture_tone': 'normal',
        },
        'get_activity_audit_summary': lambda: {
            'events_24h': 29,
            'attention_24h': 15,
            'actors_24h': 2,
            'posture_label': 'Available',
            'posture_tone': 'normal',
        },
    }
    exec(compile(ast.Module(body=functions, type_ignores=[]), '<access-overview-full>', 'exec'), namespace)
    result = namespace['build_access_overview']()
    assert [row['label'] for row in result['workspaces']] == [
        'Users',
        'Identity Providers',
        'Authentication Security',
        'Roles',
        'Permissions',
        'Activity Audit',
    ]
    assert result['workspace_count'] == 6
    assert len(result['boundaries']) == 4
    assert all(len(row['metrics']) == 3 for row in result['workspaces'])
    assert result['overall_status_label'] == 'Informational'
    assert result['attention_workspace_count'] == 0
    assert result['workspaces'][-1]['status_label'] == 'Available'


def test_permission_supporting_copy_preserves_dynamic_counts_and_drift_review() -> None:
    import ast
    from typing import Any

    source = ast.parse(read('app/access/overview/presentation.py'))
    function = next(
        node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == '_permission_supporting_text'
    )
    namespace: dict[str, Any] = {'Any': Any}
    exec(compile(ast.Module(body=[function], type_ignores=[]), '<permission-copy>', 'exec'), namespace)
    supporting = namespace['_permission_supporting_text']
    assert supporting({'drift_count': 0, 'role_mappings': 192, 'unused_contracts': 5}) == (
        '192 role-permission mappings; 5 unassigned contracts.'
    )
    assert supporting({'drift_count': 0, 'role_mappings': 1, 'unused_contracts': 1}) == (
        '1 role-permission mapping; 1 unassigned contract.'
    )
    assert 'RBAC convergence workflow after review' in supporting({'drift_count': 2})
