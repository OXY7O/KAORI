"""Actual browser evidence for the same-context Technical Review modal."""

from pathlib import Path
from urllib.parse import urlencode

import pytest
from jinja2 import Environment, FileSystemLoader
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize(
    'state',
    [
        'request',
        'acknowledge',
        'withdraw',
        'blocked',
        'fresh',
        'changed',
        'setup-required',
        'setup-recorded',
        'owner-review',
        'owner-confirm',
        'owner-approved',
    ],
)
def test_combined_review_confirmation_modal(page, width, height, theme, state):
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)

    def url_for(endpoint, **params):
        return '/' + endpoint + ('?' + urlencode({k: v for k, v in params.items() if v is not None}) if params else '')

    env.globals.update(url_for=url_for, csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '30 Dec 2026 00:15 WIB'
    fresh = state in ('fresh', 'changed', 'owner-review')
    stage = {
        'request': 'ready',
        'acknowledge': 'pending',
        'withdraw': 'acknowledged',
        'blocked': 'recorded',
        'fresh': 'ready',
        'changed': 'ready',
        'setup-required': 'unavailable',
        'setup-recorded': 'unavailable',
        'owner-review': 'unavailable',
        'owner-confirm': 'unavailable',
        'owner-approved': 'unavailable',
    }[state]
    posture = {
        'state': stage,
        'tone': 'info',
        'label': {
            'ready': 'Ready for Review',
            'pending': 'Awaiting Review',
            'acknowledged': 'Review Acknowledged',
            'recorded': 'Result Recorded',
            'unavailable': 'Review Unavailable',
        }[stage],
        'message': 'The current review does not authorize host access.',
        'guard': 'a' * 64
        if state
        not in ('blocked', 'setup-required', 'setup-recorded', 'owner-review', 'owner-confirm', 'owner-approved')
        else None,
        'expires_at': '2026-12-29T17:15:00Z' if state in ('acknowledge', 'withdraw') else None,
        'may_request': stage == 'ready',
        'may_acknowledge': state == 'acknowledge',
        'may_withdraw': state == 'withdraw',
    }
    if state == 'setup-required':
        from app.infrastructure_automation.remote_combined_setup_status import pre_access_setup_guidance

        posture['source_setup'] = pre_access_setup_guidance().presentation()
    elif state == 'setup-recorded':
        from app.infrastructure_automation.remote_combined_setup_status import NativeSetupPosture

        posture['source_setup'] = NativeSetupPosture(
            'pre_access_recorded',
            'Setup Incomplete',
            'attention',
            'Finish the remaining independent sources before renewing access evidence for Full Preflight.',
            1,
            ('DNS Resolution', 'Network Policy', 'Privilege Eligibility'),
        ).presentation()
    owner_review = None
    if state.startswith('owner-'):
        owner_review = dict(
            state='approved' if state == 'owner-approved' else 'reviewable',
            registered_count=1,
            remaining=('DNS Resolution', 'Network Policy', 'Privilege Eligibility'),
            guard=None if state == 'owner-approved' else 'd' * 64,
            expires_at='2026-12-29T17:15:00Z',
        )
    env.globals['fixture_posture'] = posture
    modal = env.from_string("""
        {% import "integrations/components/_record_detail_modal.html" as record_detail_modal %}
        {% call record_detail_modal.render('automation-evidence-remote', 'automation-evidence-remote', 'Committed Evidence',
            'Remote Preflight Review', 'Committed worker review receipt.', icon='server-cog',
            footer_text='Historical review evidence never authorizes execution.', size='standard', cycle_focus=true) %}
            {% include "infrastructure_automation/_remote_preflight_review_panel.html" %}
        {% endcall %}
    """).render(
        details={
            'connection': {'id': 2},
            'combined_review_ui': True,
            'remote_review': {'tone': 'info', 'label': 'Review Available', 'description': 'Current evidence.'},
        },
        show_combined_technical=True,
        combined_technical={
            'tone': 'attention',
            'label': 'Partial Evidence Recorded',
            'state': 'partial',
            'description': 'Host observations are recorded as historical evidence, not Full Preflight.',
            'host_count': 3,
            'os_supported_count': 3,
            'capacity_sufficient_count': 3,
            'remaining': ('DNS Resolution', 'Network Policy', 'Privilege Eligibility', 'Clock Reference'),
            'next_action': 'Remaining checks must be independently verified.',
        },
        technical_review_open=False,
    )
    fragment = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        posture=posture,
        owner_review=owner_review,
        connection_id=2,
        fresh=fresh,
        confirm_ref='e' * 64 if not fresh and state != 'blocked' else None,
        feedback=None,
        review_changed=state == 'changed',
    )
    css = (ROOT / 'app/static/css/output.css').read_text()
    page.set_viewport_size({'width': width, 'height': height})
    page.set_content(
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body class="bg-surface-page text-content-primary font-sans">'
        f'<button data-kaori-dialog-open data-dialog-target="automation-evidence-remote">View Details</button>{modal}</body></html>'
    )
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    opener = page.get_by_role('button', name='View Details')
    opener.click()
    dialog = page.get_by_role('dialog')
    expect(dialog).to_be_visible()
    slot = dialog.locator('#automation-combined-review-slot')
    slot.evaluate('(el, html) => el.innerHTML = html', fragment)
    expect(dialog.locator('[data-kaori-current-review-card]')).to_be_visible()
    expect(dialog.locator('[data-kaori-historical-review-card]')).to_be_visible()
    expect(dialog.locator('[data-kaori-review-boundary]')).to_be_visible()
    assert dialog.locator('[data-kaori-current-review-card]').evaluate(
        '(el)=>Boolean(el.compareDocumentPosition(el.parentElement.querySelector("[data-kaori-historical-review-card]")) & Node.DOCUMENT_POSITION_FOLLOWING)'
    )
    assert dialog.get_by_role('heading', name='Remote Preflight Review', exact=True).count() == 1
    assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert slot.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1')
    confirm = slot.get_by_role('link', name='Confirm Identity', exact=True)
    if state.startswith('owner-'):
        review = slot.locator('[data-kaori-native-owner-review]')
        expect(review.get_by_text('Managed Installer Setup', exact=True)).to_be_visible()
        expect(review.get_by_text('1/4 Sources', exact=True)).to_be_visible()
        expect(review.get_by_role('button', name='Check Setup Status')).to_be_visible()
        approve = review.get_by_role('button', name='Approve Setup')
        if state == 'owner-review':
            expect(approve).to_be_visible()
            assert review.locator('form').count() == 1 and slot.locator('form').count() == 1
            assert 'native_source_setup_approval' in review.locator('form').get_attribute('action')
        elif state == 'owner-confirm':
            expect(confirm).to_be_visible()
            expect(confirm).to_have_attribute(
                'href', '/auth.login?confirm_plan=2&plan_ref=' + 'd' * 64 + '&review_kind=native-setup'
            )
            assert slot.locator('form').count() == 0
            expect(approve).to_have_count(0)
        else:
            expect(review.get_by_text('Approval Recorded', exact=True)).to_be_visible()
            expect(approve).to_have_count(0)
            expect(confirm).to_have_count(0)
        assert review.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')
    elif state in ('request', 'acknowledge', 'withdraw'):
        expect(confirm).to_have_count(1)
        expect(confirm).to_be_visible()
        expect(confirm).to_have_attribute(
            'href', '/auth.login?confirm_plan=2&plan_ref=' + 'e' * 64 + '&review_kind=combined'
        )
        assert confirm.evaluate('(el)=>el.closest("[hx-boost]").getAttribute("hx-boost")==="false"')
        assert confirm.evaluate('(el)=>el.getBoundingClientRect().height>=36')
        confirm.focus()
        expect(confirm).to_be_focused()
        assert slot.locator('form').count() == 0
    else:
        expect(confirm).to_have_count(0)
        if state == 'fresh':
            expect(slot.get_by_role('button', name='Request Review')).to_be_visible()
        elif state == 'changed':
            expect(slot.get_by_role('button', name='Check Current Review')).to_be_visible()
        elif state in ('setup-required', 'setup-recorded'):
            setup = slot.locator('[data-kaori-independent-source-setup]')
            expect(setup.get_by_text('Managed Installer Setup', exact=True)).to_be_visible()
            if state == 'setup-required':
                expect(setup.get_by_text('Verify Installer Setup', exact=True)).to_be_visible()
                assert setup.get_by_text('technical custody', exact=False).count() == 1
            else:
                expect(setup.get_by_text('Setup Incomplete', exact=True)).to_be_visible()
                expect(setup.get_by_text('1/4', exact=True)).to_be_visible()
                assert setup.get_by_text('DNS Resolution', exact=True).count() == 1
                assert setup.get_by_text('Clock Reference', exact=True).count() == 0
                # A recorded source registration does not erase the historical
                # unverified technical observation for this same purpose.
                assert dialog.get_by_text('Clock Reference', exact=True).count() == 1
            refresh = setup.get_by_role('button', name='Check Setup Status')
            expect(refresh).to_be_visible()
            expect(refresh).to_have_attribute('hx-target', '#automation-combined-review-slot')
            assert refresh.get_attribute('hx-post') is None
            assert slot.locator('form').count() == 0
        else:
            expect(slot.get_by_text('Result Recorded', exact=True)).to_be_visible()
    assert dialog.get_by_text('Partial Evidence Recorded', exact=True).count() == 1
    assert dialog.get_by_text('DNS Resolution', exact=True).count() == (
        2 if state == 'setup-recorded' or state.startswith('owner-') else 1
    )
    assert dialog.get_by_text('Sign in again', exact=False).count() == 0
    assert slot.locator('input[name="worker_identity"],input[name="token"],input[name="signature"]').count() == 0
    page.keyboard.press('Escape')
    expect(dialog).not_to_be_visible()
    expect(opener).to_be_focused()


