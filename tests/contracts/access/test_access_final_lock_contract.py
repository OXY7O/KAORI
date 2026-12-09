from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def _assert_governed_modal_widths(source: str) -> None:
    """Retain steps, governed/membership, and default modal widths in order."""
    width_policy = (
        "'max-w-6xl' if presentation == 'steps' "
        "else 'max-w-3xl' if presentation in ['governed', 'membership'] "
        "else 'max-w-xl'"
    )
    assert width_policy in source


def test_access_final_lock_is_release_gated_and_documented() -> None:
    lock = read('docs/design/KAORI_ACCESS_LOCK_V1.md')
    ownership = read('docs/architecture/ACCESS_OWNERSHIP.md')
    quality_gate = read('scripts/quality_gate.sh')
    verifier = read('scripts/verify_access_final_lock.py')

    assert 'Final Locked — Access v1' in ownership
    assert 'KAORI Access Final Lock v1' in lock
    assert 'python scripts/verify_access_final_lock.py' in quality_gate
    assert "print(f'PASS — KAORI Access Final Lock v1 · {len(templates)} templates')" in verifier
    assert "print('FAIL — KAORI Access Final Lock v1')" in verifier


def test_access_final_lock_preserves_authentication_actor_and_session_security() -> None:
    config = read('app/config/default.py')
    queries = read('app/platform_operations/notifications/queries.py')
    actors = read('app/platform_operations/notifications/actors.py')
    session = read('app/access/authentication/session.py')

    assert 'AUTH_REMEMBER_ME_DAYS = _bounded_env_int(' in config
    assert "'AUTH_REMEMBER_ME_DAYS'," in config
    assert 'REMEMBER_COOKIE_DURATION = timedelta(days=AUTH_REMEMBER_ME_DAYS)' in config
    assert 'remember = bool(remember_requested and not user.is_admin_level)' in session
    assert 'login_user(user, remember=remember, fresh=True)' in session
    assert "session['_remember'] = 'clear'" in session

    assert 'func.count(func.distinct(Notification.actor_key))' in queries
    assert 'Notification.actor_key == normalized_actor_key' in queries
    assert "key='unauthenticated'" in actors
    assert "key='system:kaori'" in actors
    assert 'def actor_snapshot_for_user(' in actors


def test_access_final_lock_protects_content_driven_modal_formatter_boundary() -> None:
    modal = read('app/templates/components/resource_detail_modal.html')

    assert 'h-auto max-h-[calc(100dvh-1rem)]' in modal
    assert 'max-h-[calc(100dvh-1rem) ]' not in modal
    djlint_off = modal.find('{# djlint:off #}')
    dialog_open = modal.find('<section id="{{ dialog_id }}"')
    dialog_close = modal.find('</section>', dialog_open)
    djlint_on = modal.find('{# djlint:on #}')

    assert 0 <= djlint_off < dialog_open < dialog_close < djlint_on


def test_current_access_documents_do_not_reopen_the_locked_ui() -> None:
    current_docs = (
        read('app/access/README.md'),
        read('app/access/users/README.md'),
        read('docs/architecture/ACCESS_OWNERSHIP.md'),
        read('docs/design/KAORI_ACCESS_LOCK_V1.md'),
    )

    for document in current_docs:
        assert 'UI not final locked' not in document
        assert 'not final-lock the UI' not in document


