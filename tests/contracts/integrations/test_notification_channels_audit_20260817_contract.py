import re
from pathlib import Path

from jinja2 import Environment, nodes

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_notification_overview_summarizes_committed_workspaces_not_provider_catalog() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    service = read('app/integrations/delivery/notification_channels/service.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')

    overview = page.split("{% if active_tab == 'overview' %}", 1)[1].split(
        "{% elif active_tab == 'channels' %}",
        1,
    )[0]
    assert "'Delivery Providers'," not in overview
    assert 'for provider in payload.providers' not in overview
    assert "'Delivery Overview'," in overview
    assert "'Channel Readiness'," in overview
    assert "'Delivery Outcomes'," in overview
    assert "'Recent Delivery'," in overview
    assert 'payload.summary.total' in overview
    assert 'payload.summary.eligible' in overview
    assert 'payload.overview.archived' in overview
    assert 'payload.overview.delivery_total' in overview
    assert 'payload.overview.outcomes[key]' in overview
    assert 'for delivery in payload.overview.recent' in overview
    assert 'No Delivery Records Yet' in overview
    assert 'Committed · all time' in overview
    assert 'Committed delivery attempts · all time.' in overview
    assert 'Provider acceptance does not prove human receipt.' in overview
    assert "tab='channels'" in overview and "tab='delivery'" in overview
    assert 'hx-target="#notification-channels-workspace"' in overview
    assert 'hx-select="#notification-channels-workspace"' in overview
    assert 'def notification_overview_metrics() -> dict[str, Any]:' in helpers
    assert "NotificationChannel.query.filter_by(lifecycle_state='retired').count()" in helpers
    assert 'db.session.query(NotificationDelivery.status, func.count(NotificationDelivery.id))' in helpers
    assert '.limit(5)' in helpers
    assert "'overview': notification_overview_metrics() if include_overview else None" in service
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    assert "include_overview=active_tab == 'overview'" in routes
    assert "'ownership': 'Consumers emit; KAORI delivers.'" in service
    assert 'credential_payload' not in overview


def test_delivery_activity_declares_hot_scope_and_authorized_lifecycle_handoff() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    delivery = page.split("{% elif active_tab == 'delivery' %}", 1)[1]
    assert "section_intro.render('Delivery Journal'," in delivery
    assert 'Review hot committed attempts and retry evidence.' in delivery
    assert 'archive bundles are governed separately in Data Lifecycle.' in delivery
    assert 'Hot committed attempts and source evidence; archive history is artifact-level.' in delivery
    assert "current_user.has_permission('platform_operations.view_data_lifecycle')" in delivery
    assert (
        "url_for('platform_operations.data_lifecycle.index', tab='policies', domain='notification_delivery')"
        in delivery
    )
    assert 'aria-label="Open Notification Delivery retention policy in Data Lifecycle"' in delivery
    assert 'header_actions=delivery_clear_action' in delivery
    assert "table_registry.clear_filters_link('notification_channels.index'" in delivery
    assert "table_registry.filter_form('notification_channels.index'" in delivery
    assert "table_registry.footer('notification_channels.index'" in delivery
    assert 'payload.delivery_pagination.allowed_per_page' in delivery
    assert 'per_record_archive' not in delivery
    assert "url_for('data_lifecycle.download'" not in delivery


def test_retention_policy_url_resolves_canonical_registered_blueprint() -> None:
    """Catch Jinja url_for BuildError before browser UAT."""
    from flask import Flask, url_for

    from app.platform_operations import bp as platform_operations_bp

    registration = read('app/platform_operations/__init__.py')
    assert "bp.register_blueprint(data_lifecycle_bp, url_prefix='/data-lifecycle')" in registration

    app = Flask(__name__)
    app.register_blueprint(platform_operations_bp)
    with app.test_request_context():
        target = url_for(
            'platform_operations.data_lifecycle.index',
            tab='policies',
            domain='notification_delivery',
        )
    assert target.startswith('/platform-operations/data-lifecycle/')
    assert 'tab=policies' in target
    assert 'domain=notification_delivery' in target


def test_notification_overview_uses_one_card_below_shared_section_intro() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    overview = page.split("{% if active_tab == 'overview' %}", 1)[1].split(
        "{% elif active_tab == 'channels' %}",
        1,
    )[0]
    snapshot = overview.split(
        '<section class="space-y-4" aria-labelledby="notification-snapshot-heading">',
        1,
    )[1].split(
        '<section class="space-y-4" aria-labelledby="notification-contract-heading">',
        1,
    )[0]

    assert "section_intro.render('Operational Snapshot'," in snapshot
    assert 'notification-snapshot-heading' in snapshot
    assert 'Channel readiness, committed delivery outcomes, and recent delivery activity.' in snapshot
    assert snapshot.index("section_intro.render('Operational Snapshot',") < snapshot.index(
        'integration_ui.section_shell_classes()'
    )
    assert snapshot.count('integration_ui.section_shell_classes()') == 1
    assert 'grid min-w-0 lg:grid-cols-5' in snapshot
    assert 'lg:col-span-2' in snapshot and 'lg:col-span-3' in snapshot
    assert 'lg:border-b-0 lg:border-r' in snapshot
    assert snapshot.count('notification_subsection(') == 3
    assert 'notification_section(' not in snapshot
    assert 'aria-label="Recent committed delivery attempts"' in snapshot
    assert 'grid-cols-[minmax(0,1fr)_auto]' in snapshot
    assert 'sm:grid-cols-[minmax(0,1fr)_minmax(0,11rem)_auto]' in snapshot
    assert '{% if payload.overview.recent %}' in snapshot
    assert "table_ui.title_cell(delivery.event_label, delivery.channel_name, 'bell-ring')" in snapshot
    shared_title_cell = (
        read('app/templates/components/table_primitives.html')
        .split('{% macro title_cell(', 1)[1]
        .split('{%- endmacro %}', 1)[0]
    )
    assert 'title="{{ name }}"' in shared_title_cell
    assert 'title="{{ supporting_text }}"' in shared_title_cell
    assert 'delivery.created_at|user_datetime("Unknown time")' in snapshot
    assert 'Delivery outcome:' in snapshot
    assert 'table_label.status_label(delivery.status_label, delivery.status_tone' in snapshot
    assert 'Showing up to 5 committed records.' in snapshot
    assert 'No Delivery Records Yet' in snapshot
    assert 'hx-push-url="true"' in snapshot
    assert snapshot.count('hx-target="#notification-channels-workspace"') == 1


def test_notification_lifecycle_modal_header_footer_use_shared_kaori_contract() -> None:
    deletion = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    retirement = read('app/templates/integrations/delivery/notification_channels/partials/_channel_retire_dialog.html')
    for modal in (deletion, retirement):
        assert '{% import "components/action_button.html" as action_button %}' in modal
        assert 'data-kaori-native-dialog' in modal
        assert 'flex h-10 w-10 shrink-0 items-center justify-center rounded-xl' in modal
        assert 'text-xl font-semibold leading-7 text-content-primary' in modal
        assert 'data-kaori-dialog-close' in modal
        assert 'border-b border-outline-subtle bg-surface-card px-5 py-4 sm:px-6' in modal
        assert 'border-t border-outline-subtle bg-surface-card px-5 py-4 sm:px-6' in modal
        assert "action_button.classes('secondary')" in modal
        assert "action_button.classes('primary')" in modal
        assert 'aria-label="Notification Channel Lifecycle Actions"' in modal
    assert 'Delivery history and report links remain.' in deletion
    assert 'Delete requires <strong>zero records and zero report references</strong>.' in deletion
    assert 'Retirement Is Permanent' in retirement
    assert re.search(r'name="retirement_reason"\s+required\s+minlength="8"\s+maxlength="500"', retirement)
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in retirement
    assert 'channel.report_schedule_count' in retirement


def test_notification_channels_use_three_canonical_workspace_tabs() -> None:
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')

    assert "_WORKSPACE_TABS = {'overview', 'channels', 'delivery'}" in routes
    assert "('overview', 'Overview', 'layout-dashboard'" in page
    assert "('channels', 'Channels', 'send'" in page
    assert "('delivery', 'Delivery Activity', 'history'" in page
    assert 'components/workspace_tabs.html' in page
    assert 'workspace_tabs.render_navigation' in page
    assert 'workspace_tabs.render_navigation(notification_tab_items,' in page
    assert '{% set notification_tab_items = [' in page
    assert 'framed_workspace_tabs' not in page
    assert "hx_target='#notification-channels-workspace'" in page
    assert "hx_select='#notification-channels-workspace'" in page
    assert page.index('workspace_tabs.render_navigation') < page.index('page_hero.shell_classes()')
    assert page.count('section_intro.render(') == 3
    assert "('overview', 'Overview', 'layout-dashboard', none," in page
    assert "('channels', 'Channels', 'send', none," in page
    assert "('delivery', 'Delivery Activity', 'history', none," in page
    for obsolete in (
        'Notification Delivery Overview',
        'Channel Configuration & Registry',
        'Committed Delivery Evidence',
    ):
        assert obsolete not in page
    assert "section_intro.render('Delivery Contract & Ownership'" in page
    assert "section_intro.render('Delivery Journal'" in page
    assert 'notification-channels-content-title' not in page
    assert page.index('table_block.inventory_block_header(') < page.index(
        "table_registry.filter_form('notification_channels.index'"
    )
    assert 'loading_bar.render(loading_id, label=loading_label)' in read('app/templates/components/table.html')
    assert 'id="notification-channels-workspace"' in page


