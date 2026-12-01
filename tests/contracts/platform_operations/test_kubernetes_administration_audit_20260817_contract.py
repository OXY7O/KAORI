import re
from pathlib import Path

from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[3]


def read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding='utf-8')


def has_jinja_assignment(source: str, variable: str, value: str) -> bool:
    pattern = r'{%\s*set\s+' + re.escape(variable) + r"\s*=\s*([\"'])" + re.escape(value) + r'\1\s*%}'
    return re.search(pattern, source) is not None


def test_kubernetes_administration_posture_is_factual_not_hardcoded_available() -> None:
    presentation = read('app/platform_operations/kubernetes/presentation.py')
    page = read('app/templates/platform_operations/kubernetes/index.html')
    overview = read('app/templates/platform_operations/kubernetes/_overview_workspace.html')

    assert 'def _administration_posture(' in presentation
    for label in (
        'Setup Required',
        'Global Gate Disabled',
        'Readiness Review',
        'Partial Readiness',
        'Policy Required',
        'Verification Required',
    ):
        assert label in presentation
    assert "'administration_status_label': status_label" in presentation
    assert "'administration_status_tone': status_tone" in presentation
    assert "'administration_status_detail': status_detail" in presentation

    assert 'Control Status: Protected Secret Reveal Available' not in page
    assert 'Available Controls' not in page
    assert 'Managed Controls' in overview
    assert 'administration_status_label' in page
    assert 'administration_status_tone' in page
    assert 'administration_status_detail' in presentation
    assert 'control.status_detail' in read(
        'app/templates/platform_operations/kubernetes/_administration_control_rows.html'
    )
    assert "table_label.status_label('Available', 'normal')" not in overview
    assert "table_label.status_label('1 Available Control', 'info')" not in overview
    assert 'table_label.status_indicator_label(administration_status_label, administration_status_tone)' in overview
    assert 'Counts represent committed KAORI configuration.' in overview


def test_secret_reveal_readiness_fails_closed_when_canonical_connection_is_missing() -> None:
    policy = read('app/kubernetes/operations/secrets/reveal_policy.py')

    readiness = policy.split('def cluster_reveal_readiness_evidence(', 1)[1].split('def cluster_reveal_readiness(', 1)[
        0
    ]
    assert 'try:' in readiness
    assert 'credential_configured = bool(kubeconfig_for_cluster(cluster))' in readiness
    assert 'except (RuntimeError, ValueError):' in readiness
    assert 'credential_configured = False' in readiness


def test_kubernetes_administration_no_cluster_and_namespace_states_are_canonical() -> None:
    cluster = read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    namespace = read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_table_content.html')

    assert has_jinja_assignment(cluster, 'empty_state_title', 'No Kubernetes Cluster Registered')
    assert has_jinja_assignment(cluster, 'empty_state_permission', 'clusters.manage')
    assert 'empty_state_show_admin_required = true' in cluster
    assert 'p-8 text-center' not in cluster

    assert has_jinja_assignment(namespace, 'empty_state_title', 'No Namespace Matches the Current Filters')
    assert has_jinja_assignment(namespace, 'blocked_state_title', 'Live Namespace Source Unavailable')
    assert has_jinja_assignment(namespace, 'empty_state_title', 'No Live Namespace Available')


