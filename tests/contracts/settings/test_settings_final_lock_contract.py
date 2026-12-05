import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def test_settings_final_lock_is_release_gated_and_documented() -> None:
    quality_gate = read('scripts/quality_gate.sh')
    readme = read('app/settings/README.md')
    lock = read('docs/design/KAORI_SETTINGS_LOCK_V1.md')

    assert 'python scripts/verify_settings_final_lock.py' in quality_gate
    assert 'Settings v1 is final-locked' in readme
    assert 'Status: **FINAL LOCKED**' in lock
    assert 'General Settings' in lock
    assert 'Account & Authentication' in lock


def test_settings_final_lock_retires_obsolete_side_context_partials() -> None:
    for relative in (
        'app/templates/settings/general/partials/_impact_information.html',
        'app/templates/settings/account/partials/_profile_information.html',
        'app/templates/settings/account/partials/_activity_information.html',
    ):
        assert not (ROOT / relative).exists()


def test_settings_active_surfaces_avoid_page_local_style_drift() -> None:
    for path in sorted((ROOT / 'app/templates/settings').rglob('*.html')):
        source = path.read_text(encoding='utf-8')
        assert 'text-[10px]' not in source
        assert 'tracking-[' not in source
        assert 'font-extrabold' not in source
        assert ' border-red-' not in source
        assert ' bg-red-' not in source
        assert ' text-red-' not in source


def test_settings_query_tabs_delegate_to_shared_htmx_tab_authority() -> None:
    general_path = 'app/templates/settings/general/partials/_tabs.html'
    account_path = 'app/templates/settings/account/partials/_tabs.html'
    shared_path = 'app/templates/components/workspace_tabs.html'

    general = read(general_path)
    account = read(account_path)
    shared = read(shared_path)
    verifier = read('scripts/verify_settings_final_lock.py')
    baseline = json.loads(read('docs/architecture/ui-style-debt-baseline.json'))

    assert 'macro render_query_tabs(' in shared
    assert 'class="border-b border-outline-default bg-surface-hover px-5 pt-4"' in shared
    assert 'bg-surface-subtle' not in shared
    styles = read('frontend/styles.css')
    assert styles.count('--kaori-surface-hover:') == 2
    assert '--color-surface-hover: var(--kaori-surface-hover);' in styles
    assert 'data-kaori-tab-variant="query-backed-htmx"' in shared
    assert 'class="flex gap-2 overflow-x-auto"' in shared
    query_tab_macro = shared.split('{% macro render_query_tabs(', 1)[1]
    # An active tab's negative bottom margin creates a 1px vertical scroll range:
    # overflow-x-auto also computes overflow-y:auto, rendering a phantom scrollbar.
    assert '-mb-px' not in query_tab_macro
    assert 'role="tablist"' in shared
    assert 'role="tab"' in shared
    assert 'hx-get="{{ tab_href }}"' in shared
    assert 'hx-target="{{ hx_target }}"' in shared
    assert 'hx-indicator="{{ hx_indicator }}"' in shared
    assert 'hx-sync="{{ hx_sync }}"' in shared
    assert 'hx-swap="outerHTML"' in shared
    assert 'hx-push-url="true"' in shared
    assert "aria-selected=\"{{ 'true' if active_key == tab_key else 'false' }}\"" in shared

    for path, source in ((general_path, general), (account_path, account)):
        assert '{% import "components/workspace_tabs.html" as workspace_tabs %}' in source, path
        assert 'workspace_tabs.render_query_tabs(' in source, path
        assert 'role="tablist"' not in source, path
        assert 'flex gap-2 overflow-x-auto' not in source, path
        assert path not in baseline['files']

    assert "hx_target='#general-settings-page'" in general
    assert "hx_indicator='#general-settings-loading'" in general
    assert "hx_sync='#general-settings-page:replace'" in general
    assert "hx_target='#account-authentication-page'" in account
    assert "hx_indicator='#account-settings-loading'" in account
    assert "hx_sync='#account-authentication-page:replace'" in account

    # UAT-1 remains authoritative except the operator-approved personal history registry.
    for section, status_id, partials in (
        (
            'general',
            'general-settings-loading',
            ('_time_locale.html', '_regional_format.html', '_system_information.html', '_compatibility_versions.html'),
        ),
        (
            'account',
            'account-settings-loading',
            (
                '_profile_cards.html',
                '_change_password.html',
                '_mfa.html',
                '_mfa_replacement.html',
                '_credential_information.html',
            ),
        ),
    ):
        page = read(f'app/templates/settings/{section}/partials/_page_content.html')
        assert 'loading_bar.render(' not in page
        assert re.search(rf'id="{status_id}"\s+class="htmx-indicator sr-only"', page) is not None
        assert 'role="status"' in page
        for partial in partials:
            source = read(f'app/templates/settings/{section}/partials/{partial}')
            assert 'components/loading_bar.html' not in source
            assert 'loading_bar.render(' not in source

    activity = read('app/templates/settings/account/partials/_recent_login_activity.html')
    assert activity.count("loading_bar.render('personal-activity-loading'") == 1
    assert activity.count("'personal-activity-loading'") == 4

    assert "workspace_tabs = read('app/templates/components/workspace_tabs.html')" in verifier
    assert 'render_query_tabs' in verifier
    assert 'query-backed-htmx' in verifier


def test_account_title_guides_use_shared_component() -> None:
    for partial, heading, guide_id in (
        ('_profile_cards.html', 'Account Profile & Access', 'account-profile-access-guide'),
        ('_recent_login_activity.html', 'Recent Authentication Activity', 'account-recent-authentication-guide'),
        ('_change_password.html', 'Credential Management', 'account-credential-management-guide'),
        ('_mfa.html', 'Multi-Factor Authentication', 'account-mfa-enrollment-guide'),
    ):
        source = read(f'app/templates/settings/account/partials/{partial}')
        header = source.split('</header>', 1)[0]
        assert '{% import "components/info_tip.html" as info_tip %}' in header
        assert header.count("variant='guide'") == 1
        after_heading = header.split(f'{heading}</h2>', 1)[1].lstrip()
        assert after_heading.startswith('{{ info_tip.render(' + repr(guide_id) + ',')
        assert 'flex flex-wrap items-center gap-2' in header
