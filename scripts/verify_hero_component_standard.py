from __future__ import annotations

import argparse
import ast
import html
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / 'app' / 'templates'
HERO = TEMPLATES / 'components' / 'page_hero.html'
STANDARD = ROOT / 'docs' / 'design' / 'components' / 'HERO.md'
DARK_STANDARD = ROOT / 'docs' / 'design' / 'components' / 'DARK_MODE.md'
ANALYTICS_STANDARD = ROOT / 'docs' / 'design' / 'components' / 'ANALYTICS_HERO.md'
DASHBOARD_STANDARD = ROOT / 'docs' / 'design' / 'patterns' / 'OPERATIONAL_DASHBOARD.md'
QUALITY_GATE = ROOT / 'scripts' / 'quality_gate.sh'
INTEGRATION_TAXONOMY = ROOT / 'app' / 'definitions' / 'catalogs' / 'integrations' / 'taxonomy.yaml'
INTEGRATION_DOMAIN_HERO = TEMPLATES / 'integrations' / 'domain.html'
INTEGRATION_OVERVIEW = TEMPLATES / 'integrations' / 'overview.html'
INTEGRATION_OVERVIEW_HERO = TEMPLATES / 'integrations' / 'partials' / '_hero.html'
NOTIFICATION_CHANNELS_HERO = TEMPLATES / 'integrations' / 'delivery' / 'notification_channels' / 'index.html'
NOTIFICATION_CHANNELS_CATALOG = (
    TEMPLATES / 'integrations' / 'delivery' / 'notification_channels' / 'partials' / '_channels_workspace.html'
)
REPORTS_UNAVAILABLE_HERO = TEMPLATES / 'reports' / '_unavailable.html'
REPORTS_WEB = ROOT / 'app' / 'reports' / 'web.py'
REPORTS_PAGE_SUBTITLE_HEROES = {
    TEMPLATES / 'reports' / 'generate' / 'index.html',
    TEMPLATES / 'reports' / 'overview' / 'index.html',
    TEMPLATES / 'reports' / 'report_templates' / 'index.html',
    TEMPLATES / 'reports' / 'schedules' / 'index.html',
    TEMPLATES / 'reports' / 'storage' / 'index.html',
}
REPORTS_PAGE_SUBTITLE_DOMAINS = {'generate', 'overview', 'report_templates', 'schedules', 'storage'}
KUBERNETES_ANALYTICS_BLOCKED_HERO = TEMPLATES / 'kubernetes' / 'analytics' / 'materialization' / 'blocked.html'
KUBERNETES_ANALYTICS_MATERIALIZATION_PRESENTATION = (
    ROOT / 'app' / 'kubernetes' / 'analytics' / 'materialization' / 'presentation.py'
)
KUBERNETES_ANALYTICS_ROUTES = ROOT / 'app' / 'kubernetes' / 'analytics'
PROVIDER_EDIT_HERO = TEMPLATES / 'integrations' / 'components' / '_provider_edit_hero.html'
PROVIDER_REGISTRATION_HERO = TEMPLATES / 'integrations' / 'components' / '_provider_registration_hero.html'
PROVIDER_FRONTPAGE_HERO = TEMPLATES / 'integrations' / 'components' / '_provider_frontpage.html'
PROVIDER_DYNAMIC_DESCRIPTION_OWNERS = {
    (PROVIDER_EDIT_HERO, 'description'),
    (PROVIDER_REGISTRATION_HERO, 'description'),
    (PROVIDER_FRONTPAGE_HERO, 'description'),
    (INTEGRATION_OVERVIEW_HERO, 'description'),
    (TEMPLATES / 'kubernetes' / 'operations' / 'cluster_required.html', 'requested_page_description'),
}
SECRETS_PKI_HERO_DESCRIPTION_SOURCES = {
    TEMPLATES / 'secrets_pki' / 'evidence_workspace.html': (
        ROOT / 'app' / 'secrets_pki' / 'evidence_workspaces.py',
        '_WORKSPACES',
        {'certificates', 'pki', 'expiration'},
    ),
    TEMPLATES / 'secrets_pki' / 'operational_evidence_workspace.html': (
        ROOT / 'app' / 'secrets_pki' / 'operational_evidence_workspaces.py',
        '_PAGE',
        {'leases', 'consumers', 'governance'},
    ),
}

DESCRIPTION_MIN_WORDS = 7
DESCRIPTION_MAX_WORDS = 15
DESCRIPTION_PREFERRED_MIN_WORDS = 8
DESCRIPTION_PREFERRED_MAX_WORDS = 12
DESCRIPTION_MAX_CHARS = 68
DESCRIPTION_ACTION_STARTERS = frozenset(
    {
        'access',
        'add',
        'analyze',
        'assess',
        'automate',
        'audit',
        'browse',
        'build',
        'bind',
        'check',
        'choose',
        'compare',
        'configure',
        'connect',
        'control',
        'create',
        'define',
        'delete',
        'discover',
        'edit',
        'evaluate',
        'examine',
        'explore',
        'generate',
        'govern',
        'identify',
        'inspect',
        'investigate',
        'keep',
        'maintain',
        'manage',
        'monitor',
        'observe',
        'open',
        'operate',
        'optimize',
        'plan',
        'preview',
        'project',
        'prepare',
        'protect',
        'publish',
        'rank',
        'reconcile',
        'register',
        'request',
        'reveal',
        'replace',
        'resolve',
        'restore',
        'review',
        'rotate',
        'run',
        'schedule',
        'see',
        'select',
        'set',
        'surface',
        'track',
        'understand',
        'update',
        'use',
        'validate',
        'verify',
        'view',
    }
)
CLUSTER_REQUIRED_CONTEXT_SUFFIX = 'in KAORI.'
PROVIDER_EDIT_SHORT_DESCRIPTION_SUFFIX = 'Maintain governed validation and consumer-binding context.'
REPORTS_UNAVAILABLE_SHORT_DESCRIPTION_SUFFIX = 'Maintain governed recovery and retained evidence context.'
DESCRIPTION_WORD_PATTERN = re.compile(r"[A-Za-z0-9]+(?:[-'][A-Za-z0-9]+)*")
DESCRIPTION_PARAGRAPH_PATTERN = re.compile(
    r'<p\b(?=[^>]*page_hero\.description_classes\(\))[^>]*>(?P<body>.*?)</p>',
    flags=re.IGNORECASE | re.DOTALL,
)
JINJA_DESCRIPTION_VARIABLE_PATTERN = re.compile(r'^\s*{{\s*(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*}}\s*$')
OPERATIONAL_DASHBOARD_DESCRIPTION_PATTERN = re.compile(
    r"page_hero\.operational_dashboard\(\s*'[^']*',\s*'[^']*',\s*'[^']*',"
    r"\s*'(?P<description>[^']*)'",
    flags=re.DOTALL,
)
STATIC_INTRO_IDENTITY_PATTERN = re.compile(
    r"{%\s*call\s+page_hero\.intro\(\s*[^,]+,\s*(?P<quote>['\"])"
    r'(?P<eyebrow>.*?)(?P=quote)\s*,[^%]*%}(?P<body>.*?){%\s*endcall\s*%}',
    flags=re.DOTALL,
)
STATIC_H1_IDENTITY_PATTERN = re.compile(
    r'<h1\b[^>]*>(?P<title>[^<{]+)</h1>',
    flags=re.IGNORECASE | re.DOTALL,
)
OPERATIONAL_DASHBOARD_IDENTITY_PATTERN = re.compile(
    r'page_hero\.operational_dashboard\(\s*'
    r"(?P<q1>['\"])(?P<eyebrow>.*?)(?P=q1)\s*,\s*"
    r"(?P<q2>['\"])(?P<icon>.*?)(?P=q2)\s*,\s*"
    r"(?P<q3>['\"])(?P<title>.*?)(?P=q3)",
    flags=re.DOTALL,
)
IDENTITY_STOP_WORDS = frozenset({'a', 'an', 'and', 'for', 'in', 'of', 'on', 'or', 'the', 'to', 'with'})
PROVIDER_HERO_CALL_PATTERN = re.compile(
    r'provider_(?P<kind>edit|registration)_hero\.render\(\s*'
    r'(?:[^,\n]+,\s*){4}'
    r'(?P<quote>[\'\"])(?P<description>.*?)(?P=quote)\s*,',
    flags=re.DOTALL,
)
PROVIDER_FRONTPAGE_IMPORT_PATTERN = re.compile(
    r'{%\s*import\s+[\'\"]integrations/components/_provider_frontpage\.html[\'\"]\s+as\s+'
    r'(?P<alias>[A-Za-z_][A-Za-z0-9_]*)\s*%}'
)

KUBERNETES_ANALYTICS_HEROES = (
    TEMPLATES / 'kubernetes' / 'analytics' / 'overview' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'utilization' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'capacity' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'storage' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'workload' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'top_consumers' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'alerts' / 'partials' / '_hero.html',
    TEMPLATES / 'kubernetes' / 'analytics' / 'forecast' / 'partials' / '_hero.html',
)
OBJECT_STORAGE_ANALYTICS_HERO = TEMPLATES / 'storage' / 'object_storage' / 'analytics' / 'partials' / '_hero.html'
OBJECT_STORAGE_ANALYTICS_PAGES = ROOT / 'app' / 'storage' / 'object_storage' / 'analytics' / 'pages.py'
REGISTRY_ANALYTICS_HERO = TEMPLATES / 'artifact_registry' / 'analytics.html'
REGISTRY_ANALYTICS_PAGES = ROOT / 'app' / 'artifact_registry' / 'presentation_analytics.py'
REGISTRY_ANALYTICS_PAGE_KEYS = {'overview', 'growth', 'capacity', 'usage', 'risk', 'governance', 'alerts', 'insights'}
OBJECT_STORAGE_ANALYTICS_PAGE_KEYS = {'overview', 'capacity', 'performance', 'forecast', 'top_consumers', 'alerts'}
SETTINGS_GENERAL_HERO = TEMPLATES / 'settings' / 'general' / 'partials' / '_hero.html'
SETTINGS_ACCOUNT_HERO = TEMPLATES / 'settings' / 'account' / 'partials' / '_hero.html'

