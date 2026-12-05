from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative_path: str) -> str:
    return (ROOT / relative_path).read_text(encoding='utf-8')


def test_account_hero_matches_general_context_pattern() -> None:
    hero = read('app/templates/settings/account/partials/_hero.html')
    assert 'Account Posture' in hero
    assert 'Authentication Evidence' in hero
    assert 'Credential Posture' in hero
    assert 'context_header' in hero
    assert 'context_panel_metrics_classes' in hero
    assert hero.count('context_info') >= 3
    assert 'Current Section Boundary' not in hero
    assert 'context_single_action_classes' not in hero


def test_account_tabs_use_same_simple_navigation_contract_as_general() -> None:
    tabs = read('app/templates/settings/account/partials/_tabs.html')
    general_tabs = read('app/templates/settings/general/partials/_tabs.html')
    shared = read('app/templates/components/workspace_tabs.html')

    for source in (tabs, general_tabs):
        assert '{% import "components/workspace_tabs.html" as workspace_tabs %}' in source
        assert 'workspace_tabs.render_query_tabs(' in source
        assert 'role="tablist"' not in source

    assert 'border-b border-outline-default bg-surface-hover px-5 pt-4' in shared
    assert 'flex gap-2 overflow-x-auto' in shared
    assert 'data-kaori-tab-variant="query-backed-htmx"' in shared
    assert 'Account Profile & Access' in tabs
    assert 'Recent Authentication Activity' in tabs
    assert 'Credential Management' in tabs
    assert 'activity_summary.total' not in tabs
    assert 'identity_context.type_label' not in tabs
    assert 'KAORI managed' not in tabs


def test_profile_workspace_is_full_width_without_right_information_column() -> None:
    page = read('app/templates/settings/account/partials/_page_content.html')
    profile = read('app/templates/settings/account/partials/_profile_cards.html')

    assert 'data-account-profile-full-width' in page
    assert "active_tab == 'profile'" in page
    assert 'include "settings/account/partials/_profile_cards.html"' in page
    assert 'include "settings/account/partials/_profile_information.html"' not in page
    assert not (ROOT / 'app/templates/settings/account/partials/_profile_information.html').exists()

    assert 'data-account-profile-workspace="full-width"' in profile
    assert 'Access Posture' in profile
    assert 'Assigned Role' in profile
    assert 'Account Lifecycle' in profile
    assert 'Administrative Tier' in profile
    assert 'data-account-posture-layout="grouped"' in profile
    assert profile.count('xl:row-span-4 xl:grid xl:grid-rows-subgrid') == 2
    assert 'xl:grid-cols-4' not in profile

    assert 'Identity Profile' in profile
    assert 'data-identity-profile-layout="identity-record"' in profile
    assert 'Canonical Account' in profile
    assert 'Identity Source' in profile
    assert 'Credential Owner' in profile
    assert 'Provisioning Mode' in profile
    assert 'xl:grid-cols-[minmax(0,1.2fr)_minmax(20rem,0.8fr)]' in profile
    assert "('Display Name', current_user.display_label)" not in profile
    assert 'md:grid-cols-2 xl:grid-cols-3' not in profile

    assert 'Personal Presentation' in profile
    assert 'Open General Settings' in profile
    assert 'Last Verified Sign-In' in profile
    assert 'Access Boundary' in profile
    assert 'table_label.status_indicator_label' in profile
    assert 'Read-Only Account View' in profile
    assert "identity_context.identity_state == 'Local'" in profile
    assert "identity_context.identity_state == 'Ready'" in profile
    assert "table_label.metadata_label('Local Identity', 'database')" in profile
    assert "table_label.status_indicator_label('Identity Linked', 'normal')" in profile
    assert 'table_label.status_label(identity_context.identity_state, identity_context.identity_tone)' in profile
    assert 'Provider Ready' not in profile
    assert 'identity_context.provider_name != identity_context.type_label' in profile
    assert 'RBAC permissions enforced after authentication.' in profile
    assert 'Super Admin: Local Database only; separate from RBAC.' in profile
    assert 'Password hashes and resets' in profile
    assert "'Time zone: ' ~ current_timezone" in profile
    assert "'Locale: ' ~ current_locale" in profile
    assert 'Authentication Source' in profile
    assert "current_user.last_auth_source == 'database'" in profile
    assert 'Recorded Request IP' in profile
    assert 'trusted reverse proxy or container-network address' in profile
    assert 'bg-surface-subtle' not in profile
    assert 'bg-kaori-soft/30' in profile