def test_uat4_access_modals_share_header_footer_chrome_without_changing_dialog_bodies() -> None:
    shared = read('app/templates/components/destructive_confirmation_modal.html')
    host = read('app/templates/components/resource_detail_modal.html')
    permissions = read('app/templates/access/permissions/index.html')
    roles = read('app/templates/access/roles/index.html')
    activity = read('app/templates/access/activity_audit/index.html')
    users = read('app/templates/access/users/index.html')

    for page in (permissions, roles, activity):
        assert 'resource_detail_modal.host(' in page
    for label in ('Permission', 'Role', 'Activity'):
        assert f"resource_detail_modal.host('{label}'" in (permissions + roles + activity)
    assert 'data-resource-detail-header-host' in host
    assert 'data-resource-detail-close' in host
    assert 'data-resource-detail-summary-host' in host
    assert 'footer_text' in host

    assert 'access_chrome=false' in shared
    assert "presentation in ['steps', 'kubernetes'] or access_chrome" in shared
    assert 'if access_chrome else' in shared
    assert 'data-destructive-modal-confirm' in shared
    assert 'data-destructive-modal-close' in shared
    assert 'data-submit-button-id="{{ confirm_button_id }}"' in shared
    _assert_governed_modal_widths(shared)
    assert "if presentation == 'steps' else 'space-y-5 p-5'" in shared
    assert 'scope_value }} · Confirmation required' in shared
    assert 'access_chrome=true' in roles and 'access_chrome=true' in users
    assert roles.count('access_chrome=true') == 1
    assert users.count('access_chrome=true') == 1
    assert 'role-delete-confirmation' in roles
    assert 'delete-user-modal' in users


def test_uat5_access_detail_headers_follow_permission_reference_without_body_relayout() -> None:
    permission = read('app/templates/access/permissions/partials/_permission_detail.html')
    role = read('app/templates/access/roles/partials/_role_detail.html')
    activity = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    host = read('app/templates/components/resource_detail_modal.html')
    confirmation = read('app/templates/components/destructive_confirmation_modal.html')

    # Screenshot reference: identity icon, title + state, description, metadata.
    permission_header = permission.split('<header data-resource-detail-header', 1)[1].split('</header>', 1)[0]
    role_header = role.split('<header data-resource-detail-header', 1)[1].split('</header>', 1)[0]
    activity_header = activity.split('<header data-resource-detail-header', 1)[1].split('</header>', 1)[0]
    for header in (permission_header, role_header, activity_header):
        assert 'detail_ui.expanded_workspace_icon_classes()' in header
        assert 'detail_ui.header_identity_row()' in header
        assert header.index('table_label.status_label(') < header.index('mt-1')
        assert header.index('mt-1') < header.index('mt-2 flex min-w-0 flex-wrap items-center')
        assert 'table_label.metadata_label(' in header

    for expression in ('permission.state.label', 'permission.key', 'permission.module_label'):
        assert expression in permission_header
    for expression in ('detail.state_label', 'detail.type_short', 'role.name'):
        assert expression in role_header
    for expression in ('item.status_label', 'item.category_label', 'item.message'):
        assert expression in activity_header

    # The resource detail host retains the shared close button and footer.
    assert 'data-resource-detail-header-host' in host
    assert 'data-resource-detail-summary-host' in host
    assert 'data-resource-detail-close' in host
    assert 'footer_text' in host

    # The Access-only destructive variant adopts the same hierarchy; no false
    # Canonical status for destructive actions, no changed default or dialog body.
    assert 'access_chrome=false' in confirmation
    assert "table_label.status_label('Confirmation Required', 'warning', 'shield-alert', 'detail')" in confirmation
    assert "table_label.metadata_label(scope_value, 'shield-check')" in confirmation
    assert "table_label.metadata_label(action_label, 'archive-x')" in confirmation
    assert "if access_chrome else 'min-w-0'" in confirmation
    _assert_governed_modal_widths(confirmation)
    assert 'data-destructive-modal-confirm' in confirmation
    assert 'data-submit-button-id="{{ confirm_button_id }}"' in confirmation
    assert 'Canonical' not in confirmation


