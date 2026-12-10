from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parents[3] / '.github/workflows/release-image.yml').read_text(encoding='utf-8')


def test_cosign_can_read_the_isolated_read_only_publisher_docker_config() -> None:
    assert WORKFLOW.count('--user 0:0') >= 2
    assert WORKFLOW.count('--env DOCKER_CONFIG=/root/.docker') >= 2
    assert WORKFLOW.count('--volume "$KAORI_STABLE_DOCKER_CONFIG:/root/.docker:ro"') >= 2