def test_authentication_activity_is_full_width_with_guide_evidence_boundary() -> None:
    page = read('app/templates/settings/account/partials/_page_content.html')
    activity = read('app/templates/settings/account/partials/_recent_login_activity.html')

    assert "active_tab == 'activity'" in page
    assert 'data-account-activity-full-width="true"' in page
    assert 'include "settings/account/partials/_recent_login_activity.html"' in page
    assert 'include "settings/account/partials/_activity_information.html"' not in page
    assert not (ROOT / 'app/templates/settings/account/partials/_activity_information.html').exists()

    assert 'data-authentication-activity-layout="full-width"' in activity
    assert 'Successful Sign-Ins' in activity
    assert 'Failed Sign-Ins' in activity
    assert 'Sign-Out Events' in activity
    assert 'table_ui.table_classes' in activity
    assert 'data-authentication-activity-table="compact-events"' in activity
    assert '>Event</th>' in activity
    assert '>Source</th>' in activity
    assert '>Result</th>' in activity
    assert '>Context</th>' in activity
    assert '>Time</th>' not in activity
    assert '>Action</th>' not in activity
    assert '>Provider</th>' not in activity
    assert '>IP Address</th>' not in activity
    assert 'Access Granted' in activity
    assert 'Sign-In Failed' in activity
    assert 'Session Ended' in activity
    assert "metadata.get('result_reason')" not in activity
    assert "table_label.status_indicator_label('Success', 'normal')" in activity
    assert "kind == 'sign_out'" in activity
    assert 'authentication_event_kind(event)' in activity
    assert "table_label.status_indicator_label('Expired', 'warning')" in activity
    assert "table_label.metadata_label('Recorded', 'check')" in activity
    assert 'data-authentication-summary="compact-strip"' in activity
    assert 'data-authentication-event-feed="primary"' in activity
    assert 'Event Summary' in activity
    assert 'Personal Event History' in activity
    assert (
        'Based on {{ activity_summary.total }} displayed events (up to {{ activity_page.per_page }} per page), not full history'
        in activity
    )
    assert 'sm:grid-cols-4 sm:divide-x sm:divide-y-0' in activity
    assert 'bg-status-normal-soft text-status-normal-text' in activity
    assert 'bg-status-critical-soft text-status-critical-text' in activity
    assert 'bg-kaori-soft/50' not in activity
    assert 'p-4 shadow-sm' not in activity
    assert 'bg-kaori-soft/30' not in activity
    assert 'Scroll horizontally to see all event details.' in activity
    assert 'aria-label="Recent authentication events, newest first"' in activity
    assert 'Counts from' not in activity
    assert 'table_label.result_count(activity_page.total)' in activity
    assert "activity_page.total ~ '+ matching records'" in activity
    assert 'activity_page.per_page' in activity
    assert "table_label.status_indicator_label('Failed', 'critical')" in activity
    assert "category='access', search=current_user.username" in activity

    assert 'data-authentication-evidence-boundary="inline"' not in activity
    assert 'Recent authentication evidence' in activity
    assert 'Event Summary' in activity
    assert 'activity_summary.total' in activity
    assert 'activity_page.per_page' in activity
    assert 'if activity_summary.failed' in activity
    assert 'None in this sample' in activity
    assert "table_label.status_indicator_label('Observed', 'critical')" in activity
    assert "table_label.status_indicator_label('Review', 'critical')" not in activity
    assert 'Sign-In Failed' in activity
    assert 'Authentication did not complete' in activity
    assert 'Credentials not accepted' not in activity
    assert 'Recorded IP:' in activity
    assert 'trusted proxy or container-network hop' in activity
    assert "metadata.get('browser')" in activity
    assert "metadata.get('device_type')" in activity
    assert 'Identity & Source' not in activity
    assert 'Result & Time' not in activity
    assert 'Credentials and secrets are excluded' in activity
    assert 'Authentication Evidence Boundary' not in activity
    assert 'Recorded Evidence' not in activity
    assert 'Result Interpretation' not in activity
    assert 'Audit Privacy Boundary' not in activity