REMOVED_MACROS = (
    'context_posture_header',
    'context_posture_note',
    'context_bottom_notice',
    'action_group_classes',
    'secondary_action_classes',
    'destructive_action_classes',
    'supporting_strip',
)
REQUIRED_MACROS = (
    'shell_classes',
    'layout_classes',
    'content_classes',
    'aside_classes',
    'context_panel_classes',
    'context_status_badge',
    'context_card_body',
    'context_card',
    'blocked_context_body',
    'operational_dashboard',
    'context_panel_eyebrow_classes',
    'context_panel_title_classes',
    'context_icon_classes',
    'context_icon_box',
    'context_action_icon_box',
    'context_metric_card_classes',
    'context_metric_label_classes',
    'context_metric_value_classes',
    'context_metric_helper_classes',
    'context_action_classes',
    'context_single_action_classes',
    'context_header',
    'context_header_action',
    'context_header_status',
    'integration_navigation_label',
    'integration_navigation_icon',
    'integration_navigation',
    'context_actions_classes',
    'context_info',
    'context_panel_metrics_classes',
    'context_metric',
    'title_classes',
    'description_classes',
    'metadata_row_classes',
    'persistent_metadata',
    'analytics_metadata',
    'intro',
    'meta_label',
)


def _read(path: Path) -> str:
    if not path.exists():
        relative = path.relative_to(ROOT)
        raise AssertionError(f'Missing required Hero standard file: {relative}')
    return path.read_text(encoding='utf-8')


def _require_tokens(source: str, tokens: tuple[str, ...], owner: str) -> None:
    missing = [token for token in tokens if token not in source]
    if missing:
        joined = ', '.join(missing)
        raise AssertionError(f'{owner}: missing canonical tokens: {joined}')


def _macro_names(source: str) -> set[str]:
    return set(re.findall(r'{%\s*macro\s+([A-Za-z0-9_]+)', source))


def _description_words(text: str) -> list[str]:
    return DESCRIPTION_WORD_PATTERN.findall(text)


def _effective_short_description(description: str, suffix: str) -> str:
    if len(_description_words(description)) >= DESCRIPTION_MIN_WORDS:
        return description
    return f'{description} {suffix}'


def _validate_description_budget(text: str, *, owner: str) -> None:
    description = text.strip()
    character_count = len(description)
    words = _description_words(description)
    word_count = len(words)
    if '\n' in description or '\r' in description:
        raise AssertionError(f'{owner}: Hero description must not contain a manual line break')
    if not description.endswith(('.', '!', '?')):
        raise AssertionError(f'{owner}: Hero description must be one complete short sentence')
    if not DESCRIPTION_MIN_WORDS <= word_count <= DESCRIPTION_MAX_WORDS:
        raise AssertionError(
            f'{owner}: Hero description has {word_count} words; expected '
            f'{DESCRIPTION_MIN_WORDS}-{DESCRIPTION_MAX_WORDS} words; value={description!r}'
        )
    if character_count > DESCRIPTION_MAX_CHARS:
        raise AssertionError(
            f'{owner}: Hero description has {character_count} characters; maximum '
            f'{DESCRIPTION_MAX_CHARS} characters; value={description!r}'
        )
    first_word = words[0].lower()
    if first_word not in DESCRIPTION_ACTION_STARTERS:
        raise AssertionError(
            f'{owner}: Hero description must be action-oriented and start with an approved action verb; '
            f'found {words[0]!r}; value={description!r}'
        )


def _has_unmanaged_hero_shell(source: str) -> bool:
    openings = re.finditer(
        r'<(?P<tag>section|header)\b(?P<attrs>[^>]*)>',
        source,
        flags=re.IGNORECASE | re.DOTALL,
    )
    for opening in openings:
        attrs = opening.group('attrs')
        has_surface = re.search(
            r'class\s*=\s*["\'][^"\']*(?:bg-kaori-primary|kaori-hero-shell)'
            r'[^"\']*["\']',
            attrs,
            flags=re.DOTALL,
        )
        if not has_surface:
            continue
        tag = opening.group('tag')
        remainder = source[opening.end() :]
        closing = re.search(rf'</{tag}\s*>', remainder, flags=re.IGNORECASE)
        if closing and re.search(r'<h1\b', remainder[: closing.start()], flags=re.IGNORECASE):
            return True
    return False


def _primitive_shell_templates() -> list[Path]:
    return sorted(
        path
        for path in TEMPLATES.rglob('*.html')
        if path != HERO and 'page_hero.shell_classes()' in path.read_text(encoding='utf-8')
    )


def _profile_templates() -> list[Path]:
    return sorted(
        path
        for path in TEMPLATES.rglob('*.html')
        if path != HERO and 'page_hero.operational_dashboard(' in path.read_text(encoding='utf-8')
    )


def _normalize_description_text(value: str) -> str:
    text = re.sub(r'<[^>]+>', ' ', value)
    return html.unescape(' '.join(text.split()))


def _identity_tokens(value: str) -> set[str]:
    return {
        token.lower()
        for token in DESCRIPTION_WORD_PATTERN.findall(_normalize_description_text(value))
        if len(token) > 2 and token.lower() not in IDENTITY_STOP_WORDS
    }


def _verify_non_redundant_hero_identity() -> int:
    failures: list[str] = []
    audited = 0

    for path in sorted(TEMPLATES.rglob('*.html')):
        if path == HERO:
            continue
        source = _read(path)
        relative = str(path.relative_to(ROOT))

        for match in STATIC_INTRO_IDENTITY_PATTERN.finditer(source):
            title_match = STATIC_H1_IDENTITY_PATTERN.search(match.group('body'))
            if not title_match:
                continue
            eyebrow = _normalize_description_text(match.group('eyebrow'))
            title = _normalize_description_text(title_match.group('title'))
            overlap = sorted(_identity_tokens(eyebrow) & _identity_tokens(title))
            audited += 1
            if overlap:
                failures.append(
                    f'{relative}: eyebrow={eyebrow!r} and title={title!r} repeat semantic token(s): '
                    + ', '.join(overlap)
                )

        for match in OPERATIONAL_DASHBOARD_IDENTITY_PATTERN.finditer(source):
            eyebrow = _normalize_description_text(match.group('eyebrow'))
            title = _normalize_description_text(match.group('title'))
            overlap = sorted(_identity_tokens(eyebrow) & _identity_tokens(title))
            audited += 1
            if overlap:
                failures.append(
                    f'{relative}: dashboard eyebrow={eyebrow!r} and title={title!r} repeat semantic token(s): '
                    + ', '.join(overlap)
                )

    if failures:
        raise AssertionError('Redundant Hero identity pairs:\n- ' + '\n- '.join(failures))
    if not audited:
        raise AssertionError('Hero identity audit discovered no deterministic eyebrow/title pairs')
    return audited


def _verify_dynamic_hero_identity_authorities() -> None:
    general = _read(SETTINGS_GENERAL_HERO)
    account = _read(SETTINGS_ACCOUNT_HERO)
    object_storage_pages = _read(OBJECT_STORAGE_ANALYTICS_PAGES)

    _require_tokens(
        general,
        (
            "page_hero.intro('settings-2', 'Settings',",
            '>General</h1>',
        ),
        'Settings General Hero identity',
    )
    _require_tokens(
        account,
        (
            "page_hero.intro('settings-2', 'Settings',",
            '>Account</h1>',
        ),
        'Settings Account Hero identity',
    )

    if object_storage_pages.count("'Object Storage Analytics',") != len(OBJECT_STORAGE_ANALYTICS_PAGE_KEYS):
        raise AssertionError(
            'Object Storage Analytics: every registered page must keep the common non-redundant eyebrow'
        )
    for title in (
        'Overview',
        'Capacity & Usage',
        'Performance',
        'Forecast',
        'Top Consumers',
        'Alerts & Anomalies',
    ):
        if f"        '{title}'," not in object_storage_pages:
            raise AssertionError(f'Object Storage Analytics: missing canonical Hero title {title!r}')


def _local_jinja_literal_values(source: str, variable: str) -> list[str]:
    assignment_pattern = re.compile(
        r'{%\s*set\s+' + re.escape(variable) + r'\s*=\s*(?P<quote>[\'\"])(?P<value>.*?)(?P=quote)\s*%}',
        flags=re.DOTALL,
    )
    return [
        _normalize_description_text(match.group('value'))
        for match in assignment_pattern.finditer(source)
        if _normalize_description_text(match.group('value'))
    ]


def _inline_jinja_literal_values(body: str) -> list[str]:
    expression_match = re.fullmatch(r'\s*{{\s*(?P<expression>.*?)\s*}}\s*', body, flags=re.DOTALL)
    if not expression_match:
        return []
    try:
        node = ast.parse(expression_match.group('expression'), mode='eval').body
    except SyntaxError:
        return []

    def collect(current: ast.AST) -> list[str]:
        if isinstance(current, ast.Constant) and isinstance(current.value, str):
            return [current.value]
        if isinstance(current, ast.IfExp):
            body_values = collect(current.body)
            else_values = collect(current.orelse)
            if body_values and else_values:
                return [*body_values, *else_values]
        return []

    return [normalized for value in collect(node) if (normalized := _normalize_description_text(value))]


def _conditional_jinja_literal_values(body: str) -> list[str]:
    control_pattern = re.compile(r'{%\s*(?P<tag>if|elif|else|endif)\b.*?%}', flags=re.DOTALL)
    controls = list(control_pattern.finditer(body))
    if not controls or controls[0].group('tag') != 'if' or controls[-1].group('tag') != 'endif':
        return []
    if re.sub(control_pattern, '', body).count('{%'):
        return []

    values: list[str] = []
    for index, control in enumerate(controls[:-1]):
        tag = control.group('tag')
        if tag not in {'if', 'elif', 'else'}:
            return []
        segment_start = control.end()
        segment_end = controls[index + 1].start()
        segment = body[segment_start:segment_end]
        resolved = re.sub(r'{{\s*[^}]+\s*}}', 'value', segment)
        if '{{' in resolved or '{%' in resolved:
            return []
        text = _normalize_description_text(resolved)
        if text:
            values.append(text)
    return values


