"""Provider Registry HTMX responses must preserve workspace-owned framing."""

import ast
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parents[3]
REGISTRY_PATH = ROOT / 'app/templates/access/identity_providers/partials/_registry.html'
ROUTES_PATH = ROOT / 'app/access/identity_providers/routes.py'


def test_htmx_registry_target_is_rendered_embedded() -> None:
    source = ROUTES_PATH.read_text(encoding='utf-8')
    tree = ast.parse(source)
    view = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'index')
    code = ast.get_source_segment(source, view)
    assert code is not None
    assert "request.headers.get('HX-Target') == 'identity-provider-workspace'" in code
    assert "render_template('access/identity_providers/partials/_workspace.html', **payload)" in code
    assert ("render_template('access/identity_providers/partials/_registry.html', embedded=True, **payload)") in code
    assert "request.headers.get('HX-History-Restore-Request') != 'true'" in code
    assert "render_template('access/identity_providers/index.html', **payload)" in code


def test_registry_root_is_frameless_when_embedded_but_standalone_is_framed() -> None:
    registry = REGISTRY_PATH.read_text(encoding='utf-8')
    Environment().parse(registry)

    root_start = registry.index('<section id="identity-provider-registry"')
    root_end = registry.index('>', root_start) + 1
    environment = Environment(
        loader=FileSystemLoader(ROOT / 'app/templates'),
        autoescape=True,
    )
    root = environment.from_string(registry[root_start:root_end])
    table = environment.get_template('components/table_primitives.html').module

    embedded = root.render(table_ui=table, embedded=True)
    standalone = root.render(table_ui=table, embedded=False)
    assert 'rounded-xl' not in embedded
    assert 'border-outline-default' not in embedded
    assert 'shadow-sm' not in embedded
    assert 'overflow-visible' not in embedded
    assert 'overflow-visible' in standalone
    assert 'rounded-xl' in standalone
    assert 'border-outline-default' in standalone
    assert 'bg-surface-card' in standalone
    assert 'shadow-sm' in standalone


def test_workspace_owns_frame_without_disturbing_registry_interactions() -> None:
    workspace = (ROOT / 'app/templates/access/identity_providers/partials/_workspace.html').read_text(encoding='utf-8')
    registry = REGISTRY_PATH.read_text(encoding='utf-8')

    assert 'class="{{ table_ui.block_classes(allow_overflow=true) }}"' in workspace
    assert 'else table_ui.block_classes(allow_overflow=true)' in registry
    assert '{% set embedded = true %}' in workspace
    assert 'partials/_tabs.html' in workspace
    assert 'partials/_registry.html' in workspace
    for interaction in (
        'registry_ui.filter_form(',
        'registry_ui.clear_filters_link(',
        'registry_ui.footer(',
        'expandable.static_detail_row(',
        'name="tab" value="providers"',
    ):
        assert interaction in registry