def test_notification_setup_summaries_and_ownership_remain_concise() -> None:
    providers = read('app/integrations/delivery/notification_channels/providers/__init__.py')
    service = read('app/integrations/delivery/notification_channels/service.py')

    summaries = (
        'Use a dedicated Telegram bot and destination; keep its token encrypted in KAORI.',
        'Use an approved SMTP relay, sender identity, and operational recipients.',
        'Use a Teams Workflow webhook; legacy Office 365 connector URLs are unsupported.',
    )
    assert all(len(summary) <= 85 for summary in summaries)
    for summary in summaries:
        assert f"setup_summary='{summary}'" in providers

    assert 'Encrypt Telegram bot tokens as channel secrets' in providers
    assert 'STARTTLS, TLS/SMTPS, or an explicitly trusted relay policy.' in providers
    assert 'The Workflow trigger configured for Anyone authentication' in providers
    assert "'ownership': 'Consumers emit; KAORI delivers.'" in service


def test_notification_tab_macro_namespace_cannot_be_shadowed_by_local_assignment() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    parsed = Environment().parse(page)
    imported_macros = {node.target for node in parsed.find_all(nodes.Import)}
    assigned_names = {node.target.name for node in parsed.find_all(nodes.Assign) if isinstance(node.target, nodes.Name)}

    assert 'workspace_tabs' in imported_macros
    assert 'workspace_tabs' not in assigned_names
    assert 'workspace_tabs.render_navigation(notification_tab_items,' in page


def test_notification_channel_registries_follow_kaori_rows_contract() -> None:
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    channels_workspace = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html'
    )

    assert "request.args.get('channel_per_page', default=5, type=int)" in routes
    assert "request.args.get('delivery_per_page', default=5, type=int)" in routes
    assert 'paginate_query(query, page=page, per_page=per_page)' in helpers
    assert "page_param='channel_page'" in channels_workspace
    assert "per_page_param='channel_per_page'" in channels_workspace
    assert "page_param='delivery_page'" in page
    assert "per_page_param='delivery_per_page'" in page
    assert 'payload.channel_pagination.allowed_per_page' in channels_workspace
    assert 'payload.delivery_pagination.allowed_per_page' in page


def test_delivery_activity_exposes_persisted_retry_and_dedup_evidence() -> None:
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    projection = read('app/integrations/delivery/notification_channels/service_helpers.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')

    assert 'query = NotificationDelivery.query' in helpers
    assert 'query = query.order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())' in helpers
    assert 'paginate_query(query, page=page, per_page=per_page)' in helpers
    assert 'def _delivery_view(' in helpers
    assert '**_delivery_view(row)' in helpers
    assert "'attempt_count': delivery.attempt_count" in projection
    assert "'provider_message_id': delivery.provider_message_id or ''" in projection
    assert "'error_message': delivery.error_message or ''" in projection
    for label in ('Channel', 'Event', 'Scope', 'Severity', 'Status', 'Attempts', 'Recorded', 'Evidence'):
        assert f'>{label}<' in page
    assert 'No Notification Deliveries Recorded' in page


def test_delivery_policy_catalog_is_source_controlled_and_not_duplicated_in_forms() -> None:
    catalog = read('app/integrations/delivery/notification_channels/catalog.py')
    definition = read('app/definitions/catalogs/platform_operations/notifications/outbound_delivery.yaml')
    forms = read('app/integrations/delivery/notification_channels/forms.py')
    service = read('app/integrations/delivery/notification_channels/service.py')

    assert "expected_kind='notification_delivery_contract'" in catalog
    assert 'domains:' in definition
    assert 'events:' in definition
    assert 'block_storage' not in forms
    assert '_SUPPORTED_EVENT_TYPES' not in forms
    assert '_DOMAIN_LABELS' not in service
    assert '_EVENT_LABELS' not in service
    assert 'domain_keys()' in forms
    assert 'event_type_keys()' in forms
    assert 'domain_options()' in service
    assert 'event_type_options()' in service


def test_provider_registry_owns_transport_presentation_and_model_has_no_product_default() -> None:
    providers = read('app/integrations/delivery/notification_channels/providers/__init__.py')
    service = read('app/integrations/delivery/notification_channels/service.py')
    model = read('app/models/notification_channel.py')

    assert 'transport: str' in providers
    assert 'configuration: str' in providers
    assert "transport='Bot API'" in providers
    assert "transport='SMTP'" in providers
    assert "transport='Teams Workflows'" in providers
    assert 'provider_status = {' not in service
    assert 'provider_key: Mapped[str] = mapped_column(db.String(40), nullable=False)' in model
    assert "default='telegram'" not in model
    assert 'default=list' in model


def test_provider_form_contract_is_adapter_owned_and_workspace_has_no_product_default() -> None:
    providers = read('app/integrations/delivery/notification_channels/providers/__init__.py')
    forms = read('app/integrations/delivery/notification_channels/forms.py')
    channels_workspace = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html'
    )
    channel_modals = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')

    assert 'form_partial: str' in providers
    assert 'form_parser: ProviderFormParser' in providers
    assert 'form_validator: ProviderFormValidator' in providers
    assert 'form_view: ProviderFormView' in providers
    assert 'adapter.form_parser(form, existing)' in forms
    assert 'errors.extend(adapter.form_validator(data))' in forms
    assert 'adapter.form_view(channel)' in forms
    assert "existing.provider_key if existing else ''" in forms
    assert 'form_channel.provider_key if form_channel else initial_provider' in channels_workspace
    assert 'Select provider' in channel_modals
    assert '{% include provider_option.form_partial %}' in channel_modals


def test_delivery_event_severity_scope_is_catalog_driven() -> None:
    catalog = read('app/integrations/delivery/notification_channels/catalog.py')
    service = read('app/integrations/delivery/notification_channels/service.py')
    definition = read('app/definitions/catalogs/platform_operations/notifications/outbound_delivery.yaml')

    assert 'def event_severity_scoped(key: str) -> bool:' in catalog
    assert 'severity_scoped: true' in definition
    assert 'severity_scoped: false' in definition
    assert 'event_severity_scoped(event_type)' in service


def test_channel_deletion_preserves_delivery_evidence_and_schedule_references() -> None:
    lifecycle = read('app/integrations/delivery/notification_channels/lifecycle.py')
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    channels_workspace = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html'
    )

    assert 'class NotificationChannelDeletionBlocked(ValueError):' in lifecycle
    assert 'NotificationDelivery.query.filter_by(channel_id=channel_id).count()' in lifecycle
    assert 'ReportSchedule.notification_channel_ids' in lifecycle
    assert 'if usage.blocked:' in lifecycle
    assert 'raise NotificationChannelDeletionBlocked(usage)' in lifecycle
    assert 'except NotificationChannelDeletionBlocked as exc:' in routes
    assert "event_type='integration.notification_channel.delete_blocked'" in routes
    assert 'channel.delete_blocked' in channels_workspace
    blockers = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    assert 'channel.delivery_record_count' in blockers
    assert 'channel.report_schedule_count' in blockers
    assert 'zero records and zero report references' in blockers


def test_notification_channel_feedback_separates_toast_deck_and_activity_audit() -> None:
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    workspace = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    modals = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')

    assert 'create_transient_feedback(' in routes
    assert 'OperationalDeliveryPolicy.DECK_ON_FAILURE' in routes
    assert 'OperationalDeliveryPolicy.PERSISTENT' in routes
    assert 'queue_feedback=True' in routes
    assert "'channel_name': channel_name" in routes
    assert "'provider_key': provider_key" in routes
    assert 'info_tip.render(' in workspace
    assert 'Channel Inventory Guidance' in workspace
    assert 'Operational Feedback:' in workspace
    assert 'Activity Audit:' in workspace
    assert 'grid gap-4 lg:grid-cols-3' not in workspace
    assert 'Provider secrets never appear in Toast, Notification Deck, or Activity Audit metadata.' in modals


def test_notification_channel_activity_audit_uses_integrations_category_and_readable_event_labels() -> None:
    categories = read('app/definitions/catalogs/platform_operations/notifications/event_categories.yaml')
    event_catalog = read('app/platform_operations/notifications/event_catalog.py')

    assert '- integration.' in categories
    assert "normalized.replace('.', ' ').replace('_', ' ')" in event_catalog
    assert "'channel_name': channel_name" in read('app/integrations/delivery/notification_channels/routes.py')
    assert "'provider_key': provider_key" in read('app/integrations/delivery/notification_channels/routes.py')