def _has_registered_description_resolver(path: Path, variable: str) -> bool:
    materialization_description = (
        path.parent == KUBERNETES_ANALYTICS_BLOCKED_HERO.parent
        and path.name in {'blocked.html', 'pending.html'}
        and variable == 'materialization_description'
    )
    return (
        (path, variable) in PROVIDER_DYNAMIC_DESCRIPTION_OWNERS
        or (path in SECRETS_PKI_HERO_DESCRIPTION_SOURCES and variable == 'description')
        or materialization_description
    )


def _has_registered_dynamic_expression_resolver(path: Path, body: str) -> bool:
    normalized = ' '.join(body.split())
    return (
        path == INTEGRATION_DOMAIN_HERO
        and normalized == '{{ domain.description }}'
        or path == REPORTS_UNAVAILABLE_HERO
        and normalized == '{{ payload.description }}'
        or path in REPORTS_PAGE_SUBTITLE_HEROES
        and normalized == '{{ payload.page_subtitle }}'
        or path == OBJECT_STORAGE_ANALYTICS_HERO
        and normalized == '{{ page.description }}'
        or path == REGISTRY_ANALYTICS_HERO
        and normalized == '{{ analytics.page_description }}'
    )


def _literal_hero_descriptions(paths: list[Path]) -> dict[str, str]:
    """Discover literal and deterministically-resolvable Jinja Hero descriptions.

    A Hero description rendered from a Jinja variable is audited across every
    static assignment in that template. Static inline ternaries and simple
    if/elif/else descriptions are audited branch-by-branch. Variables delegated
    to an explicit source resolver are audited by that resolver; all other
    unresolved dynamic expressions fail closed.
    """
    descriptions: dict[str, str] = {}
    unresolved: list[str] = []
    for path in paths:
        source = _read(path)
        relative = str(path.relative_to(ROOT))
        for index, match in enumerate(DESCRIPTION_PARAGRAPH_PATTERN.finditer(source), start=1):
            body = match.group('body')
            variable_match = JINJA_DESCRIPTION_VARIABLE_PATTERN.fullmatch(body)
            if variable_match:
                variable = variable_match.group('name')
                values = _local_jinja_literal_values(source, variable)
                if values:
                    for variant, value in enumerate(values, start=1):
                        descriptions[f'{relative}#{variable}:{variant}'] = value
                    continue
                if _has_registered_description_resolver(path, variable):
                    continue
                unresolved.append(
                    f'{relative}: Hero description variable {variable!r} has no static local '
                    'assignments or registered verifier resolver'
                )
                continue
            if '{{' in body or '{%' in body:
                values = _inline_jinja_literal_values(body)
                if not values:
                    values = _conditional_jinja_literal_values(body)
                if values:
                    for variant, value in enumerate(values, start=1):
                        descriptions[f'{relative}#dynamic:{variant}'] = value
                    continue
                if _has_registered_dynamic_expression_resolver(path, body):
                    continue
                unresolved.append(
                    f'{relative}: Hero description must be a literal or a statically resolvable Jinja expression'
                )
                continue
            text = _normalize_description_text(body)
            if text:
                owner = relative if index == 1 else f'{relative}#{index}'
                descriptions[owner] = text
    if unresolved:
        raise AssertionError('Unresolved Hero description authorities:\n- ' + '\n- '.join(unresolved))
    return descriptions


def _dashboard_descriptions(paths: list[Path]) -> dict[str, str]:
    descriptions: dict[str, str] = {}
    for path in paths:
        source = _read(path)
        match = OPERATIONAL_DASHBOARD_DESCRIPTION_PATTERN.search(source)
        if not match:
            relative = path.relative_to(ROOT)
            raise AssertionError(f'{relative}: dashboard description must be a static literal')
        descriptions[str(path.relative_to(ROOT))] = match.group('description')
    return descriptions


def _provider_component_descriptions() -> dict[str, str]:
    _require_tokens(
        _read(PROVIDER_EDIT_HERO),
        (PROVIDER_EDIT_SHORT_DESCRIPTION_SUFFIX, 'description.split()|length < 7'),
        'Integration provider edit Hero description normalization',
    )
    descriptions: dict[str, str] = {}
    frontpage_count = 0
    for path in sorted(TEMPLATES.rglob('*.html')):
        if path in {PROVIDER_EDIT_HERO, PROVIDER_REGISTRATION_HERO, PROVIDER_FRONTPAGE_HERO}:
            continue
        source = _read(path)
        for match in PROVIDER_HERO_CALL_PATTERN.finditer(source):
            description = _normalize_description_text(match.group('description'))
            if not description:
                continue
            if match.group('kind') == 'edit':
                description = _effective_short_description(description, PROVIDER_EDIT_SHORT_DESCRIPTION_SUFFIX)
            line = source.count('\n', 0, match.start()) + 1
            owner = f'provider {match.group("kind")} {path.relative_to(ROOT)}:{line}'
            descriptions[owner] = description

        for import_match in PROVIDER_FRONTPAGE_IMPORT_PATTERN.finditer(source):
            alias = import_match.group('alias')
            call_pattern = re.compile(
                re.escape(alias) + r'\.hero\(\s*(?:[^,\n]+,\s*){3}(?P<quote>[\'\"])(?P<description>.*?)(?P=quote)\s*,',
                flags=re.DOTALL,
            )
            for match in call_pattern.finditer(source):
                description = _normalize_description_text(match.group('description'))
                if not description:
                    continue
                line = source.count('\n', 0, match.start()) + 1
                descriptions[f'provider frontpage {path.relative_to(ROOT)}:{line}'] = description
                frontpage_count += 1

    if not any(
        owner.startswith('provider edit ') or owner.startswith('provider registration ') for owner in descriptions
    ):
        raise AssertionError('Integration provider Hero: no static edit/registration descriptions discovered')
    if frontpage_count == 0:
        raise AssertionError('Integration provider frontpage Hero: no static descriptions discovered')
    return descriptions


def _integration_overview_descriptions() -> dict[str, str]:
    values = _local_jinja_literal_values(_read(INTEGRATION_OVERVIEW), 'description')
    if not values:
        raise AssertionError('Integration overview Hero: no static description source discovered')
    return {f'Integration overview:{index}': value for index, value in enumerate(values, start=1)}


def _clean_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _integration_domain_descriptions() -> dict[str, str]:
    taxonomy = _read(INTEGRATION_TAXONOMY)
    domains = taxonomy.split('\ncapabilities:', 1)[0]
    entries = re.finditer(
        r'(?ms)^- key: [^\n]+\n\s+label: (?P<label>[^\n]+)\n'
        r'\s+description: (?P<description>[^\n]+)',
        domains,
    )
    result = {
        f'Integration domain {_clean_yaml_scalar(match.group("label"))}': _clean_yaml_scalar(match.group('description'))
        for match in entries
    }
    if not result:
        raise AssertionError('Integration taxonomy: no Hero descriptions discovered')
    return result


def _static_string(node: ast.AST | None, *, owner: str) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise AssertionError(f'{owner}: Hero copy must be a static string literal')