def test_access_administration_form_actions_reuse_canonical_button_variants() -> None:
    from jinja2 import Environment

    cases = (
        ('app/templates/access/users/form.html', 1, 1),
        ('app/templates/access/users/reset_password.html', 1, 1),
        ('app/templates/access/roles/form.html', 3, 1),
        ('app/templates/access/identity_providers/form.html', 1, 2),
    )
    for path, expected_primary, expected_secondary in cases:
        template = read(path)
        Environment().parse(template)
        assert 'components/action_button.html' in template
        assert template.count("action_button.classes('primary')") == expected_primary
        assert template.count("action_button.classes('secondary')") == expected_secondary

    user = read('app/templates/access/users/form.html')
    reset = read('app/templates/access/users/reset_password.html')
    role = read('app/templates/access/roles/form.html')
    provider = read('app/templates/access/identity_providers/form.html')

    for template in (user, reset):
        assert 'form.hidden_tag()' in template
        assert 'data-operation-submit' in template
        assert 'data-loading-label=' in template
    assert 'data-operation-submit-label' in user
    assert 'Reset Password</span>' in reset
    assert 'form.hidden_tag()' in role
    assert 'read_only and can_mutate_role' in role
    assert 'read_only and is_system_role' in role
    assert "page_mode == 'clone'" in role
    assert 'form.hidden_tag()' in provider
    assert "formaction=\"{{ url_for('identity_providers.test_configuration'" in provider
    assert 'formmethod="post"' in provider
    assert 'Test Connection</button>' in provider
    assert 'Save Provider</button>' in provider


def test_activity_audit_administrative_view_skips_inactive_register() -> None:
    routes = read('app/access/activity_audit/routes.py')
    assert routes.count('evidence = build_administrative_evidence_context(') == 1
    assert routes.count("@permission_required('activity_audit.view')") == 3
    admin_branch = routes.split('    if admin_view_requested:', 1)[1].split('    context.update(', 1)[0]
    assert 'get_activity_audit_summary()' in admin_branch
    assert 'build_activity_audit_context(' not in admin_branch
    assert 'abort(403)' in admin_branch
    assert 'HX-History-Restore-Request' in routes
    assert "@bp.get('/administrative-evidence')" in routes


def test_activity_audit_register_uses_canonical_pagination_and_literal_search() -> None:
    queries = read('app/platform_operations/notifications/queries.py')
    activity = queries.split('def get_notification_activity_context(', 1)[1].split(
        'def get_notification_activity_detail(', 1
    )[0]
    card = read('app/templates/access/activity_audit/partials/_activity_table_card.html')
    content = read('app/templates/access/activity_audit/partials/_activity_table_content.html')
    administrative = read('app/templates/access/activity_audit/partials/_administrative_evidence.html')
    assert 'rows, pagination = paginate_query(' in activity
    assert 'search.strip()[:120]' in activity
    assert activity.count('icontains(normalized_search, autoescape=True)') == 5
    assert 'Notification.created_at.desc(), Notification.id.desc()' in activity
    assert 'registry_ui.filter_form(' in card
    assert 'registry_ui.clear_filters_link(' in card
    assert 'registry_ui.footer(' in content
    assert 'noscript_submit=true' in content and 'noscript_submit=true' in administrative
    assert 'Apply Filters' in card and 'Apply Filters' in administrative
    assert 'No Activity Register records match' in content


def test_activity_audit_unknown_authentication_action_does_not_become_sign_in() -> None:
    from app.platform_operations.notifications.event_catalog import build_event_context

    unknown = build_event_context('authentication', {'access_action': 'unrecognized'}, 'User signed in')
    assert unknown['target_type'] == 'Authentication Evidence'
    assert unknown['event_icon'] == 'history'
    historical = build_event_context('authentication', {}, 'User signed in')
    assert historical['event_icon'] == 'log-in'
    known = build_event_context('authentication', {'access_action': 'session_expired'}, 'Session expired')
    assert known['target_type'] == 'Security Control'


def test_activity_audit_malformed_metadata_and_actor_snapshot_are_not_inferred() -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from typing import Any, cast

    from app.models.notification import Notification
    from app.platform_operations.notifications.metadata import redact_operational_metadata
    from app.platform_operations.notifications.presentation import _serialize_notification

    for malformed in ([], ['unexpected'], 'not an object', 42, True):
        assert redact_operational_metadata(cast(Any, malformed)) == {}
    notification = cast(
        Notification,
        SimpleNamespace(
            id=1,
            user_id=None,
            actor_key='legacy:unknown',
            actor_label='Recorded label',
            actor_snapshot_json=['invalid'],
            metadata_json=['invalid'],
            created_at=datetime.now(UTC),
            event_type='authentication',
            category_key='access',
            status='info',
            title='Historical event',
            message='Recorded',
            detail=None,
            action_url=None,
            is_read=False,
        ),
    )
    result = _serialize_notification(notification, include_metadata=True)
    assert result['actor_type'] == 'unknown'
    assert result['user_label'] == 'Recorded label'
    assert result['user_role'] == 'Not Recorded'
    assert result['user_auth_source'] == 'Not Recorded'


