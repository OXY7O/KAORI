from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
QUALITY_WORKFLOW = ROOT / '.github' / 'workflows' / 'quality.yml'
PUBLISH_WORKFLOW = ROOT / '.github' / 'workflows' / 'publish-staging-image.yml'
DOCKERFILE = ROOT / 'Dockerfile'


def publish_source() -> str:
    assert PUBLISH_WORKFLOW.exists(), 'trusted staging image publish workflow is missing'
    return PUBLISH_WORKFLOW.read_text(encoding='utf-8')


def test_rc_publish_uses_governed_triggers_and_exact_staging_authority() -> None:
    workflow = publish_source()
    quality = QUALITY_WORKFLOW.read_text(encoding='utf-8')
    trigger_section = workflow.split('on:\n', 1)[1].split('\npermissions:', 1)[0]

    assert 'name: Release Candidate' in workflow
    assert 'workflow_dispatch:' in trigger_section
    assert 'push:' in trigger_section
    assert '- kaori/rc-request' in trigger_section
    assert '- kaori/staging' in trigger_section
    assert '- main' not in trigger_section
    assert 'kaori/uat-request' not in trigger_section
    activation, gate = workflow.split('  wait-for-quality:\n', 1)
    assert "github.event_name == 'push' && github.ref == 'refs/heads/kaori/staging'" in activation
    assert 'github.ref_protected' in activation
    assert 'environment:\n      name: staging' in activation
    assert 'AUTO_STAGING_ENABLED: ${{ vars.KAORI_APP_AUTO_STAGING_ENABLED }}' in activation
    assert "needs.staging-release-activation.outputs.enabled == 'true'" in gate
    assert "needs.staging-release-activation.result == 'success'" in gate
    assert '[[ "$AUTO_STAGING_ENABLED" == \'true\' && "$GITHUB_REF_PROTECTED" == \'true\' ]]' in workflow
    assert '"$GITHUB_SHA" == "$ACCEPTED_SHA"' in workflow
    assert workflow.index('Require Full Admission') < workflow.index('  publish:\n')
    assert "github.ref == 'refs/heads/kaori/rc-request'" in workflow
    assert 'refs/heads/kaori/staging' in workflow
    assert '/git/ref/heads/kaori/staging' in workflow
    assert 'ACCEPTED_SHA' in workflow
    assert 'actions: read' in workflow
    assert 'quality.yml' in workflow
    assert 'conclusion' in workflow
    assert 'success' in workflow
    assert 'KAORI_DOCKER_REGISTRY_HOST' in workflow
    assert 'KAORI_DOCKER_REGISTRY_IMAGE' in workflow
    assert 'KAORI_DOCKER_REGISTRY_USERNAME' in workflow
    assert 'KAORI_DOCKER_REGISTRY_PASSWORD' in workflow
    assert 'KAORI_DOCKER_REGISTRY_USERNAME' not in quality
    assert 'KAORI_DOCKER_REGISTRY_PASSWORD' not in quality
    assert 'ghcr.io/oxy7o/kaori' not in gate.split('  publish:\n', 1)[0]
    assert 'ghcr.io/oxy7o/kaori' in gate.split('  publish:\n', 1)[1]


def test_staging_publish_derives_semver_rc_tag_from_git_history() -> None:
    workflow = publish_source()

    assert "git tag --list 'v[0-9]*.[0-9]*.[0-9]*'" in workflow
    assert "grep -E '^v[0-9]+\\.[0-9]+\\.[0-9]+$'" in workflow
    assert 'INITIAL_VERSION="$(cat VERSION)"' in workflow
    assert 'Invalid canonical VERSION for RC bootstrap' in workflow
    assert "grep -Eq '^[[:alnum:]_-]+(\\([^)]*\\))?!:'" in workflow
    assert "grep -Eq '^BREAKING CHANGE:'" in workflow
    assert "grep -Eq '^feat(\\([^)]*\\))?:'" in workflow
    assert 'git tag --list "v${NEXT_VERSION}-rc.*"' in workflow
    assert 'CANDIDATE_TAG="v${NEXT_VERSION}-rc.${NEXT_RC}"' in workflow
    assert 'CANDIDATE_TAG="sha-${GITHUB_SHA}"' not in workflow
    assert 'KAORI_RELEASE_VERSION' not in workflow


