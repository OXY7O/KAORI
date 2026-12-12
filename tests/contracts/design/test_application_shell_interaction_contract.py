from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def test_navbar_uses_named_alpine_component_instead_of_inline_program() -> None:
    navbar = read('app/templates/components/navigation/navbar.html')
    layout = read('app/templates/layouts/app.html')

    assert 'x-data="kaoriNavbar"' in navbar
    assert 'x-data="{' not in navbar
    assert 'async refreshNotificationDeck()' not in navbar
    assert "filename='js/navbar.js'" in layout
    assert layout.index("filename='js/navbar.js'") < layout.index("filename='vendor/alpine/alpine.min.js'")


def test_desktop_sidebar_toggle_uses_state_aware_panel_icons() -> None:
    navbar = read('app/templates/components/navigation/navbar.html')
    layout = read('app/templates/layouts/app.html')
    icons = read('app/static/vendor/lucide/lucide.min.js')
    trigger = navbar.split('@click="toggleSidebar()"', 1)[1].split('</button>', 1)[0]

    assert 'PanelRightOpen:' in icons
    assert 'PanelRightClose:' in icons

    assert trigger.count('data-lucide="panel-right-open"') == 1
    assert trigger.count('data-lucide="panel-right-close"') == 1
    assert 'data-lucide="chevrons-left"' not in trigger
    assert 'data-lucide="chevrons-right"' not in trigger

    expanded = trigger.index('x-show="sidebarExpanded"')
    collapse_icon = trigger.index('data-lucide="panel-right-open"')
    collapsed = trigger.index('x-show="!sidebarExpanded"')
    expand_icon = trigger.index('data-lucide="panel-right-close"')
    assert expanded < collapse_icon < collapsed < expand_icon
    assert ":title=\"sidebarExpanded ? 'Collapse navigation' : 'Expand navigation'\"" in trigger
    assert ":aria-label=\"sidebarExpanded ? 'Collapse navigation' : 'Expand navigation'\"" in trigger
    assert ':aria-expanded="sidebarExpanded.toString()"' in trigger
    assert 'aria-controls="app-sidebar"' in trigger
    assert 'lg:inline-flex' in trigger
    assert "localStorage.setItem('kaori.sidebarExpanded'" in layout
    assert "document.documentElement.classList.toggle('sidebar-collapsed'" in layout

    # Mobile navigation remains owned by its separate off-canvas control.
    mobile = navbar.split('data-mobile-menu-trigger', 1)[1].split('</button>', 1)[0]
    assert 'data-lucide="menu"' in mobile


def test_quick_notification_and_account_controls_share_one_controller() -> None:
    navbar = read('app/templates/components/navigation/navbar.html')
    notification_center = read('app/templates/components/navigation/_notification_center.html')
    script = read('app/static/js/navbar.js')

    assert navbar.count('@click="toggleQuickActions()"') == 2
    assert '@click="toggleUserMenu()"' in navbar
    assert '@click="openAbout()"' in navbar
    assert '@keydown.escape.window="closeMenus()"' in navbar
    assert 'openNotificationDeck(' in notification_center
    assert 'toggleQuickActions()' in script
    assert "openNotificationDeck(tab = 'notifications')" in script
    assert 'toggleUserMenu()' in script
    assert 'openAbout()' in script
    assert 'closeMenus()' in script


def test_quick_actions_distinguish_queued_work_from_navigation() -> None:
    navbar = read('app/templates/components/navigation/navbar.html')
    quick = navbar.split('<!-- Quick actions -->', 1)[1].split('<!-- Theme remains', 1)[0]
    sync = quick.split('<form id="quick-sync-form"', 1)[1].split('</form>', 1)[0]

    assert quick.count('data-quick-action-card="true"') == 4
    assert quick.count('>Queue</span>') == 1
    assert quick.count('>Open</span>') == 3
    assert 'Queue operational work or open a workspace.' in quick
    assert 'class="space-y-1.5 p-2.5"' in quick
    assert quick.count('bg-surface-card px-3 py-2.5 text-left') == 4
    assert quick.count('focus-visible:ring-outline-focus') == 4
    assert 'Queue inventory sync for eligible domains.' in sync
    assert 'data-lucide="play"' in sync
    assert 'method="POST"' in sync
    assert 'type="submit"' in sync
    assert 'csrf_token()' in sync
    assert "url_for('jobs.quick_sync_all_inventory')" in sync
    assert 'hx-disabled-elt="this"' in sync
    assert "current_user.has_permission('jobs.execute')" in quick
    assert 'can_sync_artifact_registry_inventory' in quick

    for endpoint in (
        'reports.generate_report',
        'jobs.executions',
        'alert_intelligence.index',
    ):
        assert f"url_for('{endpoint}')" in quick
    assert "current_user.has_permission('jobs.view')" in quick
    assert quick.count('data-lucide="chevron-right"') == 3
    assert 'Open governed report creation.' in quick
    assert 'Review queues and execution outcomes.' in quick
    assert 'Review alert cases and response state.' in quick