def test_delivery_registry_supports_exact_source_linked_event_filter() -> None:
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    service = read('app/integrations/delivery/notification_channels/service.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')

    assert "request.args.get('delivery_event_key', '')" in routes
    assert 'query.filter(NotificationDelivery.event_key == event_key)' in helpers
    assert "normalized_delivery_key = str(delivery_filters.event_key or '').strip()[:255]" in service
    assert "'delivery_filter': normalized_delivery_key" in service
    assert "table_ui.search_field('delivery_event_key'" in page
    assert "table_registry.filter_form('notification_channels.index'," in page
    assert "table_registry.clear_filters_link('notification_channels.index'," in page
    assert "'notification-delivery-registry'" in page
    assert "'notification-delivery-loading'" in page
    assert "'delivery_event_key': payload.delivery_filter" in page
    assert 'not receipt or readership by a person.' in page
    assert 'No Matching Deliveries' in page
    assert 'No committed delivery matches the selected filters.' in page


def test_notification_delivery_journal_filters_use_committed_sql_and_canonical_table() -> None:
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    service = read('app/integrations/delivery/notification_channels/service.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    channels = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    shared_table = read('app/templates/components/table_registry.html')

    for key in ('delivery_provider', 'delivery_domain', 'delivery_severity', 'delivery_status'):
        assert f"request.args.get('{key}', '')" in routes
        assert f'name="{key}"' in page
        assert f"'{key}': payload.delivery_filters." in page
    for predicate in (
        'NotificationDelivery.channel.has(NotificationChannel.provider_key == provider)',
        'NotificationDelivery.domain == domain',
        'NotificationDelivery.severity == severity',
        'NotificationDelivery.status == status',
    ):
        assert predicate in helpers
    assert 'normalized_delivery_provider in _PROVIDER_LABELS' in service
    assert "normalized_delivery_domain in {item['value'] for item in domain_options()}" in service
    assert 'normalized_delivery_severity in _SEVERITY_RANK' in service
    assert "normalized_delivery_status in {'queued', 'sent', 'failed', 'skipped'}" in service
    scope = helpers.split('def _filter_delivery_query(', 1)[1].split('def _delivery_statistics(', 1)[0]
    registry = helpers.split('def _delivery_registry_page(', 1)[1].split('def _report_id_for_delivery(', 1)[0]
    assert 'if status:' in scope
    assert registry.index('_filter_delivery_query(') < registry.index('rows, pagination = paginate_query(')
    assert "'delivery_filters_active': any(" in service
    assert 'if payload.delivery_filters_active' in page
    assert 'result_count=payload.delivery_pagination.total_items' in page
    assert "table_registry.footer('notification_channels.index'," in page
    assert "table_registry.clear_filters_link('notification_channels.index'," in page
    assert 'table_block.inventory_block_header(' in page
    assert page.index('table_block.inventory_block_header(') < page.index(
        "table_registry.filter_form('notification_channels.index'"
    )
    assert 'loading_bar.render(loading_id, label=loading_label)' in read('app/templates/components/table.html')
    assert 'hx-trigger="change, input changed delay:450ms"' in shared_table
    intro = (
        "section_intro.render('Archived Channels' if payload.channel_lifecycle == 'retired' else 'Configured Channels'"
    )
    assert intro in channels
    assert channels.index(intro) < channels.index('id="notification-channel-registry"')
    assert channels.index('id="notification-channel-registry"') < channels.index('table_block.inventory_block_header(')
    assert 'header_actions=channel_clear_action' in channels
    assert 'guide=info_tip.render(' in channels
    assert page.count("('Events', payload.delivery_contract.events") == 1
    assert "section_intro.render('Delivery Contract & Ownership'" in page
    assert "'Delivery Ownership'," not in page


def test_notification_refinement_reuses_header_info_tip_and_trailing_clear_filters() -> None:
    index = read('app/templates/integrations/delivery/notification_channels/index.html')
    channels = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    registry = read('app/templates/components/table_registry.html')
    table = read('app/templates/components/table.html')
    providers = read('app/integrations/delivery/notification_channels/providers/__init__.py')

    assert 'table_block.inventory_block_header(' in index
    assert 'loading_bar.render(loading_id, label=loading_label)' in table
    assert "'notification-delivery-loading'" in index
    assert 'lead=false' in index
    assert 'header_actions=delivery_clear_action' in index
    assert "table_ui.action_classes() ~ ' ml-auto'" not in index
    assert 'lead=true) -%}' in registry
    assert 'lead=lead) }}' in registry
    assert 'hx-indicator="#{{ loading_id }}"' in registry
    assert 'info_tip.render(' in channels
    assert 'Channel Inventory Guidance' in channels
    assert 'Validation Gate:' in channels
    assert 'Operational Feedback:' in channels
    assert 'Activity Audit:' in channels
    assert '<section class="grid gap-4 lg:grid-cols-3">' not in channels
    assert 'operational_section_card.render(' in index
    assert "'Delivery Statistics'" in index
    assert 'not receipt or readership by a person.' in index
    assert 'Notification Delivery Journal records committed attempts' in index
    assert 'Activity Audit records governed actions separately' in index
    assert 'notification delivery alone does not create an audit event.' in index
    assert "variant='guide'" in channels
    assert channels.index('info_tip.render(') < channels.index("variant='guide'")
    assert (
        index.index('operational_section_card.render(')
        < index.index("section_intro.render('Delivery Journal'")
        < index.index('table_block.inventory_block_header(')
    )
    assert 'Consumers choose destinations; the Alert Source governs alert routing and receivers.' in index
    assert 'KAORI governs credentials, validation, delivery evidence, retries and deduplication.' in index
    assert 'Allow ntfy HTTPS origins via NOTIFICATION_NTFY_ALLOWED_ORIGINS (app/worker); restrict egress.' in providers


def test_notification_registry_headers_follow_kubernetes_inventory_clear_filter_contract() -> None:
    channels = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    delivery = read('app/templates/integrations/delivery/notification_channels/index.html')
    shared_table = read('app/templates/components/table.html')
    shared_registry = read('app/templates/components/table_registry.html')
    kubernetes = read('app/templates/kubernetes/inventory/pods/partials/_table_card.html')

    assert 'table_ui.inventory_block_header(' in kubernetes
    assert 'header_actions=inventory_header_actions' in kubernetes
    assert 'loading_bar.render(loading_id, label=loading_label)' in shared_table
    for source, action in (
        (channels, 'channel_clear_action'),
        (delivery, 'delivery_clear_action'),
    ):
        assert f'{{% set {action} %}}' in source
        assert f'header_actions={action}' in source
        assert source.count("table_registry.clear_filters_link('notification_channels.index'") == 1
        assert (
            source.index("table_registry.clear_filters_link('notification_channels.index'")
            < source.index('table_block.inventory_block_header(')
            < source.index("table_registry.filter_form('notification_channels.index'")
        )
        assert 'table_block.inventory_filter_bar_classes()' in source
        assert 'classes=table_ui.inventory_filter_bar_classes()' not in source
    assert channels.index('guide=info_tip.render(') < channels.index(
        "table_registry.filter_form('notification_channels.index'"
    )
    assert '{% set channel_clear_action = none %}' in channels
    channel_filter_guard = (
        'payload.channel_filters.search or payload.channel_filters.provider or payload.channel_filters.state'
    )
    assert channel_filter_guard in channels
    assert '{% if payload.delivery_filters_active %}' in delivery
    assert "current_user.has_permission('platform_operations.view_data_lifecycle')" in delivery
    retention_policy_route = (
        "url_for('platform_operations.data_lifecycle.index', tab='policies', domain='notification_delivery')"
    )
    assert retention_policy_route in delivery
    assert 'header_actions=channel_clear_action' in channels
    assert 'header_actions=delivery_clear_action' in delivery
    assert "table_ui.action_classes() ~ ' ml-auto'" not in delivery
    assert 'hx-target="#{{ registry_id }}"' in shared_registry
    assert 'hx-indicator="#{{ loading_id }}"' in shared_registry
    assert "page_param='channel_page'" in channels
    assert "page_param='delivery_page'" in delivery
    assert "'tab': 'channels'" in channels
    assert "'tab': 'delivery'" in delivery
    assert 'integration_ui.interpretation_panel(' not in delivery
    assert "'Delivery Statistics'" in delivery
    assert 'md:grid-cols-3' not in delivery


def test_report_delivery_source_link_is_exact_committed_and_permissioned() -> None:
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    service = read('app/integrations/delivery/notification_channels/service.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    producer = read('app/reports/notifications.py')
    source_routes = read('app/reports/generated/routes.py')

    assert "current_user.has_permission('reports.view')" in routes
    assert 'can_view_reports: bool = False' in service
    assert "'report_source_url': _report_source_url(row, report_lookup) if can_view_reports else None" in helpers
    assert 'if can_view_reports' in helpers
    assert 'report_id not in report_lookup' in helpers
    assert "delivery.event_type != 'report.generated'" in helpers
    assert "delivery.asset_type != 'report'" in helpers
    assert "delivery.event_key != f'report.generated:{report_id}'" in helpers
    assert 'Report.query.filter(Report.id.in_(report_ids)).all()' in helpers
    assert 'report_id = _report_id_for_delivery(delivery)' in helpers
    assert "delivery.event_key != f'report.generated:{report_id}'" in helpers
    assert "return url_for('reports.generated_report_detail', report_id=report_id)" in helpers
    assert "event_key=f'report.generated:{report.id}'" in producer
    assert "@permission_required('reports.view')" in source_routes
    assert 'delivery.report_source_url' in page
    assert 'Open Report' in page


def test_review5_channels_registry_uses_canonical_filter_and_safe_server_pagination() -> None:
    template = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')

    assert "table_registry.filter_form('notification_channels.index'," in template
    assert "table_registry.clear_filters_link('notification_channels.index'," in template
    assert "form_id='notification-channel-filter-form'" in template
    assert 'name="channel_provider"' in template
    assert 'name="channel_state"' in template
    assert 'channel_search' in template
    assert "'channel_search': payload.channel_filters.search" in template
    assert 'No Matching Channels' in template
    assert 'result_count=payload.channel_pagination.total_items' in template
    for name in ('channel_search', 'channel_provider', 'channel_state'):
        assert f"request.args.get('{name}', '')" in routes
    assert 'func.lower(NotificationChannel.name).contains(search.lower(), autoescape=True)' in helpers
    assert 'NotificationChannel.provider_key == provider' in helpers
    assert 'NotificationChannel.enabled.is_(True)' in helpers
    assert 'NotificationChannel.enabled.is_(False)' in helpers
    assert 'query = query.order_by(NotificationChannel.name.asc(), NotificationChannel.id.asc())' in helpers
    assert 'paginate_query(query, page=page, per_page=per_page)' in helpers
    assert "request.args.get('channel_per_page', default=5, type=int)" in routes


def test_review5_delivery_activity_auto_htmx_filter_has_no_search_button() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    canonical = read('app/templates/components/table_registry.html')
    assert "form_id='notification-delivery-filter-form'" in page
    assert "page_param='delivery_page'" in page
    assert "per_page_param='delivery_per_page'" in page
    assert "'tab': 'delivery', 'delivery_event_key': payload.delivery_filter" in page
    assert 'Find Deliveries' not in page
    assert '>Reset</a>' not in page
    assert "table_registry.clear_filters_link('notification_channels.index'," in page
    assert 'hx-trigger="change, input changed delay:450ms"' in canonical
    assert 'hx-indicator="#{{ loading_id }}"' in canonical
    assert "sync='closest section:replace'" in canonical
    assert 'hx-sync="{{ sync }}"' in canonical
    assert 'table_block.inventory_block_header(' in page
    assert 'No Matching Deliveries' in page
    assert "request.args.get('delivery_per_page', default=5, type=int)" in read(
        'app/integrations/delivery/notification_channels/routes.py'
    )


def test_review5_provider_card_controls_and_modal_header_are_reusable() -> None:
    cards = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    modals = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')
    shared = read('app/templates/components/action_button.html')
    assert 'components/table_primitives.html' in cards
    assert "table_ui.action_classes(size='header')" in cards
    assert 'aria-label="Open {{ provider.label }} setup guide"' in cards
    assert 'aria-label="Configure {{ provider.label }} notification channel"' in cards
    assert 'data-dialog-target="notification-channel-guide-dialog"' in cards
    assert 'data-dialog-target="notification-channel-config-dialog"' in cards
    assert "table_label.metadata_label('Guided Setup', icon='book-open-check')" in modals
    assert 'id="notification-channel-guide-title"' in modals
    assert 'data-kaori-dialog-close' in modals
    assert 'focus-visible:ring-outline-focus' in shared


def test_review5_add_modal_has_catalog_provider_gallery_and_clear_header() -> None:
    template = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')
    providers = read('app/integrations/delivery/notification_channels/providers/__init__.py')
    assert "table_label.metadata_label('Edit Destination' if form_channel else 'New Destination'" in template
    assert 'Choose a Delivery Provider' not in template
    assert '{% for provider_option in payload.providers %}' in template
    assert 'Select provider' in template
    assert 'name="provider_key"' in template
    assert 'x-model="provider"' in template
    assert '{% include provider_option.form_partial %}' in template
    assert 'Telegram, Email, or Microsoft Teams' not in template
    assert 'Delivery Policy' in template
    assert 'Allowed Uses' in template
    for key in ('discord', 'slack', 'ntfy', 'telegram', 'email', 'microsoft_teams'):
        assert f"'{key}': NotificationProviderAdapter(" in providers
    for requirement in (
        'NOTIFICATION_NTFY_ALLOWED_ORIGINS',
        'NOTIFICATION_NTFY_CA_BUNDLE',
        'Anyone',
        'GitHub Actions',
        'STARTTLS',
        'TLS/SMTPS',
    ):
        assert requirement in providers
    assert 'Test Delivery' in providers


def test_channel_summary_responsive_width_retains_lifecycle_guidance() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    blockers = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    assert "table_ui.table_classes('w-full min-w-[860px] table-fixed lg:min-w-0')" in inventory
    assert 'min-w-[1100px]' not in inventory
    assert 'data-dialog-target="notification-channel-delete-blockers-{{ channel.id }}"' in drawer
    assert 'Delete Locked' in drawer
    assert 'channel.report_schedule_names' in blockers
    assert 'Channel already disabled' in blockers


def test_channel_lifecycle_tabs_use_activity_audit_framed_navigation() -> None:
    channels = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    audit = read('app/templates/access/activity_audit/partials/_audit_records_workspace.html')
    shared = read('app/templates/components/framed_workspace_tabs.html')

    assert '{% import "components/framed_workspace_tabs.html" as framed_tabs %}' in channels
    assert 'framed_tabs.render_navigation(' in channels
    assert 'framed_tabs.render_navigation(' in audit
    assert 'data-kaori-tab-variant="framed-workspace-v2-server"' in shared
    assert 'channel_lifecycle_tabs,' in channels
    assert 'payload.channel_lifecycle,' in channels
    assert "prefix='notification-channel-lifecycle'" in channels
    assert "aria_label='Channel lifecycle views'" in channels
    assert "hx_target='#notification-channel-registry'" in channels
    assert "hx_select='#notification-channel-registry'" in channels
    assert 'hx-indicator="#notification-channel-loading"' in channels
    assert "('active', 'Active', 'radio-tower', url_for(" in channels
    assert "('retired', 'Archived', 'archive', url_for(" in channels
    assert 'channel_per_page=payload.channel_pagination.per_page' in channels
    assert 'channel_page=1' in channels
    assert 'hx-swap="{{ hx_swap }}" hx-push-url="{{ hx_push_url }}"' in shared
    assert '{% if active_key == tab_key %}aria-current="page"{% endif %}' in shared
    assert 'min-h-10 shrink-0 items-center gap-2 rounded-t-xl' in shared
    assert 'flex flex-wrap items-center gap-2 border-b border-outline-subtle bg-surface-card px-4 py-3' not in channels
    assert "'channel_lifecycle': payload.channel_lifecycle" in channels


def test_channel_retirement_registry_filters_and_read_only_drawer() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    retire = read('app/templates/integrations/delivery/notification_channels/partials/_channel_retire_dialog.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    service = read('app/integrations/delivery/notification_channels/service.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    routes = read('app/integrations/delivery/notification_channels/routes.py')

    assert 'NotificationChannel.query.filter_by(lifecycle_state=lifecycle)' in helpers
    assert "'channel_lifecycle': normalized_lifecycle" in service
    assert "lifecycle=request.args.get('channel_lifecycle', 'active')" in routes
    assert "query['channel_lifecycle'] = 'retired'" in routes
    assert 'framed_tabs.render_navigation(' in inventory
    assert "aria_label='Channel lifecycle views'" in inventory
    assert "('retired', 'Archived', 'archive', url_for(" in inventory
    return_fields = inventory.split('{% macro channel_return_fields() -%}', 1)[1]
    return_fields = return_fields.split('{%- endmacro %}', 1)[0]
    assert 'name="channel_lifecycle"' in return_fields
    assert 'value="{{ payload.channel_lifecycle }}"' in return_fields
    assert "'channel_lifecycle': payload.channel_lifecycle" in inventory
    assert "payload.channel_lifecycle == 'retired'" in inventory
    assert "channel.lifecycle_state == 'active' and can_manage" in inventory
    assert "channel.lifecycle_state == 'active' and can_manage" in drawer
    assert 'notification_channels.retire' in retire
    retirement_textarea = retire.split('<textarea', 1)[1].split('>', 1)[0]
    for field in ('name="retirement_reason"', 'minlength="8"', 'maxlength="500"'):
        assert field in retirement_textarea
    assert 'required' in retirement_textarea.split()
    assert '{% if channel.report_schedule_count %}disabled{% endif %}' in retirement_textarea
    assert 'channel.report_schedule_count' in retire
    assert 'data-kaori-native-dialog' in retire
    assert 'hx-target="#notification-channels-workspace"' in retire
    assert 'Retired At' in drawer and 'channel.retirement_reason' in drawer
    assert 'channel.retired_by_user_id' in drawer
    assert 'credential_payload' not in retire and 'credential_payload' not in drawer
    assert 'data-dialog-target="notification-channel-retire-{{ channel.id }}"' in drawer


def test_channel_inventory_uses_compact_summary_and_shared_details_drawer() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    table = read('app/templates/components/table.html')
    shared_drawer = read('app/templates/components/side_drawer.html')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')

    assert 'table_block.inventory_block_header(' in inventory
    assert "table_registry.filter_form('notification_channels.index'" in inventory
    assert "table_registry.footer('notification_channels.index'" in inventory
    assert 'header_actions=channel_clear_action' in inventory
    assert 'loading_bar.render(loading_id, label=loading_label)' in table
    assert inventory.count('scope="col"') == 5
    assert 'colspan="5"' in inventory
    assert '>Last Delivery</th>' in inventory
    assert '>Actions</th>' in inventory
    assert 'Details' in inventory and 'View More' not in inventory
    assert 'openActionMenu' not in inventory
    assert 'actionMenuId' not in inventory
    assert 'x-teleport="body"' not in inventory
    assert 'detailChannel = {{ channel.id }}' in inventory
    assert 'detailChannel: null' in inventory
    row = inventory.split('<tbody class="{{ table_ui.body_classes() }}">', 1)[1].split('</tbody>', 1)[0]
    assert '<details' not in row and '<dialog' not in row
    assert row.count('aria-label="View details for {{ channel.name }}"') == 1
    assert 'View policy' not in row and 'Edit Channel' not in row
    assert 'table_ui.title_cell(channel.name' in row
    assert 'channel.event_type_labels|length' in row
    assert inventory.index('</table>') < inventory.index('_channel_details_drawer.html')
    assert inventory.index('_channel_details_drawer.html') < inventory.index(
        "table_registry.footer('notification_channels.index'"
    )

    assert 'side_drawer.render(' in drawer and 'side_drawer.section(' in drawer
    assert 'delegate_clicks=true' in drawer
    assert 'delegate_clicks=false' in shared_drawer
    assert '{% if not delegate_clicks %}@click.stop{% endif %}' in shared_drawer
    assert 'data-side-drawer-dialog' in shared_drawer
    assert 'detailChannel === ' in drawer
    assert 'for group in channel.event_type_groups' in drawer
    assert 'for event_label in group.events' in drawer
    assert 'channel.delivery_record_count' in drawer
    assert 'channel.report_schedule_count' in drawer
    assert 'channel.retirement_reason' in drawer
    assert 'channel.retired_by_user_id' in drawer
    assert 'Provider delivery does not prove human receipt.' in drawer
    assert 'channel.last_tested_at|user_datetime' in drawer
    assert 'channel.last_delivery_at|user_datetime' in drawer
    helper = read('app/integrations/delivery/notification_channels/service_helpers.py')
    assert "'event_type_groups': _channel_event_type_groups(event_type_labels)" in helper
    assert '_channel_view(channel, usage=usage_map.get(channel.id))' in helpers
    assert 'credential_payload' not in drawer
    assert "channel.lifecycle_state == 'active' and can_manage" in drawer
    assert "url_for('notification_channels.test', channel_id=channel.id)" in drawer
    assert "url_for('notification_channels.delete', channel_id=channel.id)" in inventory


def test_channel_actions_are_in_details_without_dropdown_or_table_clipping() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    side_drawer_js = read('app/static/js/side_drawer.js')

    assert 'View More' not in inventory
    assert 'openActionMenu' not in inventory and 'actionMenuId' not in inventory
    assert 'x-teleport="body"' not in inventory
    assert inventory.count('aria-label="View details for {{ channel.name }}"') == 1
    assert "side_drawer.section('Channel Actions'" in drawer
    assert drawer.index("'Delivery Evidence'") < drawer.index("'Channel Actions'") < drawer.index("'Delivery Policy'")
    assert "channel.lifecycle_state == 'active' and can_manage" in drawer
    assert "action_button.classes('soft', full=true)" in drawer
    assert "action_button.classes('warning', full=true)" in drawer
    assert "action_button.classes('locked-info', full=true)" in drawer
    assert "action_button.classes('critical', full=true)" in drawer
    assert (
        "document.querySelector('dialog[data-kaori-native-dialog][open], [data-destructive-confirmation-modal]:not(.hidden)')"
        in drawer
    )
    assert 'document.querySelector(' in side_drawer_js
    assert (
        "'dialog[data-kaori-native-dialog][open], [data-destructive-confirmation-modal]:not(.hidden)'" in side_drawer_js
    )
    assert 'this.trapFocus(event, this.dialog)' in side_drawer_js


def test_channel_action_buttons_follow_shared_kaori_semantic_variants() -> None:
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    shared = read('app/templates/components/action_button.html')

    actions = drawer.split("side_drawer.section('Channel Actions'", 1)[1].split(
        '{% endcall %}',
        1,
    )[0]

    # Preserve routine and destructive lifecycle actions as distinct two-column rows.
    assert actions.count('class="grid gap-2.5 sm:grid-cols-2"') == 2
    routine, lifecycle = actions.split('border-t border-outline-subtle pt-3', 1)
    assert 'Edit Channel' in routine and 'Test Delivery' in routine
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in routine
    assert 'Retire Channel' in lifecycle and 'Delete Locked' in lifecycle
    assert 'role="group"' in lifecycle and 'aria-label="Channel lifecycle actions"' in lifecycle
    assert 'border-t border-outline-subtle pt-3' in actions
    assert '>Lifecycle Actions</p>' not in actions
    assert actions.count("action_button.classes('soft', full=true)") == 2
    assert actions.count("action_button.classes('warning', full=true)") == 1
    assert actions.count("action_button.classes('locked-info', full=true)") == 1
    assert actions.count("action_button.classes('critical', full=true)") == 1

    # A locked deletion opens the dependency explanation; it is NOT a disabled submit.
    locked = actions.split('{% if channel.delete_blocked %}', 1)[1].split('{% else %}', 1)[0]
    assert 'type="button"' in locked
    assert 'data-kaori-dialog-open' in locked
    assert 'data-dialog-target="notification-channel-delete-blockers-{{ channel.id }}"' in locked
    assert 'aria-label="Locked: view deletion dependencies for {{ channel.name }}"' in locked
    assert 'disabled' not in locked and 'data-destructive-modal-open' not in locked
    delete = actions.split('{% else %}', 1)[1]
    assert 'data-destructive-modal-open' in delete

    for variant in ('soft', 'warning', 'locked-info'):
        assert f"variant == '{variant}'" in shared
    for token in (
        'h-10',
        'focus-visible:ring-2',
        'disabled:cursor-not-allowed',
        'bg-kaori-soft',
        'bg-status-warning-soft',
        'bg-status-disabled-soft',
    ):
        assert token in shared


def test_notification_channel_summary_actions_preserve_governance() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    deletion = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    retirement = read('app/templates/integrations/delivery/notification_channels/partials/_channel_retire_dialog.html')

    assert (
        "table_ui.title_cell(channel.name, channel.provider_label ~ ' · ' ~ channel.destination_label, channel.provider_icon)"
        in inventory
    )
    assert 'table_ui.action_grid_classes()' not in inventory
    assert 'aria-label="View details for {{ channel.name }}"' in inventory
    assert 'aria-label="View more actions for {{ channel.name }}"' not in inventory
    assert 'data-destructive-modal-open' in drawer
    assert 'data-dialog-target="notification-channel-retire-{{ channel.id }}"' in drawer
    assert 'data-dialog-target="notification-channel-delete-blockers-{{ channel.id }}"' in drawer
    assert "channel.test_status == 'success'" in drawer
    assert 'channel.last_delivery_label, channel.last_delivery_tone' in drawer
    assert 'Delivery history and report links remain.' in deletion
    assert 'Turn off Enabled in Edit to stop delivery.' in deletion
    assert 'Automatic delivery is already disabled.' in deletion
    assert 'zero records and zero report references' in deletion
    assert 'Preserve evidence.' in deletion
    assert 'data-kaori-native-dialog' in deletion
    assert 'aria-label="Retirement consequences"' in retirement
    assert 'Stops future channel delivery.' in retirement
    assert 'Moves this channel to Archived (read-only).' in retirement
    assert '{{ channel.delivery_record_count }}' in retirement
    retirement_textarea = retirement.split('<textarea', 1)[1].split('>', 1)[0]
    for attribute in ('name="retirement_reason"', 'minlength="8"', 'maxlength="500"'):
        assert attribute in retirement_textarea
    assert 'required' in retirement_textarea.split()
    assert '{% if channel.report_schedule_count %}disabled{% endif %}' in retirement_textarea
    assert 'channel.report_schedule_count' in retirement
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in retirement


def test_channel_summary_fits_responsive_layout_and_keeps_blocked_delete_visible() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    blockers = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    lifecycle = read('app/integrations/delivery/notification_channels/lifecycle.py')
    assert "table_ui.table_classes('w-full min-w-[860px] table-fixed lg:min-w-0')" in inventory
    assert inventory.count('scope="col"') == 5
    table_header = inventory.split('<thead', 1)[1].split('</thead>', 1)[0]
    widths = [int(value) for value in re.findall(r'w-\[(\d+)%\]', table_header)]
    assert widths == [30, 14, 23, 20, 13]
    assert sum(widths) == 100
    assert 'header_cell_classes(action=true)' in table_header
    assert 'aria-label="View details for {{ channel.name }}"' in inventory
    assert 'View More' not in inventory
    assert 'data-dialog-target="notification-channel-delete-blockers-{{ channel.id }}"' in drawer
    assert 'Delete Locked' in drawer
    assert 'data-kaori-native-dialog' in blockers
    assert 'channel.delivery_record_count' in blockers
    assert 'channel.report_schedule_count' in blockers
    assert 'for schedule_name in channel.report_schedule_names' in blockers
    assert 'Channel already disabled' in blockers
    assert 'data-kaori-dialog-close' in blockers
    assert 'credential_payload' not in blockers
    helper = read('app/integrations/delivery/notification_channels/service_helpers.py')
    assert "'report_schedule_names': list(usage.report_schedule_names)" in helper
    assert '_channel_view(channel, usage=usage_map.get(channel.id))' in helpers
    assert 'if usage.blocked:' in lifecycle
    assert 'raise NotificationChannelDeletionBlocked(usage)' in lifecycle
    assert 'data-destructive-modal-open' in drawer
    assert inventory.index('</table>') < inventory.index('_channel_details_drawer.html')
    assert "channel.lifecycle_state == 'retired'" in drawer


def test_channel_drawer_locked_action_explains_disabled_lifecycle() -> None:
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    dialog = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    lifecycle = read('app/integrations/delivery/notification_channels/lifecycle.py')
    assert 'data-dialog-target="notification-channel-delete-blockers-{{ channel.id }}"' in drawer
    assert 'aria-label="Locked: view deletion dependencies for {{ channel.name }}"' in drawer
    assert "action_button.classes('locked-info', full=true)" in drawer
    assert 'title="View deletion dependencies for {{ channel.name }}"' in drawer
    assert 'data-lucide="lock-keyhole"' in drawer
    assert "table_label.status_label('Locked', 'warning', icon='lock-keyhole')" in dialog
    assert 'Channel already disabled' in dialog
    assert 'Automatic delivery is already disabled.' in dialog
    assert 'hard delete stays locked' in dialog.lower()
    assert 'zero records and zero report references' in dialog
    assert 'for schedule_name in channel.report_schedule_names' in dialog
    assert 'credential_payload' not in dialog
    assert 'notification_channels.index' in dialog
    assert 'hx-target="#notification-channels-workspace"' in dialog
    assert 'data-kaori-native-dialog' in dialog
    assert dialog.count('data-kaori-dialog-close') == 2
    assert 'if usage.blocked:' in lifecycle
    assert 'raise NotificationChannelDeletionBlocked(usage)' in lifecycle


def test_channel_drawer_actions_preserve_csrf_htmx_and_native_confirmations() -> None:
    inventory = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    modal = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')
    index = read('app/templates/integrations/delivery/notification_channels/index.html')
    native = read('app/static/js/native_dialogs.js')
    shared_confirm = read('app/templates/components/destructive_confirmation_modal.html')
    confirm_js = read('app/static/js/destructive_confirmation_modal.js')
    routes = read('app/integrations/delivery/notification_channels/routes.py')

    assert 'hx-get="{{ url_for(' in drawer
    assert 'hx-push-url="false"' in drawer
    assert 'hx-target="#notification-channels-workspace"' in drawer
    assert 'hx-select="#notification-channels-workspace"' in drawer
    assert "target.id === 'notification-channels-workspace'" in native
    assert 'document.getElementById(target.id) || target' in native
    assert 'data-kaori-dialog-auto-open' in modal
    assert 'data-kaori-dialog-close' in modal
    assert 'hx-post="{{ url_for(\'notification_channels.test\', channel_id=channel.id) }}"' in drawer
    assert 'hx-post="{{ url_for(\'notification_channels.delete\', channel_id=channel.id) }}"' in inventory
    assert "hx-post=\"{{ url_for('notification_channels.update'" in modal
    assert 'hx-disabled-elt="button[type=\'submit\']"' in modal
    assert 'operation_feedback=load_operational_feedback()' in index
    assert 'components/operation_feedback_oob.html' in index
    assert 'js/destructive_confirmation_modal.js' in index
    assert 'data-destructive-modal-open' in drawer
    assert 'data-destructive-modal-id="notification-channel-delete-confirmation"' in drawer
    assert 'data-destructive-submit-button-id="notification-channel-delete-submit-{{ channel.id }}"' in drawer
    assert 'id="notification-channel-delete-submit-{{ channel.id }}"' in inventory
    assert 'destructive_confirmation_modal.render(' in inventory
    assert 'data-destructive-modal-confirm' in shared_confirm
    assert 'data-destructive-modal-close' in shared_confirm
    assert 'data-destructive-target-name' in shared_confirm
    assert 'submit?.click()' in confirm_js
    assert 'event.stopPropagation()' in confirm_js
    assert 'channel.delete_blocked' in drawer
    assert 'window.confirm(' not in drawer
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in drawer
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in inventory
    assert 'channel_return_fields()' in drawer and 'channel_return_fields()' in inventory
    assert 'aria-haspopup="dialog"' in drawer
    assert 'delete_channel(channel)' in routes
    assert 'NotificationChannelDeletionBlocked' in routes
    assert "event_type='integration.notification_channel.delete_blocked'" in routes
    assert "event_type='integration.notification_channel.deleted'" in routes
    assert 'result = test_channel(channel, base_url=base_url)' in routes
    assert 'def _channel_return_query()' in routes
    for key in ('channel_page', 'channel_per_page', 'channel_search', 'channel_provider', 'channel_state'):
        assert f'name="{key}"' in inventory
        assert key in routes


def test_review6_channel_registry_loading_follows_header_before_filters() -> None:
    source = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    registry = source.split('id="notification-channel-registry"', 1)[1]
    table_macro = read('app/templates/components/table.html')
    header = registry.index('table_block.inventory_block_header(')
    filters = registry.index("table_registry.filter_form('notification_channels.index'")
    table = registry.index('<table')
    footer = registry.index("table_registry.footer('notification_channels.index'")
    assert header < filters < table < footer
    assert 'loading_bar.render(loading_id, label=loading_label)' in table_macro
    assert "loading_bar.render('notification-channel-loading'" not in registry
    assert 'header_actions=channel_clear_action' in registry
    assert 'table_block.inventory_filter_bar_classes()' in registry


def test_review6_provider_utilities_match_header_action_geometry_with_soft_hover() -> None:
    source = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    primitive = read('app/templates/components/table_primitives.html')
    assert source.count("table_ui.action_classes(size='header')") == 2
    assert "action_button.classes('secondary')" not in source
    assert 'data-lucide="book-open"' in source
    assert 'data-lucide="settings-2"' in source
    assert "size == 'header' else 'min-h-8 px-2.5'" in primitive
    assert "'min-h-9 px-3'" in primitive
    assert 'hover:bg-kaori-soft' in primitive
    assert 'hover:bg-kaori-primary' not in primitive
    assert 'aria-label="Open {{ provider.label }} setup guide"' in source
    assert 'aria-label="Configure {{ provider.label }} notification channel"' in source


def test_review6_modal_has_context_metadata_and_single_native_provider_select() -> None:
    source = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')
    assert "metadata_label('Integrations', icon='plug')" in source
    assert "metadata_label('Channel Configuration', icon='settings-2')" in source
    assert "metadata_label('Delivery Providers', icon='network')" in source
    assert "payload.providers|length ~ ' Setup Guides'" in source
    assert 'Choose a Delivery Provider' not in source
    assert 'Scheduled Reports and non-alert events ignore this threshold.' not in source
    assert 'name="provider_key"' in source
    assert 'x-model="provider"' in source
    assert 'Select provider' in source
    assert 'Delivery Policy' in source
    assert 'payload.domain_options|length' in source
    assert 'payload.event_type_options|length' in source
    assert 'name="domains"' in source
    assert 'name="event_types"' in source
    assert 'name="enabled"' in source
    assert 'form_channel.domains if form_channel else []' in source
    assert 'form_channel.event_types if form_channel else []' in source
    assert 'form_channel.enabled' in source
    assert 'grid gap-3 sm:grid-cols-2 xl:grid-cols-3' in source
    assert '{% include provider_option.form_partial %}' in source
    assert 'name="csrf_token"' in source


def test_review6_provider_guide_summaries_keep_security_coverage_and_copy_density() -> None:
    import ast

    source = read('app/integrations/delivery/notification_channels/providers/__init__.py')
    module = ast.parse(source)
    found = {}
    for node in ast.walk(module):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Name) or node.func.id != 'NotificationProviderAdapter':
            continue
        values = {arg.arg: arg.value for arg in node.keywords}
        key = ast.literal_eval(values['key'])
        security = ast.literal_eval(values['security_note'])
        validation = ast.literal_eval(values['validation_note'])
        steps = ast.literal_eval(values['setup_steps'])
        found[key] = (security, validation, steps)
        assert 60 <= len(security) <= 115, key
        assert 60 <= len(validation) <= 120, key

    assert set(found) == {'discord', 'slack', 'ntfy', 'telegram', 'email', 'microsoft_teams'}
    assert 'mentions' in found['discord'][0]
    assert 'redirects' in found['discord'][0] and 'redirects' in found['slack'][0]
    assert 'no bypass' in found['ntfy'][0]
    assert 'NOTIFICATION_NTFY_ALLOWED_ORIGINS' in found['ntfy'][2][0]
    assert 'NOTIFICATION_NTFY_CA_BUNDLE' in ' '.join(found['ntfy'][2])
    assert 'topic' in found['telegram'][1]
    assert 'GitHub Actions' in ' '.join(found['telegram'][2])
    assert 'STARTTLS' in found['email'][0] and 'TLS/SMTPS' in found['email'][0]
    assert 'Anyone' in ' '.join(found['microsoft_teams'][2])
    for value in found.values():
        assert any(term in value[1] for term in ('read', 'recipient', 'receipt'))


def test_recent_delivery_preview_uses_canonical_icon_and_subtle_info_footer() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    overview = page.split("{% if active_tab == 'overview' %}", 1)[1].split("{% elif active_tab == 'channels' %}", 1)[0]
    preview = overview.split('aria-label="Recent committed delivery attempts"', 1)[1].split('{% else %}', 1)[0]
    footer = overview.split('Showing up to 5 committed records.', 1)[0].rsplit(
        '<div class="flex flex-wrap items-center justify-between', 1
    )[1]

    assert "table_ui.title_cell(delivery.event_label, delivery.channel_name, 'bell-ring')" in preview
    assert 'grid-cols-[minmax(0,1fr)_auto]' in preview
    assert 'delivery.created_at|user_datetime("Unknown time")' in preview
    assert "table_label.status_label(delivery.status_label, delivery.status_tone, size='compact')" in preview
    assert 'data-lucide="info"' in footer
    assert 'border-outline-subtle bg-surface-hover' in footer
    assert 'aria-hidden="true"' in footer
    assert 'Showing up to 5 committed records.' in overview
    assert '.limit(5)' in helpers
    assert "tab='delivery'" in overview
    assert 'hx-target="#notification-channels-workspace"' in overview
    assert 'Provider acceptance does not prove human receipt.' in overview
    assert 'whitespace-nowrap' not in preview


def test_notification_delivery_overview_guide_and_compact_ownership_preserve_authority() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    service = read('app/integrations/delivery/notification_channels/service.py')
    shared = read('app/templates/integrations/components/_workspace.html')
    Environment().parse(page)

    overview = page.split("{% if active_tab == 'overview' %}", 1)[1].split("{% elif active_tab == 'channels' %}", 1)[0]
    section = page.split('{% macro notification_section(', 1)[1].split('{%- endmacro %}', 1)[0]

    assert '{% import "components/info_tip.html" as info_tip %}' in page
    assert 'title_extra=none' in section
    assert 'title_extra=title_extra' in section
    assert (
        "title_extra=table_label.metadata_label(table_label.count_text(payload.summary.total, 'Active Channel')"
        in overview
    )
    assert "info_tip.render('notification-delivery-overview-guide'" not in overview
    assert overview.count("info_tip.render('notification-recent-delivery-guide'") == 1
    assert "table_label.count_text(payload.overview.recent|length, 'Record')" in overview
    assert overview.index('table_label.count_text(payload.overview.recent|length') < overview.index(
        '{{ recent_delivery_guide }}'
    )
    assert 'title_extra=recent_delivery_labels' in overview
    assert "variant='guide'" in overview
    assert "placement='right'" in overview
    assert 'title_extra' in shared
    assert 'Read committed notification delivery posture, not live provider health.' in overview
    assert 'Outcome totals cover all-time committed attempts' in overview
    assert 'provider acceptance, not confirmation' in overview
    assert 'Consumers own event meaning, destinations and delivery policy' in overview
    assert "('Ownership', payload.delivery_contract.ownership, 'waypoints')" in overview
    assert "'ownership': 'Consumers emit; KAORI delivers.'" in service
    assert len('Consumers emit; KAORI delivers.') <= 36
    assert "notification_section('Delivery Governance'" not in overview
    assert 'payload.delivery_contract.retry' in overview
    assert 'payload.delivery_contract.deduplication' in overview


def test_channel_registry_guide_and_primary_action_follow_shared_kaori_contract() -> None:
    source = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    modal = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')
    shared = read('app/templates/components/action_button.html')
    Environment().parse(source)
    header = source.split('<header', 1)[1].split('</header>', 1)[0]

    assert '{% import "components/action_button.html" as action_button %}' in source
    assert "info_tip.render('notification-channel-registry-guide'" not in header
    assert "table_label.count_text(payload.providers|length, 'Provider')" in header
    assert '>Channel Registry</h2>' in header
    inventory_guide = source.split("'notification-channel-inventory-guide'", 1)[1].split("variant='guide'", 1)[0]
    assert 'guide=info_tip.render(' in source
    assert 'result_count=payload.channel_pagination.total_items' in source
    assert "placement='right'" in inventory_guide
    assert 'configured totals count saved channel instances' in inventory_guide
    assert 'Test Delivery' in inventory_guide
    assert 'table_label.status_label(payload.posture.label, payload.posture.tone' in header
    assert "action_button.classes('primary')" in header
    assert 'data-dialog-target="notification-channel-config-dialog"' in header
    assert '@click="provider = ' in header
    assert 'Setup Guide' not in header
    assert 'data-dialog-target="notification-channel-guide-dialog"' not in header
    assert 'inline-flex h-10' in shared
    assert 'hover:bg-kaori-primary-hover active:bg-kaori-primary-dark' in shared
    assert 'aria-label="Open {{ provider.label }} setup guide"' in source
    assert 'data-dialog-target="notification-channel-guide-dialog"' in source
    assert 'id="notification-channel-guide-dialog"' in modal
    assert "table_label.metadata_label('Guided Setup', icon='book-open-check')" in modal


def test_delivery_statistics_and_guide_retain_delivery_truth() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    shared = read('app/templates/components/operational_section_card.html')
    Environment().parse(page)
    delivery = page.split("{% elif active_tab == 'delivery' %}", 1)[1]

    assert delivery.count("info_tip.render('notification-delivery-records-guide'") == 1
    assert "variant='guide'" in delivery
    assert "placement='right'" in delivery
    assert "header_badge=table_label.metadata_label('Committed Records', icon='database')" in delivery
    assert (
        delivery.index('id="notification-delivery-registry"')
        < delivery.index('{% call operational_section_card.render(')
        < delivery.index("section_intro.render('Delivery Journal'")
        < delivery.index('table_block.inventory_block_header(')
    )
    assert '{% if header_badge %}{{ header_badge }}{% endif %}' in shared
    assert 'not receipt or readership by a person.' in delivery
    assert 'Activity Audit records governed actions separately' in delivery
    assert 'notification delivery alone does not create an audit event.' in delivery
    assert 'Hot delivery records and verified Data Lifecycle archive bundles' in delivery
    assert 'all matching retained journal records, not individual transport attempts' in delivery


def test_channel_details_drawer_uses_compact_inspection_without_nested_outcome_cards() -> None:
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    shared = read('app/templates/components/side_drawer.html')
    Environment().parse(drawer)

    assert 'data-kaori-channel-details-layout' in drawer
    assert 'flex min-h-full flex-col gap-3' in drawer
    assert drawer.count('side_drawer.section(') == 5
    assert "badge=table_label.status_label(channel.status, channel.tone, size='compact')" in drawer

    evidence = drawer.split("side_drawer.section('Delivery Evidence'", 1)[1].split('{% endcall %}', 1)[0]
    assert 'grid grid-cols-2 divide-x divide-outline-subtle' in evidence
    assert 'rounded-lg border border-outline-subtle bg-surface-hover p-3' not in evidence
    assert 'Last Test' in evidence and 'Last Delivery' in evidence
    assert 'channel.last_tested_at|user_datetime' in evidence
    assert 'channel.last_delivery_at|user_datetime' in evidence
    assert 'Provider delivery does not prove human receipt.' in evidence
    assert 'data-lucide="info"' in evidence

    policy = drawer.split("side_drawer.section('Delivery Policy'", 1)[1].split('{% endcall %}', 1)[0]
    assert "side_drawer.context_fact('Minimum Severity'" in policy
    assert "side_drawer.context_fact('Routing Domains'" in policy
    assert 'for group in channel.event_type_groups' in policy
    assert 'for event_label in group.events' in policy
    assert 'data-kaori-channel-event-groups' in policy
    assert 'data-kaori-channel-event-group' in policy
    assert '<details class="group"' in policy
    assert '<summary class="flex cursor-pointer list-none' in policy
    assert 'group-open:rotate-180' in policy
    assert 'group.events|length' in policy
    assert 'data-lucide="chevron-down"' in policy
    assert 'Expand a group to inspect allowed events.' in policy
    assert '<details open' not in policy
    assert 'aria-label="{{ group.label }} allowed events"' in policy
    assert 'border-l-2 border-brand-outline pl-3' not in policy
    assert 'bg-surface-hover p-3' not in policy

    lifecycle = drawer.split("side_drawer.section('Lifecycle & Governance'", 1)[1].split('{% endcall %}', 1)[0]
    assert "side_drawer.metric('Committed Deliveries'" in lifecycle
    assert "side_drawer.metric('Report References'" in lifecycle
    assert "variant='plain'" in lifecycle
    assert 'Retirement Record' in lifecycle
    assert 'channel.retired_at|user_datetime' in lifecycle
    assert 'channel.retired_by_user_id' in lifecycle
    assert 'channel.retirement_reason' in lifecycle
    assert "table_label.status_label('Archived'" not in lifecycle
    assert 'data-kaori-channel-archived-boundary' in drawer
    assert 'Archived channels are read-only; committed evidence remains available.' in drawer
    assert 'mt-auto flex items-center gap-2 border-t' in drawer
    assert 'channel.report_schedule_names' in lifecycle

    assert "channel.lifecycle_state == 'active' and can_manage" in drawer
    assert drawer.index("'Delivery Evidence'") < drawer.index("'Channel Actions'") < drawer.index("'Delivery Policy'")
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in drawer
    assert 'data-destructive-modal-open' in drawer
    assert 'data-dialog-target="notification-channel-retire-{{ channel.id }}"' in drawer
    assert 'delegate_clicks=true' in drawer
    assert 'x-data="kaoriSideDrawer"' in shared
    assert 'credential_payload' not in drawer


def test_channel_event_disclosures_preserve_nested_inspection_and_action_security() -> None:
    drawer = read('app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html')
    policy = drawer.split("side_drawer.section('Delivery Policy'", 1)[1].split('{% endcall %}', 1)[0]
    active = drawer.split("{% if channel.lifecycle_state == 'active' and can_manage %}", 1)[1].split(
        '{% endcall %}', 1
    )[0]
    Environment().parse(drawer)
    assert 'data-kaori-channel-event-groups' in policy
    assert policy.count('<details class="group"') == 1
    assert policy.count('<summary class=') == 1
    assert '<details open' not in policy
    assert 'group.events|length' in policy
    assert '{% for event_label in group.events %}' in policy
    assert 'aria-label="{{ group.label }} allowed events"' in policy
    assert 'No allowed events.' in policy
    assert "channel.event_type_labels|length ~ ' Allowed Uses'" in drawer
    assert 'data-destructive-modal-open' in drawer
    assert 'data-kaori-dialog-open' in drawer
    assert 'name="csrf_token" value="{{ csrf_token() }}"' in active
    assert 'channel.retirement_reason' in drawer
    assert 'data-kaori-channel-archived-boundary' in drawer


def test_notification_snapshot_verifier_accepts_shared_recent_delivery_title_cell() -> None:
    verifier = read('scripts/verify_notification_channels.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    shared = read('app/templates/components/table_primitives.html')
    assert "table_ui.title_cell(delivery.event_label, delivery.channel_name, 'bell-ring')" in page
    assert "table_ui.title_cell(delivery.event_label, delivery.channel_name, 'bell-ring')" in verifier
    assert "read('app/templates/components/table_primitives.html')" in verifier
    assert 'title="{{ name }}"' in shared
    assert 'title="{{ supporting_text }}"' in shared
    assert 'title="{{ delivery.event_label }}"' not in verifier
    assert 'title="{{ delivery.channel_name }}"' not in verifier
    assert "'unified notification snapshot outside-card section intro'" in verifier


def test_notification_workspaces_use_posture_metadata_and_results_before_guides() -> None:
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    channels = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    overview = page.split("{% if active_tab == 'overview' %}", 1)[1].split(
        "{% elif active_tab == 'channels' %}",
        1,
    )[0]
    delivery = page.split("{% elif active_tab == 'delivery' %}", 1)[1]

    for source in (page, channels):
        Environment().parse(source)

    assert "table_label.count_text(payload.summary.total, 'Active Channel')" in overview
    assert "table_label.count_text(payload.providers|length, 'Provider')" in channels
    assert "table_label.metadata_label('Committed Records', icon='database')" in delivery
    assert 'notification-delivery-overview-guide' not in overview
    assert 'notification-channel-registry-guide' not in channels
    assert 'notification-delivery-evidence-boundary-guide' not in delivery
    assert 'notification-recent-delivery-guide' in overview
    assert "table_label.count_text(payload.overview.recent|length, 'Record')" in overview
    assert overview.index('table_label.count_text(payload.overview.recent|length') < overview.index(
        '{{ recent_delivery_guide }}'
    )
    assert 'guide=info_tip.render(' in channels
    assert 'result_count=payload.channel_pagination.total_items' in channels
    assert "'Archived Channels' if payload.channel_lifecycle == 'retired' else 'Channel Inventory'" in channels
    assert 'guide=info_tip.render(' in delivery
    assert 'result_count=payload.delivery_pagination.total_items' in delivery
    assert 'notification-delivery-records-guide' in delivery
    assert 'notification-channel-guide-dialog' in channels
    assert overview.count("variant='guide'") == 1
    assert channels.count("variant='guide'") == 1
    assert delivery.count("variant='guide'") == 1


def test_delivery_statistics_share_filtered_read_scope_and_htmx_registry() -> None:
    service = read('app/integrations/delivery/notification_channels/service.py')
    helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    page = read('app/templates/integrations/delivery/notification_channels/index.html')
    delivery = page.split("{% elif active_tab == 'delivery' %}", 1)[1]
    aggregate = helpers.split('def _delivery_statistics(', 1)[1].split('def _delivery_registry_page(', 1)[0]

    assert "include_delivery_statistics=active_tab == 'delivery'" in routes
    assert "'delivery_statistics': delivery_statistics" in service
    assert (service + helpers).count('_filter_delivery_query(') == 3
    assert 'if include_delivery_statistics' in service
    assert 'NotificationDelivery.attempt_count > 1' in aggregate
    assert "NotificationChannel.lifecycle_state == 'active'" in aggregate
    assert 'func.distinct(' in aggregate
    assert 'round(sent * 100 / resolved, 1) if resolved else None' in aggregate
    assert '.limit(' not in aggregate and '.offset(' not in aggregate
    assert '.all(' not in aggregate
    assert delivery.count('id="notification-delivery-registry"') == 1
    for label, key in (
        ('Total Deliveries', 'total'),
        ('Delivered', 'sent'),
        ('Failed', 'failed'),
        ('Success Rate', 'success_rate'),
        ('Queued', 'queued'),
        ('Skipped', 'skipped'),
        ('Retried', 'retried'),
        ('Active Providers', 'active_providers'),
    ):
        assert f"'{label}'" in delivery
        assert f'statistics.{key}' in delivery
    assert "if statistics.success_rate is not none else '—'" in delivery
    statistics_card = delivery.split('{% call operational_section_card.render(', 1)[1].split('{% endcall %}', 1)[0]
    assert 'Filtered hot records' not in statistics_card
    assert 'All retained hot records' not in statistics_card
    assert 'All pages' not in statistics_card
    assert 'not receipt or readership by a person.' not in statistics_card
    guide = delivery.split("info_tip.render('notification-delivery-records-guide'", 1)[1].split("variant='guide'", 1)[0]
    assert 'not receipt or readership by a person.' in guide
    assert 'across all pages' in guide
    assert 'result_count=payload.delivery_pagination.total_items' in delivery
    assert delivery.count("'notification-delivery-registry'") == 3


def test_channel_lifecycle_indicators_use_unfiltered_posture_and_read_only_boundary() -> None:
    source = read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html')
    start = source.index('{% set channel_lifecycle_tabs =')
    end = source.index('{% set channel_clear_action', start)
    environment = Environment(autoescape=True)
    environment.globals['framed_tabs'] = environment.from_string(
        read('app/templates/components/framed_workspace_tabs.html')
    ).module
    environment.globals['url_for'] = lambda _endpoint, **kwargs: '/' + kwargs['channel_lifecycle']
    template = environment.from_string(source[start:end])
    for posture in (
        'Operational',
        'Ready',
        'Degraded',
        'Validation Failed',
        'Validation Required',
        'Disabled',
        'Not Configured',
    ):
        for lifecycle in ('active', 'retired'):
            html = template.render(
                payload={
                    'posture': {'label': posture},
                    'channel_lifecycle': lifecycle,
                    'channel_pagination': {'per_page': 5},
                }
            )
            active = html.split('id="notification-channel-lifecycle-active-nav-badge"', 1)[1].split('</span>', 1)[0]
            archived = html.split('id="notification-channel-lifecycle-retired-nav-badge"', 1)[1].split('</span>', 1)[0]
            assert f'>{posture}' in active
            assert '>Read-only' in archived
            selected = active if lifecycle == 'active' else archived
            unselected = archived if lifecycle == 'active' else active
            assert 'bg-kaori-soft' in selected
            assert 'bg-surface-card text-content-muted' in unselected
            assert html.count('aria-current="page"') == 1
            assert 'hx-target="#notification-channel-registry"' in html
            assert 'hx-select="#notification-channel-registry"' in html
