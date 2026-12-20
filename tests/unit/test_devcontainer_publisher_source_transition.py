"""The publisher source transition must not change the native installed receipt."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_publisher_transition_is_not_generic_start_or_upgrade_authority():
    lifecycle = (ROOT / 'scripts/devcontainer/lifecycle.sh').read_text()
    gate = lifecycle.split('require_publisher_stage_source() {', 1)[1].split('\n}', 1)[0]
    stage = lifecycle.split('  inventory-publisher-stage)\n', 1)[1].split('\n    ;;', 1)[0]
    assert 'require_installed' in gate and 'require_clean' in gate
    assert 'publisher_tooling_source_compatible' in gate
    assert 'require_publisher_stage_source' in stage
    assert '--source "$installed_sha"' in stage
    assert 'native-local-recovery-verified' in stage
    assert 'installed-source' not in stage
    assert (
        'publisher_tooling_source_compatible' not in lifecycle.split('require_same_source() {', 1)[1].split('\n}', 1)[0]
    )