def test_recent_authentication_activity_trails_with_right_aligned_result() -> None:
    activity = read('app/templates/settings/account/partials/_recent_login_activity.html')

    headers = (
        '<th class="{{ table_ui.header_cell_classes() }}">Event</th>',
        '<th class="{{ table_ui.header_cell_classes() }}">Source</th>',
        '<th class="{{ table_ui.header_cell_classes() }}">Context</th>',
        '<th class="{{ table_ui.header_cell_classes(action=true) }}">Result</th>',
    )
    assert all(header in activity for header in headers)
    assert list(map(activity.index, headers)) == sorted(map(activity.index, headers))

    # Text-heavy context keeps normal reading direction; the trailing status badge is right aligned.
    context_cell = '<td class="{{ table_ui.cell_classes() }} min-w-56">'
    result_cell = '<td class="{{ table_ui.cell_classes(action=true) }} whitespace-nowrap">'
    assert context_cell in activity
    assert result_cell in activity
    assert activity.index(context_cell) < activity.index(result_cell)
    assert 'class="mt-1 inline-flex items-center gap-1.5 text-xs text-content-muted"' in activity
    assert '<span>{{ metadata.get("browser") or \'Browser unavailable\' }}' in activity


def test_credential_workspace_keeps_action_left_and_security_context_right() -> None:
    credentials = read('app/templates/settings/account/partials/_change_password.html')
    context = read('app/templates/settings/account/partials/_credential_information.html')

    assert 'data-local-password-action="true"' in credentials
    assert 'Change Local Password' in credentials
    assert 'Current Password' in credentials
    assert 'New Password' in credentials
    assert 'Confirm New Password' in credentials
    assert 'password_form.new_password.flags.minlength' in credentials
    assert 'New password must differ from the current password.' in credentials
    assert 'grid gap-4 md:grid-cols-2' in credentials
    assert 'lg:grid-cols-3' not in credentials
    assert 'data-password-safety-tips="true"' in credentials
    assert 'data-password-safety-tip-list="true"' in credentials
    assert 'Password Safety Tips' in credentials
    assert 'Use a long passphrase' in credentials
    assert 'Keep it unique' in credentials
    assert 'Avoid personal clues' in credentials
    assert 'Store it safely' in credentials
    assert 'approved password manager' in credentials
    assert 'data-password-sharing-warning="true"' in credentials
    assert 'Keep your password private.' in credentials
    assert 'Never share it with anyone, including administrators or support staff.' in credentials

    assert 'data-credential-posture-location="security-panel"' in context
    assert 'Credential Posture' in context
    assert 'Credential Owner' in context
    assert 'Password Policy' in context
    assert 'Session Handling' in context


def test_provider_credential_guidance_reuses_local_visual_grammar_without_a_write_action() -> None:
    credentials = read('app/templates/settings/account/partials/_change_password.html')
    context = read('app/templates/settings/account/partials/_credential_information.html')
    external = credentials.split('data-provider-credential-guidance="true"', 1)[1]

    assert 'Provider Password & Recovery' in external
    assert 'Password changes are managed by your identity provider, not KAORI.' in external
    assert 'data-provider-credential-boundary="true"' in external
    assert '{{ identity_context.credential_detail }}' in external
    assert 'data-provider-password-guidance-panel="true"' in external
    assert 'rounded-xl border border-kaori-primary/20 bg-kaori-soft/60 p-4' in external
    assert 'data-provider-password-guidance-list="true"' in external
    assert 'sm:grid-cols-2' in external
    assert 'Use provider recovery' in external
    assert 'Contact IT support' in external
    assert 'Sign in again' in external
    assert 'Keep it private' in external
    assert 'data-provider-password-safety-note="true"' in external
    assert 'Password changes and recovery are unavailable in KAORI for this account.' in external
    assert 'Credential Owner' not in external
    assert '<form' not in external
    assert 'data-local-password-action="true"' not in external
    assert 'type="submit"' not in external
    assert 'href=' not in external
    assert 'Provider or IT Support' in context
    assert 'Managed by KAORI' in context
    assert 'Request Provider Recovery' in context
    assert 'Verify With Provider' in context
    assert 'Sign In to KAORI' in context
    assert 'KAORI Applies Access' in context
    assert 'KAORI audits observed sign-ins, not external password resets.' in context
    provider_flow = context.split('{% else %}\n                    {% set flow_steps = [', 1)[1]
    assert "'Record Audit Event'" not in provider_flow.split('{% endif %}', 1)[0]