def test_activity_audit_sensitive_evidence_candidate_cache_and_copy() -> None:
    routes = read('app/access/activity_audit/routes.py')
    index = read('app/templates/access/activity_audit/index.html')
    detail = read('app/templates/access/activity_audit/partials/_activity_detail.html')
    assert '@bp.after_request' in routes
    assert "response.headers['Cache-Control'] = 'no-store, max-age=0'" in routes
    assert 'hx-history="false"' in index
    assert 'Normalized Recorded Outcome' in detail


def test_activity_source_references_are_exact_and_fail_closed_after_redaction() -> None:
    from app.access.activity_audit.source_links import _exact_source_reference, _source_identifier
    from app.platform_operations.notifications.metadata import redact_operational_metadata

    assert _source_identifier('job-123') == 'job-123'
    assert _source_identifier(' job-123 ') is None
    assert _source_identifier('job/123') is None
    assert _source_identifier('job-123\n') is None
    assert _source_identifier('a' * 65) is None
    for value in (' job-123 ', 'job-123\n', 'password=synthetic-example', 'x' * 256, ['job-123'], None):
        raw = {'delivery_event_key': value}
        sanitized = redact_operational_metadata(raw) or {}
        assert _exact_source_reference(raw, sanitized, 'delivery_event_key', limit=255) is None
    raw = {'delivery_event_key': 'report.generated:123'}
    assert _exact_source_reference(raw, raw, 'delivery_event_key', limit=255) == 'report.generated:123'
    assert _exact_source_reference(raw, {}, 'delivery_event_key', limit=255) is None


def test_activity_source_link_candidate_preserves_permission_and_exact_lookup_boundaries() -> None:
    routes = read('app/access/activity_audit/routes.py')
    links = read('app/access/activity_audit/source_links.py')
    assert "can_view_jobs=current_user.has_permission('jobs.view')" in routes
    assert "can_view_deliveries=current_user.has_permission('integrations.manage')" in routes
    assert "current_user.has_permission('tenant.view') or current_user.has_permission('tenant.manage')" in routes
    assert 'if not can_view_jobs and not can_view_tenants and not can_view_deliveries:' in links
    assert 'JobExecution.query.filter_by(public_id=job_id)' in links
    assert 'TenantAuditEvidence.query.filter_by(public_id=evidence_id)' in links
    assert 'NotificationDelivery.query.filter_by(event_key=delivery_key)' in links
    assert "'delivery_event_key' if 'delivery_event_key' in raw else 'event_key'" in links


def test_activity_metadata_read_projection_is_globally_bounded_and_non_mutating() -> None:
    from app.platform_operations.notifications.metadata import project_operational_metadata

    raw = {'job_public_id': 'job-123', 'password': 'synthetic', 'nested': {'count': 2}}
    projected, limited = project_operational_metadata(raw)
    assert not limited
    assert projected == {'job_public_id': 'job-123', 'nested': {'count': 2}}
    assert raw['password'] == 'synthetic'
    assert project_operational_metadata(None) == ({}, False)
    for value in (
        ['not an object'],
        {'values': [0] * 501},
        {'values': [[0] * 500 for _ in range(5)]},
        {'values': ['a' * 32768 for _ in range(9)]},
        {'value': 'a' * 32769},
        {'a' * 257: 1},
    ):
        assert project_operational_metadata(value) == ({}, True)
    deep: dict[str, object] = {}
    for _ in range(12):
        deep = {'nested': deep}
    assert project_operational_metadata(deep) == ({}, True)