def test_navbar_javascript_is_syntax_checked() -> None:
    result = subprocess.run(
        [sys.executable, 'scripts/verify_javascript_syntax.py'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'KAORI first-party JavaScript syntax passed' in result.stdout


def test_application_shell_standard_is_enforced() -> None:
    result = subprocess.run(
        [sys.executable, 'scripts/verify_application_shell_standard.py'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'KAORI application shell standard passed' in result.stdout


def test_application_shell_body_runtime_uses_static_authority() -> None:
    layout = read('app/templates/layouts/app.html')
    runtime = read('app/static/js/application_shell.js')
    detail_rows = read('app/static/js/detail_rows.js')
    runtime_script = "filename='js/application_shell.js'"
    lucide_script = "filename='vendor/lucide/lucide.min.js'"
    pagination_script = "filename='js/pagination.js'"

    assert runtime_script in layout
    assert layout.index(lucide_script) < layout.index(runtime_script) < layout.index(pagination_script)
    assert 'window.renderKaoriIcons' not in layout
    assert 'window.renderLocalOperationalActivities' not in layout
    assert 'window.startOperationalActivity' not in layout
    assert 'window.refreshOperationalTable' not in layout
    assert 'window.prepareInventoryDetail' not in layout

    for token in (
        'window.renderKaoriIcons',
        'window.renderLocalOperationalActivities',
        'window.startOperationalActivity',
        'window.finishOperationalActivity',
        'window.refreshOperationalTable',
        "document.body.addEventListener('htmx:afterSwap'",
        "document.addEventListener('htmx:beforeRequest'",
        "document.addEventListener('submit'",
        "document.getElementById('theme-toggle')",
        "localStorage.setItem('theme'",
    ):
        assert token in runtime

    assert '[data-detail-toggle]' in detail_rows
    assert '.innerHTML =' not in runtime
    assert 'window.kaoriSafeHtml.fragment(html.trim())' in runtime
    assert "loadingIcon.dataset.lucide = 'loader-circle'" in runtime
    assert (
        "progressIndicator.className = 'notification-progress-indeterminate h-full rounded-full bg-kaori-primary'"
        in runtime
    )
    app_sources = [
        *sorted((ROOT / 'app' / 'static' / 'js').rglob('*.js')),
        *sorted((ROOT / 'app' / 'templates').rglob('*.html')),
    ]
    assert all('prepareInventoryDetail' not in path.read_text(encoding='utf-8') for path in app_sources)


def test_prepaint_bootstrap_is_narrowly_governed_outside_inline_debt() -> None:
    app_path = 'app/templates/layouts/app.html'
    auth_path = 'app/templates/layouts/auth.html'
    app = read(app_path)
    auth = read(auth_path)
    baseline = json.loads(read('docs/architecture/ui-inline-debt-baseline.json'))
    verifier = runpy.run_path(str(ROOT / 'scripts' / 'verify_ui_reuse.py'))
    metrics = verifier['_metrics']

    app_marker = 'data-kaori-prepaint-bootstrap="app-shell"'
    auth_marker = 'data-kaori-prepaint-bootstrap="auth-theme"'
    stylesheet = "filename='css/output.css'"

    assert app.count(app_marker) == 1
    assert auth.count(auth_marker) == 1
    assert app.index(app_marker) < app.index(stylesheet)
    assert auth.index(auth_marker) < auth.index(stylesheet)
    assert metrics(app_path, app)['inline_scripts'] == 0
    assert metrics(auth_path, auth)['inline_scripts'] == 0

    extra_runtime = app.replace('</head>', '<script>window.extraRuntime = true</script></head>', 1)
    assert metrics(app_path, extra_runtime)['inline_scripts'] == 1

    expanded_bootstrap = app.replace(
        "document.documentElement.classList.add('dark')",
        "document.documentElement.classList.add('dark'); window.extraRuntime = true",
        1,
    )
    assert metrics(app_path, expanded_bootstrap)['inline_scripts'] == 1

    assert app_path not in baseline['files']
    assert auth_path not in baseline['files']


def test_navbar_controller_exclusively_opens_one_utility_surface() -> None:
    harness = r"""
const listeners = {}
global.document = {
    addEventListener(name, callback) { listeners[name] = callback },
    getElementById() { return null },
    querySelectorAll() { return [] },
}
let factory = null
global.window = {
    Alpine: { data(name, callback) { if (name === 'kaoriNavbar') factory = callback } },
    setInterval() { return 1 },
    clearInterval() {},
    queueMicrotask(callback) { callback() },
}
require('./app/static/js/navbar.js')
listeners['alpine:init']()
const navbar = factory()
navbar.toggleQuickActions()
if (!navbar.quickOpen || navbar.notificationDeckOpen || navbar.userOpen || navbar.aboutOpen) process.exit(10)
navbar.openNotificationDeck('activity')
if (
    navbar.quickOpen ||
    !navbar.notificationDeckOpen ||
    navbar.userOpen ||
    navbar.aboutOpen ||
    navbar.notificationDeckTab !== 'activity'
) process.exit(11)
navbar.toggleUserMenu()
if (navbar.quickOpen || navbar.notificationDeckOpen || !navbar.userOpen || navbar.aboutOpen) process.exit(12)
navbar.openAbout()
if (navbar.quickOpen || navbar.notificationDeckOpen || navbar.userOpen || !navbar.aboutOpen) process.exit(13)
navbar.closeMenus()
if (navbar.quickOpen || navbar.notificationDeckOpen || navbar.userOpen || navbar.aboutOpen) process.exit(14)
"""
    result = subprocess.run(
        ['node', '-e', harness],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_canonical_side_drawer_owns_focus_containment_and_return() -> None:
    drawer = read('app/templates/components/side_drawer.html')
    layout = read('app/templates/layouts/app.html')
    runtime = read('app/static/js/side_drawer.js')

    assert 'x-data="kaoriSideDrawer"' in drawer
    assert 'x-effect="syncOpen(Boolean({{ x_show }}), $refs.dialog)"' in drawer
    assert 'x-ref="dialog"' in drawer
    assert 'tabindex="-1"' in drawer
    assert "filename='js/side_drawer.js'" in layout
    assert layout.index("filename='js/side_drawer.js'") < layout.index("filename='vendor/alpine/alpine.min.js'")
    assert "window.Alpine.data('kaoriSideDrawer'" in runtime
    assert 'this.opener = this.currentFocusTarget()' in runtime
    assert 'this.trapFocus(event, this.dialog)' in runtime
    assert 'this.restoreFocus(returnTarget)' in runtime


def test_application_shell_owns_scroll_target_top_boundary() -> None:
    layout = read('app/templates/layouts/app.html')
    standard = read('docs/design/components/NAVBAR.md')
    responsive = read('docs/design/components/RESPONSIVE_AND_HTMX.md')

    assert 'data-kaori-main-scroll' in layout
    assert 'scroll-pt-5' in layout
    assert 'lg:scroll-pt-6' in layout
    assert '2xl:scroll-pt-7' in layout
    assert 'Application-shell top boundary' in standard
    assert 'Scroll and History Alignment' in responsive


def test_operation_submit_loading_preserves_named_action_and_unnamed_behavior() -> None:
    """Disabling a named submitter must not drop its action from form data."""
    harness = r"""
const listeners = {}
global.window = {}
global.document = {
    body: { addEventListener() {} },
    addEventListener(name, callback) { listeners[name] = callback },
}
require('./app/static/js/application_shell.js')

const state = { action: null, added: 0, loading: false, label: '' }
const form = {
    addEventListener(name, callback, options) {
        if (name !== 'formdata' || options?.once !== true) process.exit(10)
        state.added += 1
        state.formdata = callback
    },
}
const button = {
    name: 'action',
    value: 'save',
    form,
    disabled: false,
    dataset: { loadingLabel: 'Registering Connection...' },
    matches(selector) { return selector === '[data-operation-submit]' },
    classList: { add() { state.loading = true } },
    querySelector(selector) {
        if (selector === '[data-operation-submit-label]') {
            return { set textContent(value) { state.label = value } }
        }
        if (selector === '[data-lucide]') return { classList: { add() {} } }
        return null
    },
}
listeners.submit({ submitter: button })
if (!button.disabled || !state.loading || state.added !== 1) process.exit(11)
if (state.label !== 'Registering Connection...') process.exit(12)
state.formdata({ formData: { set(name, value) { state.action = [name, value] } } })
if (JSON.stringify(state.action) !== JSON.stringify(['action', 'save'])) process.exit(13)

const unnamed = { ...button, name: '', disabled: false }
listeners.submit({ submitter: unnamed })
if (!unnamed.disabled || state.added !== 1) process.exit(14)

const unrelated = { ...button, matches() { return false }, disabled: false }
listeners.submit({ submitter: unrelated })
if (unrelated.disabled || state.added !== 1) process.exit(15)
"""
    result = subprocess.run(
        ['node', '-e', harness],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_request_submit_presentation_uses_shared_htmx_lifecycle() -> None:
    component = read('app/templates/components/action_button.html')
    runtime = read('app/static/js/application_shell.js')
    assert 'macro request_submit(' in component
    assert 'data-kaori-request-idle' in component
    assert 'data-kaori-request-busy' in component
    assert 'data-lucide="loader-circle"' in component
    assert "document.addEventListener('htmx:beforeSend'" in runtime
    assert 'requestSubmitByRequest.delete(request)' in runtime
    for event in ('afterRequest', 'responseError', 'sendError', 'timeout', 'sendAbort'):
        assert f"'htmx:{event}'" in runtime
    assert "button.setAttribute('aria-busy', String(busy))" in runtime


def test_request_submit_resets_after_success_and_transport_failure() -> None:
    program = r"""
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const handlers = new Map()
const listen = (name, callback) => {
    handlers.set(name, [...(handlers.get(name) || []), callback])
}
const document = {
    addEventListener: listen,
    body: {addEventListener: listen},
    getElementById: (id) => id === 'validation-status' ? status : null,
}
const window = {}
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), {document, window, console})
const makeSpan = (...initial) => {
    const classes = new Set(initial)
    return {
        classes,
        classList: {
            toggle: (name, force) => force ? classes.add(name) : classes.delete(name),
            add: (name) => classes.add(name),
            remove: (name) => classes.delete(name),
        },
    }
}
const idle = makeSpan('inline-flex')
const busy = makeSpan('hidden')
const status = makeSpan('hidden')
const attributes = new Map()
const button = {
    querySelector: (selector) => selector.includes('idle') ? idle : busy,
    setAttribute: (name, value) => attributes.set(name, value),
}
const form = {
    dataset: {kaoriRequestStatus: 'validation-status'},
    querySelector: () => button,
    closest: (selector) => selector === 'form' ? form : null,
}
const fire = (name, xhr) => {
    for (const callback of handlers.get(name) || []) callback({detail: {elt: form, xhr}})
}
for (const terminal of ['afterRequest', 'responseError', 'sendError', 'timeout', 'sendAbort']) {
    const request = {}
    fire('htmx:beforeSend', request)
    assert.equal(attributes.get('aria-busy'), 'true')
    assert(idle.classes.has('hidden'))
    assert(busy.classes.has('inline-flex'))
    assert(status.classes.has('flex'))
    assert(!status.classes.has('hidden'))
    fire('htmx:' + terminal, request)
    assert.equal(attributes.get('aria-busy'), 'false')
    assert(idle.classes.has('inline-flex'))
    assert(busy.classes.has('hidden'))
    assert(status.classes.has('hidden'))
    assert(!status.classes.has('flex'))
}
"""
    result = subprocess.run(
        ['node', '-e', program, str(ROOT / 'app/static/js/application_shell.js')],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