def test_credential_workspace_uses_shared_natural_row_tracks() -> None:
    page = read('app/templates/settings/account/partials/_page_content.html')
    credentials = read('app/templates/settings/account/partials/_change_password.html')
    context = read('app/templates/settings/account/partials/_credential_information.html')

    assert 'data-credential-workspace-layout="natural-columns"' in page
    assert 'xl:items-start' not in page
    assert page.count('xl:row-span-2 xl:grid xl:grid-rows-subgrid') == 2
    assert 'xl:items-stretch' not in page
    assert 'xl:col-span-7 xl:h-full' not in page
    assert 'xl:col-span-5 xl:h-full' not in page
    assert 'data-credential-action-panel="true"' in credentials
    assert 'flex h-full flex-col overflow-hidden' not in credentials
    assert 'data-credential-security-panel="single-context-box"' in context
    assert 'flex h-full flex-col' not in context
    assert 'mt-auto' in credentials
    assert 'mt-auto' in context


def test_credential_context_is_one_clean_security_panel_without_duplicate_status_blocks() -> None:
    context = read('app/templates/settings/account/partials/_credential_information.html')
    assert 'Credential Security' in context
    assert 'Password, sessions, and audit.' in context
    assert 'Provider ownership, KAORI access, and audit boundary.' in context
    assert 'Credential Posture' in context
    assert 'Credential Owner' in context
    assert 'Password Change Flow' in context
    assert 'Provider Recovery Flow' in context
    assert 'data-credential-security-flow="true"' in context
    assert 'Verify Current Credential' in context
    assert 'Validate & Replace' in context
    assert 'Rotate Sessions' in context
    assert 'Record Audit Event' in context
    assert '4 Steps' not in context
    assert 'Session Outcome' not in context
    assert 'Current Browser' not in context
    assert 'Other Active Sessions' not in context
    assert 'Remembered Sign-Ins' not in context
    assert 'data-credential-flow-step="true"' in context
    assert 'data-credential-flow-step-icon' not in context
    assert 'rounded-xl border border-kaori-primary/20 bg-kaori-soft text-xs font-extrabold' not in context
    assert 'Credential Evidence Boundary' in context
    assert 'Secrets are excluded from audit metadata.' in context
    assert 'Audit Safe' in context
    assert '<details' not in context
    assert 'Credential Ownership' not in context
    assert 'Change Impact' not in context


def test_readme_locks_account_presentation_contract() -> None:
    readme = read('app/settings/README.md')
    assert 'Account & Authentication presentation contract' in readme
    assert 'compact posture summary' in readme
    assert 'simple tab contract as General Settings' in readme
    assert 'Last Verified Sign-In' in readme
    assert 'Avoid hand-built status badges' in readme


def test_personal_activity_uses_shared_get_filter_and_pagination() -> None:
    activity = read('app/templates/settings/account/partials/_recent_login_activity.html')
    hero = read('app/templates/settings/account/partials/_hero.html')
    registry = read('app/templates/components/table_registry.html')
    assert "marker_name='data-personal-activity-filters'" in activity
    assert "registry_ui.filter_form('settings.account', 'account-authentication-page'" in activity
    assert "registry_ui.clear_filters_link('settings.account', 'account-authentication-page'" in activity
    assert "registry_ui.footer('settings.account', 'account-authentication-page'" in activity
    assert 'table_ui.block_classes()' in activity
    assert 'table_ui.block_header_classes()' in activity
    assert 'table_ui.title_cell(' in activity
    assert 'components/states/_empty_state.html' in activity
    assert 'Apply Filters' in activity.split('<noscript>', 1)[1].split('</noscript>', 1)[0]
    assert "query_params={'tab': 'activity'}" in activity
    assert activity.count("'personal-activity-loading'") == 4
    assert "loading_bar.render('personal-activity-loading'" in activity
    assert "{% if activity_page.status != 'all' or activity_page.time_range != 'all' %}" in activity
    assert 'name="tab" value="activity"' in activity
    assert 'name="status"' in activity and 'name="time_range"' in activity
    assert (
        "activity_page.pagination, {'tab': 'activity', 'status': activity_page.status, 'time_range': activity_page.time_range}"
        in activity
    )
    assert 'activity_page.per_page_options' in activity
    assert 'noscript_submit=true' in activity
    assert 'Apply Rows' in registry.split('{% if noscript_submit %}', 1)[1].split('{% endif %}', 1)[0]
    assert 'hx-trigger="change, input changed delay:450ms"' in registry
    assert 'name="{{ page_param }}" value="1"' in registry
    assert 'pagination_ui.numeric_pages(' in registry
    assert 'pagination_ui.navigation_classes(' in registry
    assert 'No Matching Authentication Events' in activity
    assert 'Latest Five Events' not in hero
    assert 'Displayed Events' in hero
