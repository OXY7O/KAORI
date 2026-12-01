#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def main() -> int:
    errors: list[str] = []
    routes = read('app/integrations/delivery/notification_channels/routes.py')
    service = read('app/integrations/delivery/notification_channels/service.py')
    service_helpers = read('app/integrations/delivery/notification_channels/service_helpers.py')
    lifecycle = read('app/integrations/delivery/notification_channels/lifecycle.py')
    catalog = read('app/integrations/delivery/notification_channels/catalog.py')
    definition = read('app/definitions/catalogs/platform_operations/notifications/outbound_delivery.yaml')
    model = read('app/models/notification_channel.py')
    forms = read('app/integrations/delivery/notification_channels/forms.py')
    providers = read('app/integrations/delivery/notification_channels/providers/__init__.py')
    template = '\n'.join(
        (
            read('app/templates/integrations/delivery/notification_channels/index.html'),
            read('app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html'),
            read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html'),
        )
    )
    channels_template = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channels_workspace.html'
    )
    channel_modals = read('app/templates/integrations/delivery/notification_channels/partials/_channel_modals.html')
    channel_retire = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_retire_dialog.html'
    )
    channel_details_drawer = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_details_drawer.html'
    )
    shared_side_drawer_js = read('app/static/js/side_drawer.js')
    shared_side_drawer = read('app/templates/components/side_drawer.html')
    shared_action_button = read('app/templates/components/action_button.html')
    shared_title_cell = (
        read('app/templates/components/table_primitives.html')
        .split('{% macro title_cell(', 1)[1]
        .split('{%- endmacro %}', 1)[0]
    )
    read('app/templates/integrations/delivery/notification_channels/partials/_channel_policy_dialog.html')
    channel_delete_blockers_dialog = read(
        'app/templates/integrations/delivery/notification_channels/partials/_channel_deletion_blockers_dialog.html'
    )
    native_dialogs = read('app/static/js/native_dialogs.js')
    confirmation = read('app/templates/components/destructive_confirmation_modal.html')
    confirmation_script = read('app/static/js/destructive_confirmation_modal.js')
    integration_nav = read('app/templates/components/navigation/integrations_menu.html')
    intelligence_nav = read('app/templates/components/navigation/intelligence_menu.html')
    report_notifications = read('app/reports/notifications.py')
    report_model = read('app/models/report.py')
    delivery_scope = service.partition('def _filter_delivery_query(')[2].partition('def _delivery_statistics(')[0]
    delivery_registry = service.partition('def _delivery_registry_page(')[2]
    delivery_registry = delivery_registry.partition('\ndef _report_id_for_delivery(')[0]
    delivery_template = read('app/templates/integrations/delivery/notification_channels/index.html')
    journal_order = 'query = query.order_by(NotificationDelivery.created_at.desc(), NotificationDelivery.id.desc())'
    retirement_reason_field = channel_retire.partition('name="retirement_reason"')[2].partition('</textarea>')[0]

    checks = {
        'route ownership': "url_prefix='/integrations/notification-channels'" in routes,
        'integration permission': routes.count("@permission_required('integrations.manage')") >= 5,
        'integration template': 'integrations/delivery/notification_channels/index.html' in routes,
        'integration navigation': 'notification_channels.index' in integration_nav,
        'removed from intelligence navigation': 'notification_channels.index' not in intelligence_nav,
        'encrypted credential': 'EncryptedText()' in model,
        'no implicit provider default': "default='telegram'" not in model
        and "existing.provider_key if existing else ''" in forms,
        'source-controlled event policy': "expected_kind='notification_delivery_contract'" in catalog
        and 'report.generated:' in definition
        and 'alert_intelligence.active_alert:' in definition
        and 'automation.decision_approved:' in definition
        and 'automation.decision_rejected:' in definition
        and '_SUPPORTED_EVENT_TYPES' not in forms,
        'catalog-driven severity scope': 'event_severity_scoped(event_type)' in service
        and 'severity_scoped: true' in definition,
        'provider-owned form contract': 'form_partial: str' in providers
        and 'form_parser: ProviderFormParser' in providers
        and 'form_validator: ProviderFormValidator' in providers
        and 'adapter.form_parser(form, existing)' in forms,
        'channel event persistence': 'channel.event_types = list(data.event_types)' in service,
        'generic event dispatcher': 'def dispatch_notification_event(' in service
        and 'def dispatch_matching_notification_event(' in service,
        'report consumer': "REPORT_NOTIFICATION_EVENT = 'report.generated'" in report_notifications,
        'report selects channel identity': 'notification_channel_ids' in report_model
        and 'notification_channels:' not in report_model,
        'telegram provider': "'telegram'" in providers,
        'email provider': "'email'" in providers,
        'teams provider': "'microsoft_teams'" in providers,
        'canonical workspace tabs': "_WORKSPACE_TABS = {'overview', 'channels', 'delivery'}" in routes
        and "('overview', 'Overview', 'layout-dashboard'" in template
        and "('channels', 'Channels', 'send'" in template
        and "('delivery', 'Delivery Activity', 'history'" in template,
        'integrated notification navigation': 'components/workspace_tabs.html' in delivery_template
        and 'workspace_tabs.render_navigation' in delivery_template
        and 'framed_workspace_tabs' not in delivery_template
        and delivery_template.index('page_hero.shell_classes(navigation=true)')
        < delivery_template.index('page_hero.navigation_footer()')
        < delivery_template.index('workspace_tabs.render_navigation')
        < delivery_template.index('</section>', delivery_template.index('page_hero.navigation_footer()'))
        and 'page_hero.navigation_body_classes()' in delivery_template
        and 'hero=true' in delivery_template
        and "hx_target='#notification-channels-workspace'" in delivery_template
        and "hx_select='#notification-channels-workspace'" in delivery_template
        and delivery_template.count('section_intro.render(') == 3
        and "('overview', 'Overview', 'layout-dashboard', none," in delivery_template
        and "('channels', 'Channels', 'send', none," in delivery_template
        and "('delivery', 'Delivery Activity', 'history', none," in delivery_template
        and 'Notification Delivery Overview' not in delivery_template
        and 'Channel Configuration & Registry' not in delivery_template
        and 'Committed Delivery Evidence' not in delivery_template,
        'notification tabs macro namespace': '{% import "components/workspace_tabs.html" as workspace_tabs %}'
        in delivery_template
        and '{% set workspace_tabs =' not in delivery_template
        and '{% set notification_tab_items = [' in delivery_template
        and 'workspace_tabs.render_navigation(notification_tab_items,' in delivery_template,
        'delivery journal loading order': 'table_block.inventory_block_header(' in delivery_template
        and delivery_template.index('table_block.inventory_block_header(')
        < delivery_template.index("table_registry.filter_form('notification_channels.index'")
        and 'result_count=payload.delivery_pagination.total_items' in delivery_template,
        'canonical delivery journal filters': 'delivery_filters_active' in service
        and 'name="delivery_provider"' in delivery_template
        and 'name="delivery_domain"' in delivery_template
        and 'name="delivery_severity"' in delivery_template
        and 'name="delivery_status"' in delivery_template
        and 'NotificationDelivery.channel.has(NotificationChannel.provider_key == provider)' in service
        and 'NotificationDelivery.domain == domain' in service
        and 'NotificationDelivery.severity == severity' in service
        and 'NotificationDelivery.status == status' in service
        and 'result_count=payload.delivery_pagination.total_items' in delivery_template
        and "section_intro.render('Delivery Contract & Ownership'" in delivery_template
        and 'section_intro.render(' in channels_template
        and "'Archived Channels' if payload.channel_lifecycle == 'retired' else 'Configured Channels'"
        in channels_template,
        'notification guidance and canonical table': 'info_tip.render(' in template
        and 'Channel Inventory Guidance' in template
        and 'grid gap-4 lg:grid-cols-3' not in template
        and 'operational_section_card.render(' in delivery_template
        and "'Delivery Statistics'" in delivery_template
        and 'integration_ui.interpretation_panel(' not in delivery_template
        and 'header_actions=channel_clear_action' in template
        and 'header_actions=delivery_clear_action' in delivery_template
        and 'guide=info_tip.render(' in template
        and 'table_block.inventory_block_header(' in template
        and 'table_block.inventory_filter_bar_classes()' in template
        and 'table_block.inventory_filter_bar_classes()' in delivery_template
        and "table_ui.action_classes() ~ ' ml-auto'" not in delivery_template
        and "variant='guide'" in template
        and delivery_template.index('operational_section_card.render(')
        < delivery_template.index("section_intro.render('Delivery Journal'")
        < delivery_template.index('table_block.inventory_block_header(')
        and 'table_block.inventory_block_header(' in delivery_template
        and 'lead=false' in delivery_template
        and 'not receipt or readership by a person.' in delivery_template
        and 'notification delivery alone does not create an audit event.' in delivery_template,
        'confirmed HTMX channel actions': 'data-destructive-modal-open' in channel_details_drawer
        and "side_drawer.section('Channel Actions'" in channel_details_drawer
        and 'data-kaori-dialog-open' in channel_details_drawer
        and channels_template.index('</table>')
        < channels_template.index('id="notification-channel-delete-submit-{{ channel.id }}"')
        and 'hx-post="{{ url_for(' in channel_details_drawer
        and 'destructive_confirmation_modal.render(' in template
        and 'data-destructive-submit-button-id=' in channel_details_drawer
        and 'data-destructive-modal-confirm' in confirmation
        and 'submit?.click()' in confirmation_script
        and 'event.stopPropagation()' in confirmation_script
        and 'hx-target="#notification-channels-workspace"' in template
        and 'hx-select="#notification-channels-workspace"' in template
        and 'hx-get="{{ url_for(' in template
        and 'hx-post="{{ url_for(' in channel_modals
        and "target.id === 'notification-channels-workspace'" in native_dialogs
        and 'operation_feedback=load_operational_feedback()' in delivery_template
        and 'components/operation_feedback_oob.html' in delivery_template
        and 'def _channel_return_query()' in routes
        and 'delete_channel(channel)' in routes,
        'delivery journal surface': 'query = NotificationDelivery.query' in delivery_registry
        and 'query = query.filter(NotificationDelivery.event_key == event_key)' in delivery_scope
        and '_filter_delivery_query(' in delivery_registry
        and journal_order in delivery_registry
        and 'rows, pagination = paginate_query(query, page=page, per_page=per_page)' in delivery_registry
        and 'delivery_rows, delivery_window = _delivery_registry_page(' in service
        and "'delivery_pagination': delivery_window" in service
        and 'payload.delivery_pagination' in delivery_template
        and 'No Notification Deliveries Recorded' in delivery_template,
        'filtered delivery statistics': "include_delivery_statistics=active_tab == 'delivery'" in routes
        and service.count('_filter_delivery_query(') == 3
        and 'NotificationDelivery.attempt_count > 1' in service
        and 'round(sent * 100 / resolved, 1) if resolved else None' in service
        and delivery_template.count('id="notification-delivery-registry"') == 1
        and delivery_template.index('id="notification-delivery-registry"')
        < delivery_template.index('operational_section_card.render(')
        and 'All retained hot records' not in delivery_template
        and 'Filtered hot records' not in delivery_template
        and 'across all pages' in delivery_template,
        'desktop-fit Channel Inventory and deletion guidance': "table_ui.table_classes('w-full min-w-[860px] table-fixed lg:min-w-0')"
        in channels_template
        and "channel.lifecycle_state == 'active' and can_manage" in channels_template
        and 'Locked' in channel_details_drawer
        and 'channel.delete_blocked' in channel_details_drawer,
        'balanced Channel Inventory width allocation': 'w-[30%]">Channel</th>' in channels_template
        and 'w-[14%]">Readiness</th>' in channels_template
        and 'w-[23%]">Routing</th>' in channels_template
        and 'w-[20%]">Last Delivery</th>' in channels_template
        and 'w-[13%]">Actions</th>' in channels_template
        and "table_ui.table_classes('w-full min-w-[860px] table-fixed lg:min-w-0')" in channels_template
        and 'aria-label="View details for {{ channel.name }}"' in channels_template
        and 'View More' not in channels_template,
        'compact native policy-dialog registry': channels_template.count('scope="col"') == 5
        and 'colspan="5"' in channels_template
        and 'View policy' not in channels_template
        and 'aria-label="View details for {{ channel.name }}"' in channels_template
        and 'detailChannel = {{ channel.id }}' in channels_template
        and '_channel_details_drawer.html' in channels_template
        and '_channel_actions_dialog.html' not in channels_template
        and 'channel.event_type_labels|length' in channels_template
        and 'channel.last_delivery_at|user_datetime' in channels_template
        and 'def _channel_event_type_groups(' in service_helpers
        and "'event_type_groups': _channel_event_type_groups(event_type_labels)" in service_helpers
        and 'from app.integrations.delivery.notification_channels.service_helpers import (' in service
        and '_channel_view,' in service,
        'policy dialog native and secret-safe': 'side_drawer.render(' in channel_details_drawer
        and 'data-side-drawer-dialog' in shared_side_drawer
        and 'channel.event_type_groups' in channel_details_drawer
        and 'for event_label in group.events' in channel_details_drawer
        and 'channel.delivery_record_count' in channel_details_drawer
        and 'channel.report_schedule_count' in channel_details_drawer
        and 'channel.last_tested_at|user_datetime' in channel_details_drawer
        and 'channel.last_delivery_at|user_datetime' in channel_details_drawer
        and 'credential_payload' not in channel_details_drawer,
        'balanced policy and discoverable deletion': "table_ui.table_classes('w-full min-w-[860px] table-fixed lg:min-w-0')"
        in channels_template
        and 'data-dialog-target="notification-channel-delete-blockers-{{ channel.id }}"' in channel_details_drawer
        and 'Locked' in channel_details_drawer
        and 'data-kaori-native-dialog' in channel_delete_blockers_dialog
        and 'for schedule_name in channel.report_schedule_names' in channel_delete_blockers_dialog
        and "'report_schedule_names': list(usage.report_schedule_names)" in service_helpers
        and 'raise NotificationChannelDeletionBlocked(usage)' in lifecycle
        and 'data-destructive-modal-open' in channel_details_drawer,
        'locked deletion lifecycle clarity': 'aria-label="Locked: view deletion dependencies for {{ channel.name }}"'
        in channel_details_drawer
        and 'Delete Locked' in channel_details_drawer
        and 'Channel already disabled' in channel_delete_blockers_dialog
        and 'zero records and zero report references' in channel_delete_blockers_dialog
        and "table_label.status_label('Locked', 'warning'" in channel_delete_blockers_dialog
        and 'Automatic delivery is already disabled.' in channel_delete_blockers_dialog
        and 'raise NotificationChannelDeletionBlocked(usage)' in lifecycle,
        'retired channel lifecycle UI': 'framed_tabs.render_navigation(' in channels_template
        and "aria_label='Channel lifecycle views'" in channels_template
        and "hx_target='#notification-channel-registry'" in channels_template
        and "hx_select='#notification-channel-registry'" in channels_template
        and 'hx-indicator="#notification-channel-loading"' in channels_template
        and 'data-kaori-tab-variant="framed-workspace-v2-server"'
        in read('app/templates/components/framed_workspace_tabs.html')
        and "'channel_lifecycle': payload.channel_lifecycle" in channels_template
        and "channel.lifecycle_state == 'active' and can_manage" in channels_template
        and bool(retirement_reason_field)
        and all(token in retirement_reason_field for token in ('required', 'minlength="8"', 'maxlength="500"'))
        and 'channel.report_schedule_count' in channel_retire
        and 'notification_channels.retire' in channel_retire
        and 'NotificationChannel.query.filter_by(lifecycle_state=lifecycle)' in service
        and "'channel_lifecycle': normalized_lifecycle" in service
        and "channel.lifecycle_state == 'retired'" in channel_details_drawer
        and 'channel.retirement_reason' in channel_details_drawer,
        'compact notification lifecycle copy and row anatomy': 'table_ui.title_cell(channel.name' in channels_template
        and 'aria-label="View details for {{ channel.name }}"' in channels_template
        and 'side_drawer.render(' in channel_details_drawer
        and 'data-kaori-dialog-open' in channel_details_drawer
        and "channel.test_status == 'success'" in channel_details_drawer
        and 'Turn off Enabled in Edit to stop delivery.' in channel_delete_blockers_dialog
        and 'zero records and zero report references' in channel_delete_blockers_dialog
        and 'Preserve evidence.' in channel_delete_blockers_dialog
        and 'aria-label="Retirement consequences"' in channel_retire
        and 'Moves this channel to Archived (read-only).' in channel_retire
        and 'Stops future channel delivery.' in channel_retire,
        'summary inspect act channel UX': channels_template.count('scope="col"') == 5
        and 'Details' in channels_template
        and 'View More' not in channels_template
        and "side_drawer.section('Channel Actions'" in channel_details_drawer
        and 'openActionMenu' not in channels_template
        and 'name="csrf_token" value="{{ csrf_token() }}"' in channel_details_drawer
        and 'hx-target="#notification-channels-workspace"' in channel_details_drawer
        and 'detailChannel === ' in channel_details_drawer
        and "channel.lifecycle_state == 'active' and can_manage" in channels_template,
        'delegated dialog ownership within Details': 'delegate_clicks=true' in channel_details_drawer
        and 'delegate_clicks=false' in shared_side_drawer
        and '{% if not delegate_clicks %}@click.stop{% endif %}' in shared_side_drawer
        and 'data-kaori-dialog-open' in channel_details_drawer
        and 'data-destructive-modal-open' in channel_details_drawer,
        'semantically styled drawer actions without lifecycle subheading': "side_drawer.section('Channel Actions'"
        in channel_details_drawer
        and channel_details_drawer.count("action_button.classes('soft', full=true)") == 2
        and "action_button.classes('warning', full=true)" in channel_details_drawer
        and "action_button.classes('locked-info', full=true)" in channel_details_drawer
        and "action_button.classes('critical', full=true)" in channel_details_drawer
        and '>Lifecycle Actions</p>' not in channel_details_drawer
        and 'aria-label="Channel lifecycle actions"' in channel_details_drawer
        and 'title="View deletion dependencies for {{ channel.name }}"' in channel_details_drawer
        and "variant == 'soft'" in shared_action_button
        and "variant == 'warning'" in shared_action_button
        and "variant == 'locked-info'" in shared_action_button
        and 'bg-status-disabled-soft' in shared_action_button
        and 'bg-status-warning-soft' in shared_action_button
        and 'bg-kaori-soft' in shared_action_button,
        'Details replaces View More': 'View More' not in channels_template
        and 'openActionMenu' not in channels_template
        and 'actionMenuId' not in channels_template
        and 'x-teleport="body"' not in channels_template
        and 'aria-label="View details for {{ channel.name }}"' in channels_template
        and "side_drawer.section('Channel Actions'" in channel_details_drawer
        and 'data-kaori-dialog-open' in channel_details_drawer
        and 'data-destructive-modal-open' in channel_details_drawer
        and 'document.querySelector(' in shared_side_drawer_js
        and 'dialog[data-kaori-native-dialog][open], [data-destructive-confirmation-modal]:not(.hidden)'
        in shared_side_drawer_js,
        'notification delivery hot/archive ownership': 'Review hot committed attempts and retry evidence.'
        in delivery_template
        and 'archive history is artifact-level.' in delivery_template
        and "current_user.has_permission('platform_operations.view_data_lifecycle')" in delivery_template
        and "url_for('platform_operations.data_lifecycle.index', tab='policies', domain='notification_delivery')"
        in delivery_template
        and 'aria-label="Open Notification Delivery retention policy in Data Lifecycle"' in delivery_template
        and 'header_actions=delivery_clear_action' in delivery_template
        and "table_registry.filter_form('notification_channels.index'" in delivery_template
        and "table_registry.footer('notification_channels.index'" in delivery_template,
        'committed notification overview': "'Delivery Overview'," in template
        and "'Channel Readiness'," in template
        and "'Delivery Outcomes'," in template
        and "'Recent Delivery'," in template
        and 'payload.overview.delivery_total' in template
        and 'payload.overview.outcomes[key]' in template
        and 'payload.overview.recent' in template
        and 'No Delivery Records Yet' in template
        and "NotificationChannel.query.filter_by(lifecycle_state='retired').count()" in service
        and 'db.session.query(NotificationDelivery.status, func.count(NotificationDelivery.id))' in service
        and "'overview': notification_overview_metrics() if include_overview else None" in service
        and "include_overview=active_tab == 'overview'" in routes,
        'unified notification snapshot outside-card section intro': "section_intro.render('Operational Snapshot',"
        in template
        and 'notification-snapshot-heading' in template
        and 'Channel readiness, committed delivery outcomes, and recent delivery activity.' in template
        and 'grid min-w-0 lg:grid-cols-5' in template
        and 'lg:border-b-0 lg:border-r' in template
        and 'aria-label="Recent committed delivery attempts"' in template
        and "table_ui.title_cell(delivery.event_label, delivery.channel_name, 'bell-ring')" in delivery_template
        and 'title="{{ name }}"' in shared_title_cell
        and 'title="{{ supporting_text }}"' in shared_title_cell
        and 'Delivery outcome:' in template
        and 'Showing up to 5 committed records.' in template
        and 'Provider acceptance does not prove human receipt.' in template,
        'lifecycle modal header/footer parity': '{% import "components/action_button.html" as action_button %}'
        in channel_delete_blockers_dialog
        and '{% import "components/action_button.html" as action_button %}' in channel_retire
        and 'aria-label="Notification Channel Lifecycle Actions"' in channel_delete_blockers_dialog
        and 'aria-label="Notification Channel Lifecycle Actions"' in channel_retire
        and "action_button.classes('secondary')" in channel_retire
        and "action_button.classes('primary')" in channel_retire
        and "action_button.classes('secondary')" in channel_delete_blockers_dialog
        and "action_button.classes('primary')" in channel_delete_blockers_dialog,
        'allowed uses UI': 'Allowed Uses' in template and 'event_types' in template,
        'platform ownership copy': 'platform delivery capability' in template.lower(),
        'delivery evidence deletion guard': 'class NotificationChannelDeletionBlocked(ValueError):' in lifecycle
        and 'NotificationDelivery.query.filter_by(channel_id=channel_id).count()' in lifecycle
        and 'ReportSchedule.notification_channel_ids' in lifecycle,
    }
    for label, ok in checks.items():
        if not ok:
            errors.append(label)
    if errors:
        print('FAIL — KAORI Notification Channels')
        for error in errors:
            print(f'- {error}')
        return 1
    print('PASS — KAORI Notification Channels')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