def test_semver_uses_accepted_staging_checkout_without_persisted_git_credentials() -> None:
    workflow = publish_source()
    checkout_section = workflow.split('      - name: Checkout Staging SHA\n', 1)[1].split(
        '\n      - name: Resolve RC Version', 1
    )[0]
    semver_section = workflow.split('      - name: Resolve RC Version\n', 1)[1].split('\n  publish:\n', 1)[0]

    assert 'ref: ${{ steps.staging.outputs.accepted_sha }}' in checkout_section
    assert 'fetch-depth: 0' in checkout_section
    assert 'fetch-tags: true' in checkout_section
    assert 'persist-credentials: false' in checkout_section
    assert 'git fetch --force --tags origin' not in semver_section


def test_rc_publish_does_not_consume_another_rc_for_same_source_sha() -> None:
    workflow = publish_source()
    semver_section = workflow.split('      - name: Resolve RC Version\n', 1)[1].split('\n  publish:\n', 1)[0]

    assert 'git tag --points-at "$ACCEPTED_SHA"' in semver_section
    assert 'existing_rc=' in semver_section
    assert 'should_publish=false' in semver_section
    assert '/releases/tags/${existing_rc}' in semver_section
    assert semver_section.index('existing_rc=') < semver_section.index('NEXT_RC=')
    assert "needs.wait-for-quality.outputs.should_publish == 'true'" in workflow


def test_rc_publish_reserves_tag_and_refuses_registry_tag_reuse() -> None:
    workflow = publish_source()
    semver_section = workflow.split('      - name: Resolve RC Version\n', 1)[1].split('\n  publish:\n', 1)[0]
    publish_section = workflow.split('\n  publish:\n', 1)[1]

    assert 'Reserved RC tag has no GitHub prerelease; its number remains consumed.' in semver_section
    assert 'Reserve RC Git Tag' in publish_section
    assert 'refs/tags/${CANDIDATE_TAG}' in publish_section
    assert '"sha": "${ACCEPTED_SHA}"' in publish_section
    assert 'Refuse Existing Registry Tag' in publish_section
    assert 'docker manifest inspect "$CANDIDATE_IMAGE"' in publish_section
    assert publish_section.index('Reserve RC Git Tag') < publish_section.index('Refuse Existing Registry Tag')
    assert publish_section.index('Refuse Existing Registry Tag') < publish_section.index('Push RC Image')


def test_staging_publish_validates_exact_image_before_registry_push() -> None:
    workflow = publish_source()

    assert "printf 'CANDIDATE_IMAGE=%s:%s\\n'" in workflow
    assert '"$REGISTRY_IMAGE" "$CANDIDATE_TAG" >> "$GITHUB_ENV"' in workflow
    assert '--build-arg OCI_SOURCE=' in workflow
    assert '--build-arg OCI_REVISION="$ACCEPTED_SHA"' in workflow
    assert '--build-arg OCI_VERSION=' in workflow
    assert 'trivy image' in workflow
    assert '"$CANDIDATE_IMAGE"' in workflow
    assert 'run-runtime-validation.sh "$CANDIDATE_IMAGE"' in workflow
    assert 'docker --config "$auth_dir" login "$REGISTRY_HOST"' in workflow
    assert '--password-stdin' in workflow
    assert 'docker push "$CANDIDATE_IMAGE"' in workflow
    assert 'docker pull "$CANDIDATE_IMAGE"' in workflow
    assert 'RepoDigests' in workflow
    assert ':latest' not in workflow.lower()


def test_rc_publish_records_digest_and_human_friendly_github_prerelease() -> None:
    workflow = publish_source()

    for token in (
        'KAORI_IMAGE_NAME=',
        'KAORI_SOURCE_SHA=',
        'KAORI_CANDIDATE_TAG=',
        'KAORI_IMAGE_DIGEST=',
        'KAORI_IMAGE_REF=',
        'staging-image.env',
    ):
        assert token in workflow

    assert 'Upload RC Evidence' in workflow
    assert 'Build RC Notes' in workflow
    assert 'Publish RC Release' in workflow
    assert '"/releases"' in workflow
    assert 'prerelease: true' in workflow
    assert 'make_latest: "false"' in workflow
    for heading in (
        '## Overview',
        '## Highlights',
        '## Operational Impact',
        '## Validation Evidence',
        '### Immutable Evidence',
        '## Known Limitations',
        '## Promotion Status',
    ):
        assert heading in workflow
    assert '## What Changed' not in workflow
    assert workflow.index('Record RC Digest') < workflow.index('Publish RC Release')