def test_activity_audit_cross_tab_sync_uses_outer_workspace_when_embedded() -> None:
    registry = read('app/templates/components/table_registry.html')
    navigation = read('app/templates/components/framed_workspace_tabs.html')
    workspace = read('app/templates/access/activity_audit/partials/_audit_records_workspace.html')
    card = read('app/templates/access/activity_audit/partials/_activity_table_card.html')
    content = read('app/templates/access/activity_audit/partials/_activity_table_content.html')
    administrative = read('app/templates/access/activity_audit/partials/_administrative_evidence.html')
    assert registry.count("sync='closest section:replace'") == 3
    assert 'hx_sync=none' in navigation
    assert "hx_sync='#activity-audit-records:replace'" in workspace
    assert '#activity-audit-records:replace' in card and '#activity-audit-records:replace' in administrative
    assert card.count('sync=audit_sync') == 2
    assert 'sync=audit_sync' in content
    assert administrative.count('sync=audit_sync') == 3


def test_activity_actor_options_use_committed_recent_label_and_keep_selected_key() -> None:
    queries = read('app/platform_operations/notifications/queries.py')
    activity = queries.split('def get_notification_activity_context(', 1)[1].split(
        'def get_notification_activity_detail(', 1
    )[0]
    assert 'func.row_number()' in activity
    assert 'partition_by=Notification.actor_key' in activity
    assert 'order_by=(Notification.created_at.desc(), Notification.id.desc())' in activity
    assert 'or_(Notification.created_at >= cutoff, Notification.actor_key == normalized_actor_key)' in activity
    assert 'ranked_actors.c.actor_rank == 1' in activity
    assert 'Selected actor (no hot evidence)' in activity
    assert 'func.max(Notification.actor_label)' not in activity


def test_identity_provider_registry_mutations_stage_success_before_commit() -> None:
    service = read('app/access/identity_providers/service.py')
    routes = read('app/access/identity_providers/routes.py')
    notifications = read('app/access/identity_providers/notifications.py')
    create = service.split('def create_identity_provider(', 1)[1].split('class ProviderIdentityRebindError', 1)[0]
    update = service.split('def update_identity_provider(', 1)[1].split('def commit_identity_projection(', 1)[0]
    for mutation in (create, update):
        assert mutation.index('stage_identity_provider_mutation(') < mutation.index('db.session.commit()')
        assert mutation.index('with _identity_provider_mutation_transaction():') < mutation.index(
            'stage_identity_provider_mutation('
        )
    assert create.index('db.session.flush()') < create.index('stage_identity_provider_mutation(')
    assert update.index('revoke_disabled_provider_session_generations(provider)') < update.index(
        'stage_identity_provider_mutation('
    )
    assert routes.count('queue_operational_feedback(feedback)') == 2
    assert "event_type='identity_provider_created'" not in routes
    assert "event_type='identity_provider_updated'" not in routes
    assert "event_type='identity_provider_created' if created else 'identity_provider_updated'" in notifications


def test_identity_provider_atomic_evidence_failure_rolls_back_create_and_update() -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    import pytest

    from app.access.identity_providers import service
    from app.access.identity_providers.notifications import IdentityProviderEvidenceError

    actor = Mock()
    provider = Mock(enabled=False, authentication_revision=5)
    configuration = Mock()
    for create in (True, False):
        session = Mock()
        session.execute.return_value.scalar_one.return_value = True
        with (
            patch.object(service, 'db', SimpleNamespace(session=session)),
            patch.object(service, 'database_credential_candidate', return_value=provider),
            patch.object(service, 'credential_source', return_value='env'),
            patch.object(service, 'legacy_credential_candidate'),
            patch.object(service, 'apply_identity_provider_configuration'),
            patch.object(service, 'ensure_provider_identity_continuity'),
            patch.object(service, 'revoke_disabled_provider_session_generations', return_value=3),
            patch.object(service, 'select'),
            patch.object(
                service,
                'stage_identity_provider_mutation',
                side_effect=IdentityProviderEvidenceError('synthetic stage failure'),
            ) as stage,
            pytest.raises(IdentityProviderEvidenceError),
        ):
            if create:
                service.create_identity_provider(configuration, actor=actor)
            else:
                service.update_identity_provider(provider, configuration, actor=actor)
        stage.assert_called_once()
        session.commit.assert_not_called()
        session.rollback.assert_called_once()