@pytest.mark.parametrize('width,height', [(1440, 900), (390, 844)])
@pytest.mark.parametrize('theme', ['light', 'dark'])
@pytest.mark.parametrize('failure', ['review-changed', 'identity-required', 'no-swap'])
def test_review_modal_pending_and_refused_decision_is_inline(page, width, height, theme, failure):
    """Real HTMX request is held, not duplicated, then explicit status check recovers."""
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(
        url_for=lambda endpoint, **params: '/check' if endpoint.endswith('combined_technical_review') else '/approve',
        csrf_token=lambda: 'fixture-token',
    )
    env.filters['user_datetime'] = lambda _: '2 Jan 2027 04:30 WIB'
    from app.infrastructure_automation.remote_combined_technical_review_ui import unavailable

    args = dict(
        details={'connection': {'id': 2}, 'combined_review_ui': True,
                 'remote_review': {'tone': 'info', 'label': 'Not Recorded', 'description': 'Current evidence.'}},
        show_combined_technical=False, show_remote_facts=False, technical_review_open=False,
    )
    modal = env.from_string("""
        {% import "integrations/components/_record_detail_modal.html" as modal %}
        {% call modal.render('automation-evidence-remote', 'automation-evidence-remote', 'Committed Evidence',
            'Remote Preflight Review', 'Review current technical readiness and recorded evidence.',
            icon='server-cog', size='standard', cycle_focus=true, inline_context=true) %}
            {% include "infrastructure_automation/_remote_preflight_review_panel.html" %}
        {% endcall %}
    """).render(**args)

    def fragment(state, guard):
        return env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
            posture=unavailable().presentation(), owner_review=None, connection_id=2, fresh=True,
            key_review=dict(state=state, role='owner', guard=guard, expires_at='2027-01-01T21:30:00+00:00'),
            confirm_ref=None, feedback=None, review_changed=False,
        )

    first = fragment('owner_required', 'a' * 64)
    approved = fragment('approved', None)
    css = (ROOT / 'app/static/css/output.css').read_text()
    html = (
        f'<!doctype html><html class="{theme}"><head><style>{css}</style></head><body>'
        f'<button data-kaori-dialog-open data-dialog-target="automation-evidence-remote">View Details</button>'
        f'{modal}</body></html>'
    )
    pending = []
    checks = []
    page.route('https://kaori.test/', lambda route: route.fulfill(status=200, content_type='text/html', body=html))
    page.route('https://kaori.test/approve', lambda route: pending.append(route))
    page.route('https://kaori.test/check', lambda route: (checks.append(route), route.fulfill(
        status=200, content_type='text/html', body=approved)))
    page.set_viewport_size({'width': width, 'height': height})
    page.goto('https://kaori.test/')
    page.add_script_tag(path=ROOT / 'app/static/vendor/htmx/htmx.min.js')
    page.add_script_tag(path=ROOT / 'app/static/js/native_dialogs.js')
    page.get_by_role('button', name='View Details').click()
    dialog = page.get_by_role('dialog')
    header = dialog.locator('[data-kaori-dialog-header]')
    expect(header.get_by_role('heading', name='Remote Preflight Review', exact=True)).to_be_visible()
    expect(header.locator('[data-kaori-dialog-context-badge]')).to_have_text('Committed Evidence')
    if width > 1000:
        assert header.get_by_role('heading').evaluate(
            '(h) => Math.abs(h.getBoundingClientRect().top - h.parentElement.querySelector("[data-kaori-dialog-context-badge]").getBoundingClientRect().top) < 15'
        )
    slot = dialog.locator('#automation-combined-review-slot')
    slot.evaluate('(el, html) => { el.innerHTML = html; window.htmx.process(el); }', first)
    approve = slot.get_by_role('button', name='Approve Key Setup')
    expect(approve).to_be_visible()
    approve.click()
    expect(dialog.locator('[data-kaori-combined-review-progress]')).to_be_visible()
    expect(slot).to_have_attribute('aria-busy', 'true')
    expect(approve).to_be_disabled()
    expect(slot.get_by_role('button', name='Check Status')).to_be_disabled()
    # The user cannot submit the same operation again while a request is pending.
    approve.evaluate('(button) => button.click()')
    assert len(pending) == 1
    code, reason, title = {
        'review-changed': (409, 'review-changed', 'Review Needs Attention'),
        'identity-required': (403, 'recent-sign-in-required', 'Confirm Identity Required'),
        'no-swap': (204, '', 'Review Unavailable'),
    }[failure]
    pending[0].fulfill(status=code, headers={'X-Kaori-Combined-Review': reason}, body='')
    feedback = dialog.locator('[data-kaori-combined-review-feedback]')
    expect(feedback).to_contain_text(title)
    expect(feedback).to_be_visible()
    expect(dialog.locator('[data-kaori-combined-review-progress]')).to_be_hidden()
    expect(dialog.get_by_role('button', name='Check Current Review')).to_be_enabled()
    dialog.get_by_role('button', name='Check Current Review').click()
    expect(slot.get_by_text('Approval Recorded', exact=True)).to_be_visible()
    expect(slot).not_to_have_attribute('aria-busy', 'true')
    assert len(checks) == 1 and len(pending) == 1
    expect(dialog).to_be_visible()
    assert dialog.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1')


def test_combined_review_feedback_precedes_action_cards():
    env = Environment(loader=FileSystemLoader(ROOT / 'app/templates'), autoescape=True)
    env.globals.update(url_for=lambda *a, **kw: '/check', csrf_token=lambda: 'fixture-token')
    env.filters['user_datetime'] = lambda _: '2 Jan 2027 04:30 WIB'
    from app.infrastructure_automation.remote_combined_technical_review_ui import unavailable
    html = env.get_template('infrastructure_automation/_combined_technical_review_content.html').render(
        posture=unavailable().presentation(), owner_review=None, connection_id=2, fresh=True,
        key_review=dict(state='approved', role='owner', guard=None, expires_at='2027-01-01T21:30:00+00:00'),
        confirm_ref=None, feedback=dict(tone='success', title='Review Updated', message='The committed review is current.'),
        review_changed=False,
    )
    assert 'data-kaori-combined-review-feedback' in html
    assert html.index('data-kaori-combined-review-feedback') < html.index('data-kaori-native-key-review')
    assert 'role="status"' in html