def test_production_image_carries_oci_source_and_revision_labels() -> None:
    dockerfile = DOCKERFILE.read_text(encoding='utf-8')

    assert 'ARG OCI_SOURCE' in dockerfile
    assert 'ARG OCI_REVISION' in dockerfile
    assert 'org.opencontainers.image.source' in dockerfile
    assert 'org.opencontainers.image.revision' in dockerfile


def test_staging_publish_wait_does_not_occupy_kaori_ci_runner() -> None:
    workflow = publish_source()
    wait_section = workflow.split('  wait-for-quality:\n', 1)[1].split('\n  publish:\n', 1)[0]
    publish_section = workflow.split('\n  publish:\n', 1)[1]

    assert 'runs-on: [self-hosted, linux, x64, platform-ci]' in wait_section
    assert 'runs-on: [self-hosted, linux, x64, kaori-ci]' not in wait_section
    assert 'runs-on: [self-hosted, linux, x64, kaori-ci]' in publish_section
    assert 'contents: write' in publish_section


def test_rc_runtime_isolates_compose_and_preserves_failure_diagnostics() -> None:
    workflow = publish_source()
    runtime = (ROOT / '.github' / 'ci' / 'run-runtime-validation.sh').read_text(encoding='utf-8')
    runtime_section = workflow.split('      - name: Validate Runtime & DAST\n', 1)[1].split(
        '      - name: Reserve RC Git Tag\n', 1
    )[0]

    assert 'id: runtime_dast' in runtime_section
    assert 'COMPOSE_PROJECT_NAME="kaori-ci-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}-rc-runtime"' in runtime_section
    assert 'KAORI_CI_TOOLCHAIN_IMAGE="$CI_TOOLCHAIN_IMAGE"' in runtime_section
    assert 'run-runtime-validation.sh "$CANDIDATE_IMAGE"' in runtime_section
    assert 'Upload RC Runtime Diagnostics' in runtime_section
    assert "if: ${{ failure() && steps.runtime_dast.outcome == 'failure' }}" in runtime_section
    assert 'name: rc-runtime-${{ github.run_id }}-${{ github.run_attempt }}' in runtime_section
    assert 'tmp/ci-artifacts/runtime' in runtime_section
    assert 'tmp/ci-artifacts/zap' in runtime_section
    assert 'retention-days: 3' in runtime_section

    assert 'for attempt in $(seq 1 30); do' in runtime
    assert 'scripts/verify_reports_worker_runtime.py --timeout 1' in runtime
    assert 'reports-worker-probe.log 2>&1' in runtime
    assert 'reports-worker-containers.log 2>&1' in runtime
    assert 'reports-worker.log 2>&1' in runtime
    assert 'if [[ "$worker_ready" != "1" ]]; then' in runtime
    assert 'exit 1' in runtime


def test_rc_publisher_explicitly_admits_success_after_skipped_activation() -> None:
    workflow = publish_source()
    publisher, automatic = workflow.split('  publish:\n', 1)[1].split('  request-auto-deployment:\n', 1)
    publish_condition = publisher.split('    runs-on:', 1)[0]
    automatic_condition = automatic.split('    runs-on:', 1)[0]

    # A manual RC has a skipped activation ancestor, not a failed staging gate.
    assert 'needs: wait-for-quality' in publish_condition
    assert '!cancelled()' in publish_condition
    assert "needs.wait-for-quality.result == 'success'" in publish_condition
    assert "needs.wait-for-quality.outputs.conclusion == 'success'" in publish_condition
    assert "needs.wait-for-quality.outputs.should_publish == 'true'" in publish_condition
    assert '!cancelled()' in automatic_condition
    assert "github.event_name == 'push'" in automatic_condition
    assert 'github.ref_protected' in automatic_condition
    assert "needs.wait-for-quality.result == 'success'" in automatic_condition
    assert "needs.publish.result == 'success'" in automatic_condition
    assert "needs.wait-for-quality.outputs.should_publish == 'true'" in automatic_condition
