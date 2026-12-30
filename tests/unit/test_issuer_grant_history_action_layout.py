"""Contract for the responsive action placement in each shared role history."""

from pathlib import Path


def test_issuer_grant_history_action_is_part_of_the_aligned_record_grid():
    source = (Path(__file__).resolve().parents[2] / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    start = source.index('{% for batch in ordered_grants|batch(5) %}')
    end = source.index('{% set total_records = ordered_grants|length %}', start)
    history = source[start:end]

    columns_with_actions = 'md:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)_5.5rem_12rem]'
    columns_without_actions = 'md:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)_7rem]'
    assert (
        f"{{% set history_columns = '{columns_with_actions}' if pending else '{columns_without_actions}' %}}"
        in source[:start]
    )
    assert history.count('{{ history_columns }}') == 2
    assert '{% if pending %}<span data-kaori-grant-action-column class="text-right">Action</span>{% endif %}' in history
    assert "rejectattr('display_state', 'defined')|selectattr('state', 'equalto', 'draft')" in source[:start]
    assert 'class="col-span-2 justify-self-end text-right md:col-span-1"' in history
    assert 'class="mt-3"' not in history
    assert '{% if fresh and (grant.approve or (secure and grant.cancel)) %}' in history
    assert history.index('grant_approve') < history.index('{% endfor %}')


def test_revoke_issuer_revision_is_a_separate_aligned_lifecycle_action():
    source = (Path(__file__).resolve().parents[2] / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    guard = "{% if fresh and projection.revoker and 'Revoker' in active_grants and projection.state in ('draft', 'active', 'expired') %}"
    start = source.index(guard)
    section = source[start : source.index('{% endif %}', start)]
    assert 'data-kaori-issuer-revision-management' in section
    assert 'Issuer Revision Management' in section
    assert 'current issuer revision, not to an individual scoped grant.' in section
    assert '<form class="ml-auto shrink-0" method="post"' in section
    assert 'name="operation" value="revoke"' in section
    assert "action_button.classes('critical')" in section


def test_issuer_renewal_action_stays_in_the_contextual_status_row():
    source = (Path(__file__).resolve().parents[2] / 'app/templates/secrets_pki/issuer_preparation.html').read_text()
    start = source.index('<section data-kaori-managed-issuer-action')
    section = source[start : source.index('</section>', start)]
    assert 'data-kaori-managed-issuer-context-row' in section
    assert 'data-kaori-managed-issuer-status-actions' in section
    assert '<span></span>' not in section
    status_group = section[section.index('data-kaori-managed-issuer-status-actions') :]
    assert 'Ready' in status_group and 'Request Renewal' in status_group
    assert (
        'fresh and secure and (can_approve or (can_request and not pending and controller_available))' in status_group
    )
    assert (
        '{% if can_approve %}<input type="hidden" name="challenge" value="{{ pending.digest }}">{% endif %}'
        in status_group
    )
    assert 'Review Expires' in section[: section.index('data-kaori-managed-issuer-status-actions')]
