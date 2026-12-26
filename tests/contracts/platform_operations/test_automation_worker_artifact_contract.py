"""Source-level parity with the separately governed #6394 worker publisher."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _stage(name: str) -> str:
    dockerfile = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    lines = dockerfile.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith('FROM ') and line.endswith(f' AS {name}'))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('FROM ')), len(lines))
    return '\n'.join(lines[start:end])


def test_worker_builder_enforces_the_publisher_shadow_package_security_floor():
    stage = _stage('automation-worker-build')
    assert 'ARG SHADOW_MIN_VERSION=1:4.13.1+dfsg1-0+deb12u1' in stage
    assert 'apt-get install -y --no-install-recommends --only-upgrade login passwd' in stage
    assert 'for shadow_package in login passwd; do' in stage
    assert (
        'dpkg --compare-versions "$(dpkg-query -W -f=\'${Version}\' "$shadow_package")" ge "$SHADOW_MIN_VERSION" || exit 1;'
        in stage
    )
    assert (
        stage.index('--only-upgrade login passwd')
        < stage.index('dpkg --compare-versions')
        < stage.index('rm -rf /var/lib/apt/lists/*')
    )


def test_worker_candidate_delivers_license_and_notice_metadata():
    stage = _stage('automation-worker')
    assert 'LABEL org.opencontainers.image.licenses="Apache-2.0"' in stage
    assert 'COPY --chown=kaori:kaori LICENSE NOTICE /app/' in stage
    assert (ROOT / 'LICENSE').is_file()
    assert (ROOT / 'NOTICE').is_file()
    assert 'USER kaori' in stage
    assert '--queues=automation' in stage