def _reports_unavailable_descriptions() -> dict[str, str]:
    _require_tokens(
        _read(REPORTS_WEB),
        (REPORTS_UNAVAILABLE_SHORT_DESCRIPTION_SUFFIX, '_normalize_reports_unavailable_description'),
        'Reports unavailable Hero description normalization',
    )
    descriptions: dict[str, str] = {}
    for path in sorted((ROOT / 'app' / 'reports').rglob('*.py')):
        tree = ast.parse(_read(path), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            matched = (
                isinstance(function, ast.Name)
                and function.id == 'render_reports_unavailable'
                or isinstance(function, ast.Attribute)
                and function.attr == 'render_reports_unavailable'
            )
            if not matched:
                continue
            owner = f'reports unavailable {path.relative_to(ROOT)}:{node.lineno}'
            description_node = next(
                (keyword.value for keyword in node.keywords if keyword.arg == 'description'),
                None,
            )
            if description_node is None:
                raise AssertionError(f'{owner}: description is required')
            description = _static_string(description_node, owner=owner)
            descriptions[owner] = _effective_short_description(
                description,
                REPORTS_UNAVAILABLE_SHORT_DESCRIPTION_SUFFIX,
            )
    if not descriptions:
        raise AssertionError('Reports unavailable Hero: no static descriptions discovered')
    return descriptions


def _subscript_string_key(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Subscript):
        return None
    slice_node = node.slice
    if isinstance(slice_node, ast.Constant) and isinstance(slice_node.value, str):
        return slice_node.value
    return None


def _reports_page_subtitle_descriptions() -> dict[str, str]:
    descriptions: dict[str, str] = {}
    discovered_domains: set[str] = set()
    reports_root = ROOT / 'app' / 'reports'
    for domain in sorted(REPORTS_PAGE_SUBTITLE_DOMAINS):
        domain_root = reports_root / domain
        for path in sorted(domain_root.rglob('*.py')):
            tree = ast.parse(_read(path), filename=str(path))
            for node in ast.walk(tree):
                candidates: list[tuple[int, ast.AST]] = []
                if isinstance(node, ast.Dict):
                    candidates.extend(
                        (node.lineno, value)
                        for key, value in zip(node.keys, node.values, strict=True)
                        if isinstance(key, ast.Constant) and key.value == 'page_subtitle'
                    )
                elif isinstance(node, ast.Call):
                    if (
                        isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'setdefault'
                        and len(node.args) >= 2
                        and isinstance(node.args[0], ast.Constant)
                        and node.args[0].value == 'page_subtitle'
                    ):
                        candidates.append((node.lineno, node.args[1]))
                    candidates.extend(
                        (node.lineno, keyword.value) for keyword in node.keywords if keyword.arg == 'page_subtitle'
                    )
                elif isinstance(node, ast.Assign):
                    if any(_subscript_string_key(target) == 'page_subtitle' for target in node.targets):
                        candidates.append((node.lineno, node.value))
                elif isinstance(node, ast.AnnAssign):
                    if _subscript_string_key(node.target) == 'page_subtitle' and node.value is not None:
                        candidates.append((node.lineno, node.value))

                for lineno, value in candidates:
                    owner = f'reports {domain} Hero {path.relative_to(ROOT)}:{lineno}'
                    descriptions[owner] = _static_string(value, owner=owner)
                    discovered_domains.add(domain)

    missing = sorted(REPORTS_PAGE_SUBTITLE_DOMAINS - discovered_domains)
    if missing:
        raise AssertionError('Reports Hero page_subtitle authority missing for: ' + ', '.join(missing))
    return descriptions


def _object_storage_analytics_descriptions() -> dict[str, str]:
    tree = ast.parse(_read(OBJECT_STORAGE_ANALYTICS_PAGES), filename=str(OBJECT_STORAGE_ANALYTICS_PAGES))
    descriptions: dict[str, str] = {}
    discovered_keys: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if not any(isinstance(target, ast.Name) and target.id == 'PAGES' for target in targets):
            continue
        if not isinstance(node.value, ast.Dict):
            raise AssertionError('Object Storage Analytics PAGES must remain a static dictionary')
        for key_node, page_node in zip(node.value.keys, node.value.values, strict=True):
            if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
                raise AssertionError('Object Storage Analytics page keys must remain static strings')
            page_key = key_node.value
            if page_key not in OBJECT_STORAGE_ANALYTICS_PAGE_KEYS:
                continue
            if not isinstance(page_node, ast.Call) or len(page_node.args) < 2:
                raise AssertionError(f'Object Storage Analytics {page_key}: PageDefinition must own static description')
            owner = f'Object Storage Analytics {page_key}'
            descriptions[owner] = _static_string(page_node.args[1], owner=owner)
            discovered_keys.add(page_key)

    missing = sorted(OBJECT_STORAGE_ANALYTICS_PAGE_KEYS - discovered_keys)
    if missing:
        raise AssertionError('Object Storage Analytics Hero description authority missing for: ' + ', '.join(missing))
    return descriptions


def _registry_analytics_descriptions() -> dict[str, str]:
    """Audit every committed Registry Analytics Hero description from its source catalog."""
    tree = ast.parse(_read(REGISTRY_ANALYTICS_PAGES), filename=str(REGISTRY_ANALYTICS_PAGES))
    descriptions: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == '_REGISTRY_ANALYTICS_PAGE_DETAILS' for target in node.targets
        ):
            continue
        if not isinstance(node.value, ast.Dict):
            raise AssertionError('Registry Analytics page details must remain a static dictionary')
        for key_node, detail in zip(node.value.keys, node.value.values, strict=True):
            if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
                raise AssertionError('Registry Analytics page keys must remain static strings')
            key = key_node.value
            if key not in REGISTRY_ANALYTICS_PAGE_KEYS or key in descriptions:
                raise AssertionError(f'Registry Analytics unexpected or duplicate page key: {key}')
            if not isinstance(detail, ast.Tuple) or len(detail.elts) != 3:
                raise AssertionError(f'Registry Analytics {key}: static title, description, icon required')
            descriptions[key] = _static_string(detail.elts[1], owner=f'Registry Analytics {key}')
    if set(descriptions) != REGISTRY_ANALYTICS_PAGE_KEYS:
        raise AssertionError('Registry Analytics description catalog must cover all eight pages')
    return {f'Registry Analytics {key}': value for key, value in descriptions.items()}


