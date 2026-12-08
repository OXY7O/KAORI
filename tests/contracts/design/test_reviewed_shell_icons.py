from pathlib import Path
from xml.etree import ElementTree

from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = ROOT / 'app' / 'templates'
NAVIGATION = TEMPLATES / 'components' / 'navigation'


def test_quick_actions_triggers_preserve_reviewed_zap_geometry() -> None:
    navbar = (NAVIGATION / 'navbar.html').read_text(encoding='utf-8')
    targets = navbar.split('<!-- Quick actions -->', 1)[1].split('<div x-cloak', 1)[0]
    assert targets.count('reviewed_icons.quick_actions(') == 2
    assert 'data-lucide="zap"' not in targets

    icons = (
        Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())
        .get_template('components/navigation/_reviewed_shell_icons.html')
        .module
    )
    icon = ElementTree.fromstring(icons.quick_actions('h-5 w-5'))
    assert icon.get('viewBox') == '0 0 24 24'
    assert icon.get('aria-hidden') == 'true'
    assert icon.get('data-lucide') is None
    assert icon[0].attrib['d'].startswith('M4 14a1 1 0 0 1-.78-1.63')


def test_only_intelligence_workspace_preserves_reviewed_brain_circuit() -> None:
    sidebar = (NAVIGATION / 'sidebar.html').read_text(encoding='utf-8')
    assert sidebar.count('reviewed_icons.workspace(item)') == 2
    assert 'data-lucide="{{ child[\'icon\'] }}"' in sidebar

    icons = (
        Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape())
        .get_template('components/navigation/_reviewed_shell_icons.html')
        .module
    )
    icon = ElementTree.fromstring(icons.workspace({'key': 'intelligence', 'icon': 'brain-circuit'}))
    assert icon.get('data-lucide') is None
    assert icon.get('aria-hidden') == 'true'
    assert icon[0].attrib['d'].startswith('M12 5a3 3 0 1 0-5.997.125')

    other = ElementTree.fromstring(icons.workspace({'key': 'other', 'icon': 'brain-circuit'}))
    assert other.tag == 'i'
    assert other.get('data-lucide') == 'brain-circuit'