def test_kubernetes_administration_uses_nonredundant_labels_and_scoped_guides() -> None:
    overview = read('app/templates/platform_operations/kubernetes/_overview_workspace.html')
    reveal = read('app/templates/platform_operations/kubernetes/_secret_reveal_workspace.html')
    cluster = read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    namespace = read('app/templates/platform_operations/kubernetes/secret_reveal/_namespace_policy_section.html')
    oob = read('app/templates/platform_operations/kubernetes/_summary_oob.html')
    card = read('app/templates/components/operational_section_card.html')
    guide = read('app/templates/components/info_tip.html')

    for source in (overview, reveal, cluster, namespace, oob):
        Environment().parse(source)
    for summary in (
        overview.split('{% set overview_posture %}', 1)[1].split('{% endset %}', 1)[0],
        reveal.split('{% set global_gate_badge %}', 1)[1].split('{% endset %}', 1)[0],
    ):
        assert 'info_tip.render(' not in summary
        assert 'table_label.metadata_label(' not in summary
        assert summary.count('table_label.status_indicator_label(') == 1
        assert 'table_label.status_indicator_label(' in summary

    controls = overview.split('{% set controls_badge %}', 1)[1].split('{% endset %}', 1)[0]
    assert "info_tip.render('kubernetes-administration-controls-guide'" in controls
    assert 'table_label.metadata_label(' not in controls
    assert 'kubernetes-admin-control-count' not in overview + oob
    assert 'administration_control_count' in overview
    assert 'id="kubernetes-admin-overview-metric-1"' in oob
    assert 'id="kubernetes-admin-controls-list" hx-swap-oob="innerHTML"' in oob
    assert 'info_tip.render(' not in oob
    assert "info_tip.render('kubernetes-secret-reveal-readiness-guide'" in cluster
    assert cluster.index('>Readiness Controls</h3>') < cluster.index('kubernetes-secret-reveal-readiness-guide')
    source = namespace.split('<section id="secret-reveal-namespace-section"', 1)[0]
    assert "table_label.metadata_label('Kubernetes API', icon='server')" in source
    assert "table_label.status_indicator_label('Current' if namespace_source.available" in source
    policy = namespace.split('{% set namespace_policy_title_extra %}', 1)[1].split('{% endset %}', 1)[0]
    assert 'namespace_summary.enabled' not in policy
    assert policy.count('table_label.metadata_label(') == 1
    assert "table_label.metadata_label(table_label.count_text(namespace_summary.total, 'Namespace')" in policy
    assert "table_label.status_label(namespace_summary.missing ~ ' Missing', 'warning')" in policy
    assert "table_label.status_label(namespace_summary.unknown ~ ' Unknown', 'unknown')" in policy
    assert "info_tip.render('kubernetes-secret-reveal-namespace-policies-guide'" in policy
    for scoped in (controls, cluster, policy):
        assert scoped.count("variant='guide'") == 1
        assert "placement='right'" in scoped
        assert 'Kubernetes RBAC' in scoped

    assert 'flex flex-wrap items-center gap-2' in card
    assert '{% if header_badge %}{{ header_badge }}{% endif %}' in card
    assert 'data-kaori-info-tip-variant=' in guide
    assert 'data-kaori-info-tip-trigger' in guide
    assert "'Open guide: '" in guide
    assert 'Counts represent committed KAORI configuration.' in overview
    assert 'Configured prerequisites and policies do not prove live access.' in reveal
    assert 'Kubernetes RBAC' in reveal
    assert 'Global Reveal Remains Disabled' in reveal
    assert 'Live Namespace Source Unavailable' in namespace


def test_kubernetes_secret_boundary_copy_fits_compact_desktop_columns() -> None:
    boundary = read('app/templates/platform_operations/kubernetes/secret_reveal/_cluster_workspace.html')
    Environment().parse(boundary)

    assert "'Namespace Scope', 'Use namespace Role and RoleBinding.'" in boundary
    assert "'Credential Scope', 'Review kubeconfig scope as roles change.'" in boundary
    assert 'Prefer namespace Role and RoleBinding where practical.' not in boundary
    assert 'Review kubeconfig access when responsibilities change.' not in boundary
    assert 'sm:grid-cols-2 xl:grid-cols-4' in boundary
    assert 'text-xs leading-5 text-content-secondary' in boundary
    assert 'Kubernetes RBAC remains the final authorization boundary.' in boundary
    assert 'Configured readiness does not establish live Secret access.' in boundary
    assert 'whitespace-nowrap' not in boundary.split('Namespace Scope', 1)[1].split('{% endfor %}', 1)[0]