def _materialization_route_descriptions() -> dict[str, str]:
    descriptions: dict[str, str] = {}
    for path in sorted(KUBERNETES_ANALYTICS_ROUTES.rglob('routes.py')):
        tree = ast.parse(_read(path), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if not any(isinstance(target, ast.Name) and target.id == '_PAGE' for target in targets):
                continue
            value = node.value
            if not isinstance(value, ast.Dict):
                raise AssertionError(f'{path.relative_to(ROOT)}:{node.lineno}: _PAGE must remain a static dictionary')
            for key, item in zip(value.keys, value.values, strict=True):
                if isinstance(key, ast.Constant) and key.value == 'description':
                    owner = f'materialization {path.relative_to(ROOT)}:{node.lineno}'
                    descriptions[owner] = _static_string(item, owner=owner)
    if not descriptions:
        raise AssertionError('Kubernetes Analytics materialization: no route-owned Hero descriptions discovered')
    return descriptions


def _effective_cluster_required_description(description: str) -> str:
    description = description.strip()
    if len(_description_words(description)) >= DESCRIPTION_MIN_WORDS:
        return description
    return f'{description.rstrip(".")} {CLUSTER_REQUIRED_CONTEXT_SUFFIX}'


def _cluster_required_descriptions() -> dict[str, str]:
    descriptions: dict[str, str] = {}
    for path in sorted((ROOT / 'app').rglob('*.py')):
        tree = ast.parse(_read(path), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            matched = (
                isinstance(function, ast.Name)
                and function.id == 'cluster_required'
                or isinstance(function, ast.Attribute)
                and function.attr == 'cluster_required'
            )
            if not matched:
                continue
            owner = f'{path.relative_to(ROOT)}:{node.lineno}'
            operation_node = (
                node.args[0]
                if node.args
                else next(
                    (keyword.value for keyword in node.keywords if keyword.arg == 'operation_label'),
                    None,
                )
            )
            operation = _static_string(operation_node, owner=owner)
            description_node = next(
                (keyword.value for keyword in node.keywords if keyword.arg == 'page_description'),
                None,
            )
            if description_node is None or (
                isinstance(description_node, ast.Constant) and description_node.value is None
            ):
                description = f'Review {operation} readiness for the selected cluster.'
            else:
                description = _static_string(description_node, owner=owner)
            descriptions[f'cluster_required {owner}'] = _effective_cluster_required_description(description)
    return descriptions


def _secrets_pki_workspace_descriptions() -> dict[str, str]:
    """Resolve each governed Hero sentence from static Secrets & PKI read models."""
    descriptions: dict[str, str] = {}
    for template, (source_path, name, required) in SECRETS_PKI_HERO_DESCRIPTION_SOURCES.items():
        owner = str(source_path.relative_to(ROOT))
        tree = ast.parse(_read(source_path), filename=str(source_path))
        definitions = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
        ]
        if len(definitions) != 1:
            raise AssertionError(f'{owner}: expected one static {name} Hero definition')
        try:
            workspaces = ast.literal_eval(definitions[0])
        except (ValueError, TypeError, SyntaxError) as exc:
            raise AssertionError(f'{owner}: {name} Hero definitions must be static literals') from exc
        if not isinstance(workspaces, dict) or set(workspaces) != required:
            raise AssertionError(f'{owner}: {name} Hero workspace keys must be {sorted(required)}')
        if '{{ description }}' not in _read(template):
            raise AssertionError(f'{template.relative_to(ROOT)}: missing governed Hero description binding')
        for workspace, record in workspaces.items():
            if name == '_WORKSPACES' and isinstance(record, dict):
                description = record.get('description')
            elif name == '_PAGE' and isinstance(record, tuple) and len(record) == 3:
                description = record[1]
            else:
                raise AssertionError(f'{owner}:{workspace}: invalid static Hero description record')
            if not isinstance(description, str) or not description.strip():
                raise AssertionError(f'{owner}:{workspace}: missing static Hero description')
            descriptions[f'{owner}:{workspace}'] = _normalize_description_text(description)
    return descriptions


def _verify_description_budgets(primitive_shells: list[Path], profile_templates: list[Path]) -> int:
    descriptions = _literal_hero_descriptions(primitive_shells)
    descriptions.update(_dashboard_descriptions(profile_templates))
    descriptions.update(_provider_component_descriptions())
    descriptions.update(_integration_overview_descriptions())
    descriptions.update(_integration_domain_descriptions())
    descriptions.update(_reports_unavailable_descriptions())
    descriptions.update(_reports_page_subtitle_descriptions())
    descriptions.update(_object_storage_analytics_descriptions())
    descriptions.update(_registry_analytics_descriptions())
    descriptions.update(_materialization_route_descriptions())
    descriptions.update(_cluster_required_descriptions())
    descriptions.update(_secrets_pki_workspace_descriptions())
    failures: list[str] = []
    for owner, description in descriptions.items():
        try:
            _validate_description_budget(description, owner=owner)
        except AssertionError as exc:
            failures.append(str(exc))
    if failures:
        raise AssertionError('Hero description budget violations:\n- ' + '\n- '.join(failures))
    return len(descriptions)


def _verify_primitive_shell(path: Path) -> None:
    source = _read(path)
    relative = path.relative_to(ROOT)
    _require_tokens(
        source,
        (
            'import "components/page_hero.html" as page_hero',
            'page_hero.shell_classes()',
            'page_hero.layout_classes()',
            'page_hero.content_classes()',
            'page_hero.intro(',
            'page_hero.title_classes()',
            'page_hero.description_classes()',
        ),
        str(relative),
    )
    if 'text-[13px]' in source or 'text-[15px]' in source:
        raise AssertionError(f'{relative}: arbitrary Hero typography is prohibited')
    for macro in REMOVED_MACROS:
        if f'page_hero.{macro}(' in source:
            raise AssertionError(f'{relative}: references removed Hero macro {macro}()')


def _verify_blocked_context_ownership() -> None:
    prerequisite_wrappers = (
        TEMPLATES / 'components' / 'cluster' / '_hero_blocked_context.html',
        TEMPLATES / 'storage' / 'object_storage' / 'inventory' / 'components' / '_hero_blocked_context.html',
    )
    analytics_wrappers = (
        TEMPLATES / 'kubernetes' / 'analytics' / 'components' / '_blocked_posture.html',
        TEMPLATES / 'storage' / 'object_storage' / 'analytics' / 'partials' / '_hero_blocked_posture.html',
    )
    shared_context = _read(TEMPLATES / 'components' / 'provider_prerequisite' / '_hero_context.html')
    if 'page_hero.blocked_context_body(' not in shared_context:
        raise AssertionError('Shared provider prerequisite Hero context must use blocked_context_body()')

    for path in prerequisite_wrappers:
        source = _read(path)
        relative = path.relative_to(ROOT)
        if 'components/provider_prerequisite/_hero_context.html' not in source:
            raise AssertionError(f'{relative}: provider prerequisite Hero must delegate to the shared context owner')
        if 'page_hero.blocked_context_body(' in source:
            raise AssertionError(f'{relative}: provider prerequisite wrapper must not own blocked Hero geometry')
        if 'page_hero.context_panel_classes()' in source:
            raise AssertionError(f'{relative}: blocked wrapper must not own context geometry')

    for path in analytics_wrappers:
        source = _read(path)
        relative = path.relative_to(ROOT)
        if (
            'page_hero.blocked_context_body(' not in source
            and 'components/provider_prerequisite/_hero_context.html' not in source
        ):
            raise AssertionError(f'{relative}: Analytics blocked Hero must use a canonical blocked context owner')
        if 'page_hero.context_panel_classes()' in source:
            raise AssertionError(f'{relative}: blocked wrapper must not own context geometry')


def _verify_analytics_metadata_ownership() -> None:
    for path in (*KUBERNETES_ANALYTICS_HEROES, OBJECT_STORAGE_ANALYTICS_HERO):
        source = _read(path)
        relative = path.relative_to(ROOT)
        if 'page_hero.analytics_metadata(' not in source:
            raise AssertionError(f'{relative}: Analytics Hero must use analytics_metadata()')
        if 'page_hero.metadata_row_classes()' in source:
            raise AssertionError(f'{relative}: Analytics Hero must not own metadata geometry')
    object_storage = _read(OBJECT_STORAGE_ANALYTICS_HERO)
    expected = r"evidence_label\s*=\s*['\"]Committed Snapshot Boundary['\"]"
    if not re.search(expected, object_storage):
        raise AssertionError('Object Storage Analytics evidence label must be Committed Snapshot Boundary')
    if '{% if inventory_observed_at %}' in object_storage:
        raise AssertionError('Object Storage Analytics metadata must not depend on observation time')


def _verify_bounded_hero_metadata(source: str, *, owner: str, expected_slots: int = 3) -> None:
    """Reject unbounded metadata in a three-slot compatibility Hero consumer."""
    match = re.search(
        r'<div class="\{\{\s*page_hero\.metadata_row_classes\(\)\s*\}\}">(?P<items>.*?)</div>',
        source,
        flags=re.DOTALL,
    )
    if match is None:
        raise AssertionError(f'{owner}: missing canonical metadata row')
    items = match.group('items')
    if re.search(r'{%\s*(?:for|if|elif)\b', items):
        raise AssertionError(f'{owner}: unbounded/conditional metadata is not an approved three-slot role')
    count = len(re.findall(r'{{\s*page_hero\.meta_label\(', items))
    if count != expected_slots:
        raise AssertionError(f'{owner}: expected {expected_slots} stable Hero metadata slots, got {count}')


def _verify_notification_channels_hero_metadata() -> None:
    source = _read(NOTIFICATION_CHANNELS_HERO)
    owner = str(NOTIFICATION_CHANNELS_HERO.relative_to(ROOT))
    _verify_bounded_hero_metadata(source, owner=owner)
    catalog = _read(NOTIFICATION_CHANNELS_CATALOG)
    if (
        '{% for provider in payload.providers %}' not in catalog
        or '{{ provider.label }}' not in catalog
        or '{{ provider.description }}' not in catalog
        or 'table_label.status_label(provider.status, provider.tone' not in catalog
        or 'Open {{ provider.label }} setup guide' not in catalog
    ):
        raise AssertionError(f'{owner}: complete provider catalog must remain in the Channels workspace')


def _verify_operational_metadata_state_contract() -> None:
    hero = _read(HERO)
    _require_tokens(
        hero,
        (
            'macro persistent_metadata(',
            'data-kaori-hero-metadata',
            'data-kaori-hero-metadata-policy="persistent"',
            'persistent_metadata(metadata)',
            'persistent_metadata(analytics_items)',
        ),
        'Hero persistent metadata renderer',
    )
    for path in (*KUBERNETES_ANALYTICS_HEROES, OBJECT_STORAGE_ANALYTICS_HERO):
        source = _read(path)
        relative = path.relative_to(ROOT)
        if 'page_hero.analytics_metadata(' not in source:
            raise AssertionError(f'{relative}: Analytics metadata must use persistent renderer')
        blocker_start = source.find('{% if dependency_blocker %}')
        if blocker_start < 0:
            continue
        blocker_end = source.find('{% endif %}', blocker_start)
        metadata_call = source.find('page_hero.analytics_metadata(')
        if blocker_end >= 0 and 0 <= metadata_call < blocker_end:
            raise AssertionError(f'{relative}: blocked readiness must be additive to metadata')

    blocked = _read(KUBERNETES_ANALYTICS_BLOCKED_HERO)
    _require_tokens(
        blocked,
        ('page_hero.analytics_metadata(', 'materialization_metadata'),
        'Generic Kubernetes Analytics blocked Hero',
    )
    presentation = _read(KUBERNETES_ANALYTICS_MATERIALIZATION_PRESENTATION)
    _require_tokens(
        presentation,
        (
            "'materialization_metadata': {",
            "'No Cluster Selected'",
            "'Blocked Readiness'",
        ),
        'Generic Kubernetes Analytics blocked metadata context',
    )


def _verify_dashboard_profile() -> None:
    dashboards = (
        TEMPLATES / 'kubernetes' / 'dashboard' / 'partials' / '_hero.html',
        TEMPLATES / 'storage' / 'object_storage' / 'dashboard' / 'partials' / '_hero.html',
    )
    for path in dashboards:
        source = _read(path)
        relative = path.relative_to(ROOT)
        _require_tokens(
            source,
            ('page_hero.operational_dashboard(', "'Committed Snapshots'"),
            str(relative),
        )
        for local in (
            'page_hero.shell_classes()',
            'page_hero.layout_classes()',
            'page_hero.context_panel_classes()',
        ):
            if local in source:
                raise AssertionError(f'{relative}: dashboard profile must not assemble {local}')


def _verify_registry_blocked_hero_actions() -> None:
    """Keep Registry prerequisite remediation in the below-Hero blocker."""

    hero = _read(HERO)
    for token in (
        'blocked=false, blocked_info=',
        '{% if blocked %}',
        'blocked_context_body(eyebrow_label,',
        '{% else %}',
        'context_card_body(eyebrow_label,',
    ):
        if token not in hero:
            raise AssertionError(f'Shared Hero context-card blocked contract missing: {token}')

    registry_contexts = {
        'artifact_registry/partials/_inventory_overview.html': ('inventory.setup.is_blocked', 1),
        'artifact_registry/partials/_inventory_workspace.html': ('inventory.setup.is_blocked', 1),
        'artifact_registry/partials/_security_workspace.html': (
            'security.setup_blocked or security.inventory_required',
            2,
        ),
        'artifact_registry/partials/_security_overview.html': (
            'security.setup_blocked or security.inventory_required',
            1,
        ),
        'artifact_registry/partials/_runtime_workspace.html': ('runtime.setup.is_blocked', 1),
        'artifact_registry/partials/_governance_workspace.html': ('governance.setup.is_blocked', 1),
        'artifact_registry/analytics.html': ('analytics.setup.is_blocked', 1),
    }
    for relative, (predicate, expected_count) in registry_contexts.items():
        source = _read(TEMPLATES / relative)
        calls = re.findall(r'page_hero\.context_card\((.*?)\)\s*}}', source, re.DOTALL)
        if len(calls) != expected_count:
            raise AssertionError(f'{relative}: expected {expected_count} Hero context-card calls, got {len(calls)}')
        for call in calls:
            if f'blocked={predicate}' not in call or 'blocked_info=' not in call:
                raise AssertionError(
                    f'{relative}: each Hero context must delegate blocked state to the shared renderer'
                )

    # Ensure an added Registry consumer cannot bypass this verifier.
    for path in (TEMPLATES / 'artifact_registry').rglob('*.html'):
        source = _read(path)
        if (
            'page_hero.context_card(' in source
            and 'artifact_registry/components/_setup_blocker.html' in source
            and str(path.relative_to(TEMPLATES)) not in registry_contexts
        ):
            raise AssertionError(f'{path.relative_to(ROOT)}: unregistered blocked Hero context')

    blocker = _read(TEMPLATES / 'artifact_registry/components/_setup_blocker.html')
    if 'components/provider_prerequisite/_setup_blocker.html' not in blocker:
        raise AssertionError('Registry setup blocker must reuse canonical provider prerequisite')

    overview = _read(TEMPLATES / 'artifact_registry/partials/_overview_hero.html')
    if "dashboard_state = 'blocked' if overview.setup.is_blocked else 'normal'" not in overview:
        raise AssertionError('Registry Overview blocked Dashboard reference must remain unchanged')

    standard = _read(ROOT / 'docs/design/components/PROVIDER_PREREQUISITE.md')
    if 'set `blocked=true`' not in standard:
        raise AssertionError('Provider prerequisite standard must lock blocked Hero CTA suppression')


def _verify_secrets_pki_missing_vault_source_prerequisites() -> None:
    """Enforce fail-closed Vault prerequisites using the current qualified-evidence gates."""
    for name, section, guard, authority, expected_title in (
        (
            'inventory',
            'Committed Inventory Coverage',
            'inventory_unqualified',
            'not summary.has_evidence',
            'Vault Source Required',
        ),
        (
            'lifecycle',
            'Version Lifecycle',
            'lifecycle_unqualified',
            "not lifecycle_kv2_qualified and pki_validity.status != 'ready'",
            'Vault Lifecycle Source Required',
        ),
    ):
        source = _read(TEMPLATES / f'secrets_pki/{name}.html')
        owner = f'Secrets & PKI {name} missing-source readiness'
        if f'{{% set {guard} = {authority} %}}' not in source:
            raise AssertionError(f'{owner}: qualified evidence must own blocked state')
        if source.count(f'{{% if {guard} %}}') != 2:
            raise AssertionError(f'{owner}: both Hero and body require the same blocked gate')
        if 'not summary.provider_count' not in source or expected_title not in source:
            raise AssertionError(f'{owner}: missing-source prerequisite or operator title')
        hero, body = source.split('</section>', 1)
        if 'page_hero.blocked_context_body(' not in hero:
            raise AssertionError(f'{owner}: blocked Hero must reuse canonical renderer')
        if 'page_hero.context_panel_classes()' not in hero.split('{% else %}', 1)[-1]:
            raise AssertionError(f'{owner}: integrated/qualified Hero context must remain available')
        if "'Blocked', 'warning'" not in hero:
            raise AssertionError(f'{owner}: missing explicit blocked Hero state')

        branch = re.search(
            r'{%\s*if ' + re.escape(guard) + r'\s*%}(?P<blocked>.*?){%\s*else\s*%}',
            body,
            re.S,
        )
        if not branch:
            raise AssertionError(f'{owner}: missing canonical no-source body branch')
        blocked = branch.group('blocked')
        if '{% include "components/states/_blocked_state.html" %}' not in blocked:
            raise AssertionError(f'{owner}: use the shared blocked prerequisite component')
        if '_empty_state.html' in blocked or 'metric_card.render(' in blocked:
            raise AssertionError(f'{owner}: do not expose false-zero metrics or empty panels')
        for required in (
            'blocked_state_steps',
            'blocked_state_title',
            'blocked_state_action_url',
            'blocked_state_action_label',
            'blocked_state_permission_granted',
            'blocked_state_show_admin_required = not blocked_state_permission_granted',
        ):
            if required not in blocked:
                raise AssertionError(f'{owner}: missing prerequisite or authorization: {required}')
        if "url_for('vault.index') if can_manage_integrations" not in source:
            raise AssertionError(f'{owner}: missing RBAC-scoped Vault configuration action')
        if source.index(section) < source.index('{% else %}', source.index('</section>')):
            raise AssertionError(f'{owner}: operational evidence cannot precede the no-source blocker')
        if not source.rstrip().endswith('{% endif %}\n    </div>\n{% endblock dashboard_content %}'):
            raise AssertionError(f'{owner}: guard the entire operational evidence workspace')

    routes = _read(ROOT / 'app/secrets_pki/routes.py')
    lifecycle = routes.split('def lifecycle() -> ResponseReturnValue:', 1)[-1]
    if 'summary=build_secrets_pki_operational_summary()' not in lifecycle:
        raise AssertionError('Lifecycle must use the existing committed Vault source authority')
    if "can_manage_integrations=current_user.has_permission('integrations.manage')" not in lifecycle:
        raise AssertionError('Lifecycle prerequisite action must preserve permission ownership')


def _verify_secrets_pki_overview_blocked_dashboard() -> None:
    """Retain five concise evidence-specific blockers and shared, permissioned UI."""
    overview = _read(TEMPLATES / 'secrets_pki/overview.html')
    owner = 'Secrets & PKI Overview blocked Dashboard'
    if 'page_hero.operational_dashboard(' not in overview:
        raise AssertionError(f'{owner}: canonical shared Dashboard Hero is required')
    if 'blocked_info=inventory_blocker_info' not in overview:
        raise AssertionError(f'{owner}: blocked Dashboard must consume current evidence-specific guidance')
    copies = re.findall(r'{%\s*set inventory_blocker_info = "([^"]+)"\s*%}', overview)
    if len(copies) != 5 or any(len(copy) > 52 or '\n' in copy for copy in copies):
        raise AssertionError(f'{owner}: compact Hero info exceeds one-line copy budget')
    if any('Vault' not in copy and 'KV v2' not in copy for copy in copies):
        raise AssertionError(f'{owner}: each compact Hero copy must retain Vault/KV v2 qualification')
    branch = re.search(
        r'{%\s*if not summary\.has_evidence\s*%}(?P<body>.*?){%\s*else\s*%}',
        overview,
        re.S,
    )
    if not branch:
        raise AssertionError(f'{owner}: missing explicit blocked prerequisite branch')
    blocked = branch.group('body')
    if '{% include "components/states/_blocked_state.html" %}' not in blocked:
        raise AssertionError(f'{owner}: prerequisite must use canonical _blocked_state.html')
    if '_empty_state.html' in blocked or 'empty_state_variant' in blocked:
        raise AssertionError(f'{owner}: missing prerequisite cannot use dashed empty-state panel')
    for required in (
        'blocked_state_steps',
        'blocked_state_title',
        'blocked_state_action_url = inventory_blocker_action_url',
        'blocked_state_permission_granted = inventory_blocker_action_url is not none',
        'blocked_state_show_admin_required = not blocked_state_permission_granted',
    ):
        if required not in blocked:
            raise AssertionError(f'{owner}: missing setup/evidence/permission contract: {required}')
    for required in (
        'Approve KV v2 metadata mounts',
        'Run secrets_pki.inventory.sync and verify its committed evidence',
        'missing evidence is not zero Secrets.',
        "url_for('vault.index') if can_manage_integrations else none",
    ):
        if required not in overview:
            raise AssertionError(f'{owner}: missing setup/evidence/permission contract: {required}')


def _verify_secrets_pki_lifecycle_compact_hero() -> None:
    """Guard the approved 1440px compact copy and route-level navigation owner."""
    lifecycle = _read(TEMPLATES / 'secrets_pki/lifecycle.html')
    peers = _read(TEMPLATES / 'secrets_pki/operational_evidence_workspace.html')
    navigation = _read(TEMPLATES / 'secrets_pki/_lifecycle_navigation.html')
    owner = 'Secrets & PKI Lifecycle compact Hero'
    navigation_call = re.search(r"""lifecycle_navigation\.render\(\s*(['"])lifecycle\1\s*\)""", lifecycle)
    if navigation_call is None:
        raise AssertionError(f'{owner}: Lifecycle must render shared peer navigation above Hero')
    if 'lifecycle_navigation.render(workspace)' not in peers:
        raise AssertionError(f'{owner}: peer workspaces must render shared navigation')
    if 'workspace_tabs.render_navigation(' not in navigation:
        raise AssertionError(f'{owner}: raw links cannot replace shared Integrated Workspace Tabs')
    for key in ('lifecycle', 'leases', 'consumers', 'governance'):
        if f"('{key}'," not in navigation or f"url_for('secrets_pki.{key}')" not in navigation:
            raise AssertionError(f'{owner}: missing URL-owned peer: {key}')
    if navigation_call.start() > lifecycle.index('page_hero.shell_classes()'):
        raise AssertionError(f'{owner}: peer navigation must appear above Hero')
    if peers.index('lifecycle_navigation.render(workspace)') > peers.index('page_hero.shell_classes()'):
        raise AssertionError(f'{owner}: peer workspace navigation must appear above Hero')
    for source in (lifecycle, peers):
        if re.search(r'<nav\s+class="flex flex-wrap gap-', source):
            raise AssertionError(f'{owner}: page-local raw peer navigation is forbidden')

    if "context_header_status('KV v2 Evidence', 'Lifecycle Qualification', kv2_hero_label" not in lifecycle:
        raise AssertionError(f'{owner}: KV v2 Hero must not expose unbounded source labels')
    if "pki_hero_label, 'Opted-in public certificates'" not in lifecycle:
        raise AssertionError(f'{owner}: PKI Hero must not expose unbounded source labels')
    if '{{ pki_validity.label }}' not in lifecycle or '{{ kv2_version_posture.label }}' not in lifecycle:
        raise AssertionError(f'{owner}: preserve complete source diagnostics below Hero')

    pki_mapping = re.search(r'{%\s*set pki_hero_label\s*=\s*\{(?P<mapping>.*?)\}\.get\(', lifecycle, re.S)
    if not pki_mapping:
        raise AssertionError(f'{owner}: missing bounded PKI display mapping')
    compact_labels = re.findall(r"'[a-z_]+':\s*'([^']+)'", pki_mapping.group('mapping'))
    if len(compact_labels) != 5 or any(len(label) > 28 for label in compact_labels):
        raise AssertionError(f'{owner}: PKI Hero status must be concise at 1440px')
    kv2_mapping = re.search(r'{%\s*set kv2_hero_label\s*=\s*\{(?P<mapping>.*?)\}\.get\(', lifecycle, re.S)
    if not kv2_mapping:
        raise AssertionError(f'{owner}: missing bounded KV v2 display mapping')
    kv2_labels = re.findall(r"'[a-z_]+':\s*'([^']+)'", kv2_mapping.group('mapping'))
    kv2_default = re.search(r"\}\.get\(kv2_version_posture\.status,\s*'([^']+)'\)", lifecycle)
    if len(kv2_labels) != 3 or not kv2_default:
        raise AssertionError(f'{owner}: expected qualified, empty, incomplete and blocked KV v2 summaries')
    if any(len(value) > 28 for value in (*kv2_labels, kv2_default.group(1))):
        raise AssertionError(f'{owner}: KV v2 Hero heading must be concise at 1440px')

    info = re.search(r"page_hero\.context_info\('shield-alert',\s*'([^']+)'\s*\)", lifecycle)
    if not info or len(info.group(1)) > 68 or '\n' in info.group(1):
        raise AssertionError(f'{owner}: evidence note must be a concise one-line candidate')
    if 'Missing evidence is not zero' not in info.group(1) or 'TLS delivery' not in info.group(1):
        raise AssertionError(f'{owner}: compact note must preserve evidence and delivery limitations')


def _verify_hero_context_semantics() -> None:
    """Lock shared accessory and known destination semantics during scoped migration."""
    hero = _read(HERO)
    standard = _read(STANDARD)
    for accessory in ('status', 'context', 'action'):
        _require_tokens(
            hero,
            (f'data-kaori-hero-header-accessory="{accessory}"',),
            'Hero accessory registry',
        )
    expected = {
        'integrations.kubernetes': 'Open Cluster Integrations',
        'integrations.storage': 'Open Storage Integrations',
        'integrations.registry': 'Open Registry Integrations',
        'integrations.source_control': 'Open Source Control Integrations',
        'integrations.secrets_management': 'Open Secrets & PKI Integrations',
        'vault.index': 'Open Vault Integrations',
        'integrations.ansible': 'Open Ansible Integrations',
        'integrations.observability': 'Open Observability Integrations',
        'integrations.metrics_sources': 'Open Metrics Source Integrations',
        'integrations.alertmanager': 'Open Alertmanager Integrations',
        'notification_channels.index': 'Open Notification Channels',
    }
    start = hero.index('{% macro integration_navigation_label(endpoint)')
    end = hero.index('{% macro context_header(', start)
    registry = hero[start:end]
    actual = dict(re.findall(r"'([a-z_.]+)':\s*'([^']+)'", registry))
    if actual != expected:
        raise AssertionError('Hero Integration CTA registry does not match approved exact destinations')
    for endpoint, label in expected.items():
        _require_tokens(standard, (f'| {endpoint} | {label} |',), 'Hero CTA documentation')
    _require_tokens(
        registry,
        (
            '{% if permitted and label %}',
            'url_for(endpoint)',
            'data-kaori-hero-cta="integration-navigation"',
            'data-kaori-hero-cta-endpoint="{{ endpoint }}"',
            'plug-zap',
            'context_single_action_classes()',
        ),
        'Hero Integration CTA renderer',
    )
    automation = _read(TEMPLATES / 'infrastructure_automation' / '_hero.html')
    _require_tokens(
        automation,
        (
            "context_header_status('Automation Control Plane', 'Execution Boundary', 'Not Admitted', 'warning')",
            "context_metric('shield-check', 'Approval', 'Required'",
            "integration_navigation('integrations.ansible', permitted=true)",
            '{% if total_connections == 0 %}',
            "context_info('info', 'Register a source connection to begin.')",
        ),
        'Infrastructure Automation Hero semantic pilot',
    )
    for retired in ('Manage Integrations', 'ansible_new_connection'):
        if retired in automation:
            raise AssertionError(f'Infrastructure Automation Hero repeats or mislabels setup CTA: {retired}')


def _verify_migrated_integration_navigation() -> None:
    """Keep the first domain batch on the shared exact-destination contract."""
    permission_guard = (
        "integration_permitted=current_user.is_authenticated and current_user.has_permission('integrations.manage')"
    )
    consumers = {
        'storage/object_storage/dashboard/partials/_hero.html': 'integrations.storage',
        'storage/object_storage/inventory/overview/partials/_hero.html': 'integrations.storage',
        'storage/object_storage/inventory/systems/partials/_hero.html': 'integrations.storage',
        'source_control/overview.html': 'integrations.source_control',
        'source_control/repositories.html': 'integrations.source_control',
        'source_control/analytics.html': 'integrations.source_control',
    }
    for relative, endpoint in consumers.items():
        source = _read(TEMPLATES / relative)
        _require_tokens(
            source,
            (
                f"integration_endpoint='{endpoint}'",
                permission_guard,
            ),
            relative,
        )
        for retired in (
            'Manage Storage',
            'Open Object Storage Integrations',
            'Manage GitHub Integrations',
            'Manage Source Control Integrations',
        ):
            if retired in source:
                raise AssertionError(f'{relative}: retired Integration CTA {retired}')
    storage_analytics = _read(TEMPLATES / 'storage/object_storage/analytics/partials/_hero_posture.html')
    _require_tokens(
        storage_analytics,
        (
            "'Open Storage Inventory'",
            "url_for('object_storage_inventory.overview')",
            'integration_endpoint=alert_action_endpoint',
            (
                "'integrations.alertmanager' if alert_source.resolved_source == 'alertmanager' "
                "else 'integrations.metrics_sources'"
            ),
            permission_guard,
        ),
        'Storage Analytics Hero destination ownership',
    )
    if 'Manage Object Storage' in storage_analytics or 'Review Alert Source' in storage_analytics:
        raise AssertionError('Storage Analytics Hero must distinguish Inventory and Integration navigation')


def _verify_kubernetes_hero_navigation() -> None:
    """Protect the migrated Kubernetes Hero families from local CTA drift."""
    consumers = (
        'dashboard/partials/_hero.html',
        'inventory/overview/partials/_hero.html',
        'inventory/nodes/partials/_hero.html',
        'inventory/pods/partials/_hero.html',
        'inventory/workloads/partials/_hero.html',
        'inventory/namespaces/partials/_hero.html',
        'inventory/services/partials/_hero.html',
        'inventory/ingresses/partials/_hero.html',
        'inventory/configuration/partials/_hero.html',
        'inventory/storage/partials/_hero.html',
        'operations/configmaps/index.html',
        'operations/secrets/index.html',
        'operations/overview.html',
        'governance/overview/index.html',
        'governance/tls_certificates/partials/_hero.html',
        'tenant/base.html',
        'analytics/overview/partials/_hero_posture.html',
        'analytics/alerts/partials/_hero.html',
        'analytics/capacity/partials/_hero.html',
        'analytics/forecast/partials/_hero.html',
        'analytics/storage/partials/_hero.html',
        'analytics/top_consumers/partials/_hero.html',
        'analytics/utilization/partials/_hero.html',
        'analytics/workload/partials/_hero.html',
        'governance/internal_certificates/index.html',
    )
    for relative in consumers:
        source = _read(TEMPLATES / 'kubernetes' / relative)
        _require_tokens(
            source,
            (
                "integration_endpoint='integrations.kubernetes'",
                "current_user.has_permission('integrations.manage')",
            ),
            relative,
        )
    topology = _read(TEMPLATES / 'kubernetes/inventory/topology/partials/_hero.html')
    _require_tokens(topology, ("page_hero.integration_navigation('integrations.kubernetes'",), 'Topology Hero')
    tenant = _read(TEMPLATES / 'kubernetes/tenant/base.html')
    if 'Review Cluster Integrations' in tenant:
        raise AssertionError('Tenant Hero must use the canonical cluster Integration navigation label')


def _verify_registry_and_secrets_hero_semantics() -> None:
    consumers = (
        'artifact_registry/partials/_overview_hero.html',
        'artifact_registry/partials/_inventory_overview.html',
        'artifact_registry/partials/_inventory_workspace.html',
        'artifact_registry/partials/_security_workspace.html',
        'artifact_registry/partials/_governance_workspace.html',
        'artifact_registry/analytics.html',
    )
    for relative in consumers:
        _require_tokens(
            _read(TEMPLATES / relative),
            ("integration_endpoint='integrations.registry'", "current_user.has_permission('integrations.manage')"),
            relative,
        )
    for relative, token in (
        ('secrets_pki/overview.html', "integration_endpoint='vault.index' if can_manage_integrations else none"),
        ('secrets_pki/inventory.html', "context_header_status('Inventory Readiness', 'Committed Evidence'"),
        ('secrets_pki/lifecycle.html', "context_header_status('KV v2 Evidence', 'Lifecycle Qualification'"),
        ('secrets_pki/analytics/certificates.html', "context_header_status('Evidence Readiness', 'PKI Qualification'"),
        ('intelligence/partials/_alert_intelligence_page.html', "integration_endpoint='notification_channels.index'"),
    ):
        _require_tokens(_read(TEMPLATES / relative), (token,), relative)


def _verify_integration_hero_accessories() -> None:
    consumers = {
        'integrations/components/_provider_frontpage.html': 'page_hero.context_status_badge(posture_status',
        'integrations/components/_provider_registration_hero.html': "page_hero.context_status_badge('Draft', 'unknown')",
        'integrations/components/_provider_edit_hero.html': 'integration_hero_status(readiness',
        'integrations/domain.html': 'page_hero.context_status_badge(posture_label',
        'integrations/partials/_hero.html': 'page_hero.context_status_badge(portfolio_status',
    }
    for relative, token in consumers.items():
        _require_tokens(_read(TEMPLATES / relative), (token,), relative)
    detail = _read(TEMPLATES / 'integrations/components/_provider_detail_posture.html')
    if detail.count('page_hero.context_status_badge(source_posture,') != 2:
        raise AssertionError('Integration detail initial and OOB Hero posture must share the same badge')
    adapter = _read(TEMPLATES / 'integrations/components/_semantic_status.html')
    _require_tokens(
        adapter,
        ('macro integration_hero_status(', 'table_label.semantic_tone(value)', 'page_hero.context_status_badge(label,'),
        'Integration Hero status adapter',
    )


def _verify_remaining_context_exceptions() -> None:
    admin = _read(TEMPLATES / 'platform_operations/kubernetes/index.html')
    oob = _read(TEMPLATES / 'platform_operations/kubernetes/_summary_oob.html')
    for source in (admin, oob):
        _require_tokens(
            source,
            (
                'id="kubernetes-admin-context-status"',
                'page_hero.context_status_badge(administration_status_label, administration_status_tone)',
            ),
            'Kubernetes Administration Hero status',
        )
    _require_tokens(
        _read(TEMPLATES / 'settings/account/partials/_hero.html'),
        ("context_header_status('Account Posture'", 'current_user.account_is_active', "'Personal Account'"),
        'Account Hero lifecycle status',
    )
    _require_tokens(
        _read(TEMPLATES / 'integrations/secrets_management/openbao/detail.html'),
        (
            'page_hero.context_card(',
            'row.integration_instance.readiness_status',
            "'Credential Authority', 'Pending'",
            "url_for('openbao.index')",
        ),
        'OpenBao committed connection context',
    )


def _hero_context_census() -> list[dict[str, object]]:
    """Discover source candidates, not active routes or evaluated permissions."""
    records: list[dict[str, object]] = []
    context_pattern = re.compile(
        r'page_hero\.(shell_classes|operational_dashboard|context_card_body|context_card|'
        r'blocked_context_body|context_header_status|context_header_action|context_header|'
        r'context_status_badge|context_icon_box|context_icon_classes|context_action_icon_box|'
        r'integration_navigation)\s*\('
    )
    wrapper_pattern = re.compile(
        r'integrations/components/_provider_(?:frontpage|detail_posture|edit_hero|registration_hero)\.html'
    )
    destination_pattern = re.compile(
        r"""url_for\(\s*['"]((?:integrations|vault|openbao|notification_channels)\.[a-z_]+)['"]"""
    )
    explicit_pattern = re.compile(r"""integration_endpoint\s*=\s*['"]([a-z_.]+)['"]""")
    for path in sorted(TEMPLATES.rglob('*.html')):
        if path == HERO:
            continue
        source = _read(path)
        calls = [
            {'macro': match.group(1), 'line': source.count('\n', 0, match.start()) + 1}
            for match in context_pattern.finditer(source)
        ]
        wrappers = sorted(set(wrapper_pattern.findall(source)))
        if not calls and not wrappers:
            continue
        explicit = sorted(set(explicit_pattern.findall(source)))
        destinations = sorted(set(destination_pattern.findall(source)))
        direct = [call for call in calls if call['macro'] == 'integration_navigation']
        records.append(
            {
                'template': path.relative_to(ROOT).as_posix(),
                'calls': calls,
                'shared_wrappers': wrappers,
                'integration_url_candidates': destinations,
                'explicit_integration_endpoints': explicit,
                'explicit_endpoint_expression': 'integration_endpoint=' in source,
                'declared_permission_expression': 'integration_permitted=' in source or 'permitted=' in source,
                'review_raw_or_indirect_destination': bool(destinations and not explicit and not direct),
            }
        )
    return records


def verify() -> None:
    hero = _read(HERO)
    standard = _read(STANDARD)
    dark_standard = _read(DARK_STANDARD)
    analytics_standard = _read(ANALYTICS_STANDARD)
    dashboard_standard = _read(DASHBOARD_STANDARD)

    implementation_tokens = (
        'sm:min-h-[15.5rem]',
        'lg:min-h-[17.5rem]',
        'xl:grid-cols-12',
        'xl:col-span-7',
        'xl:col-span-5',
        'kaori-hero-shell',
        'kaori-hero-panel',
        'metrics[:2]',
        'metadata[:3]',
        'data-kaori-hero-profile="operational-dashboard"',
        'data-kaori-hero-state="{{ state }}"',
        'data-kaori-hero-metadata-policy="persistent"',
        'data-kaori-analytics-metadata',
        'text-2xl font-bold leading-8',
        'sm:text-4xl sm:leading-10',
        'max-w-[44rem] text-sm font-normal leading-6',
        'sm:text-base sm:leading-7',
        'kaori-hero-description',
        'grid grid-cols-1 gap-2',
        'sm:grid-cols-2 sm:auto-rows-fr',
        'sm:[&>*:nth-child(n+2)]:block',
        'sm:[&>*:nth-child(n+2)]:inline-flex',
        'data-kaori-hero-leading-icon',
        'data-kaori-hero-context-metric',
        'data-kaori-hero-metadata-item',
    )
    _require_tokens(hero, implementation_tokens, 'page_hero implementation')

    macros = _macro_names(hero)
    missing_macros = sorted(set(REQUIRED_MACROS) - macros)
    if missing_macros:
        raise AssertionError('page_hero implementation: missing macros: ' + ', '.join(missing_macros))
    present_removed = sorted(set(REMOVED_MACROS) & macros)
    if present_removed:
        raise AssertionError('page_hero implementation: removed macros exist: ' + ', '.join(present_removed))

    _require_tokens(
        standard,
        (
            '# KAORI Hero Component Standard v1.9',
            'Hero Profile',
            'Hero State',
            'Eyebrow = where / domain context',
            'Rejected semantic duplication',
            'Legacy surfaces that still duplicate eyebrow/title wording',
            'same Profile + same State',
            'exactly three metadata',
            'normal, blocked, and degraded',
            'phone-native compact composition',
            '248 px / 280 px minimum from `sm`',
            '14 px / 24 px on phone',
            '16 px / 28 px from `sm`',
            'Action Icon Box',
            'Context Icon Box',
            'Status Badge Box',
            'exactly two compact metrics',
            'Blocked readiness grammar',
            'Missing Evidence',
            'blocked_context_body(...)',
            'components/ANALYTICS_HERO.md',
            '## Theme and surface contract',
            'components/DARK_MODE.md',
            'The canonical verifier enforces the 7–15 word boundary',
            'preferably 8–12 words',
            'maximum 68 characters',
            'one visual line at canonical non-phone widths',
            'action-oriented',
            'Integration domain descriptions are audited from',
            '## Change procedure',
        ),
        'Hero standard documentation',
    )
    _require_tokens(
        dark_standard,
        ('# KAORI Dark Mode Standard v1.0', 'kaori-hero-shell'),
        'Dark-mode Hero contract',
    )
    _require_tokens(
        analytics_standard,
        (
            '# Kubernetes Analytics Hero Extension',
            'Blocked Analytics metadata remains exactly three items',
            'page_hero.analytics_metadata(...)',
        ),
        'Analytics Hero extension',
    )
    _require_tokens(
        dashboard_standard,
        ('KAORI Operational Dashboard Pattern', 'Operational Dashboard Hero Profile'),
        'Operational Dashboard pattern',
    )

    primitive_shells = _primitive_shell_templates()
    if not primitive_shells:
        raise AssertionError('No compatibility Hero shell templates discovered')
    for path in primitive_shells:
        _verify_primitive_shell(path)

    profile_templates = _profile_templates()
    required_profile_consumers = {
        TEMPLATES / 'kubernetes/dashboard/partials/_hero.html',
        TEMPLATES / 'storage/object_storage/dashboard/partials/_hero.html',
        TEMPLATES / 'artifact_registry/partials/_overview_hero.html',
        TEMPLATES / 'secrets_pki/overview.html',
        TEMPLATES / 'source_control/overview.html',
    }
    missing_consumers = sorted(required_profile_consumers - set(profile_templates))
    if missing_consumers:
        raise AssertionError(
            'Required Operational Dashboard Hero consumer missing: '
            + ', '.join(str(path.relative_to(ROOT)) for path in missing_consumers)
        )
    # #4711 approved Security Posture as a bounded Assurance/Governance Hero exception.
    # Preserve the documented scanner-freshness and evidence-authority presentation;
    # do not force the generic Operations Dashboard context onto this page.
    assurance_hero = _read(TEMPLATES / 'security_posture/overview.html')
    _require_tokens(
        assurance_hero,
        (
            'page_hero.shell_classes()',
            'page_hero.layout_classes()',
            "page_hero.intro('layout-dashboard', 'Security Posture', 'shield-alert')",
            'page_hero.context_card(',
            'page_hero.blocked_context_body(',
            "'Provider Authority'",
            "'Evidence Boundary'",
            'posture.scan_status.label',
            'posture.scan_status.tone',
        ),
        'Security Posture approved Governance Hero exception',
    )
    if 'page_hero.operational_dashboard(' in assurance_hero:
        raise AssertionError('Security Posture must preserve the approved Governance-style Hero exception')

    # The documented #4711 Assurance Hero exception is checked separately above.
    # Preserve all six canonical Operational Dashboard profile consumers.
    if len(profile_templates) < 6:
        raise AssertionError(
            f'Operational Dashboard profile consumer inventory regressed below six; found {len(profile_templates)}'
        )

    identity_pairs = _verify_non_redundant_hero_identity()
    _verify_dynamic_hero_identity_authorities()
    _verify_dashboard_profile()
    _verify_hero_context_semantics()
    _verify_migrated_integration_navigation()
    _verify_kubernetes_hero_navigation()
    _verify_registry_and_secrets_hero_semantics()
    _verify_integration_hero_accessories()
    _verify_remaining_context_exceptions()
    _verify_blocked_context_ownership()
    _verify_registry_blocked_hero_actions()
    _verify_analytics_metadata_ownership()
    _verify_notification_channels_hero_metadata()
    _verify_operational_metadata_state_contract()
    _verify_secrets_pki_lifecycle_compact_hero()
    _verify_secrets_pki_overview_blocked_dashboard()
    _verify_secrets_pki_missing_vault_source_prerequisites()

    active_templates = '\n'.join(path.read_text(encoding='utf-8') for path in TEMPLATES.rglob('*.html') if path != HERO)
    for macro in REMOVED_MACROS:
        if f'page_hero.{macro}(' in active_templates:
            raise AssertionError(f'Active templates reference removed macro {macro}()')

    unmanaged: list[str] = []
    for path in TEMPLATES.rglob('*.html'):
        if path == HERO:
            continue
        if _has_unmanaged_hero_shell(_read(path)):
            unmanaged.append(str(path.relative_to(ROOT)))
    if unmanaged:
        raise AssertionError('Unmanaged Hero-like shell detected: ' + ', '.join(unmanaged))

    if 'python scripts/verify_hero_component_standard.py' not in _read(QUALITY_GATE):
        raise AssertionError('quality_gate.sh does not run Hero standard verifier')

    audited = _verify_description_budgets(primitive_shells, profile_templates)
    print(
        'KAORI Hero component standard passed: '
        f'{len(primitive_shells)} compatibility shells, '
        f'{len(profile_templates)} profile consumers, '
        f'{audited} audited descriptions, {identity_pairs} deterministic identity pairs; '
        'v1.9 non-redundant Hero identity, phone-native compact composition, and persistent metadata, '
        '7-15 word density with a preferred 8-12 word range, maximum 68 characters, browser-proven non-phone single-line rendering, action-oriented copy, blocked/degraded state ownership, dynamic Jinja resolution, '
        'dark-mode ownership, and unmanaged-shell detection are synchronized.'
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Verify the canonical KAORI Hero standard.')
    parser.add_argument('--context-census', action='store_true', help='Emit source candidates for context review.')
    args = parser.parse_args()
    if args.context_census:
        print(json.dumps(_hero_context_census(), indent=2, ensure_ascii=False))
    else:
        verify()
