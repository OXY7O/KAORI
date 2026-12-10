from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def test_production_image_emits_complete_oci_identity_annotations() -> None:
    dockerfile = read('Dockerfile')

    for argument in (
        'ARG OCI_CREATED=""',
        'ARG OCI_TITLE=""',
        'ARG OCI_DESCRIPTION=""',
        'ARG OCI_DOCUMENTATION=""',
        'ARG OCI_LICENSES=""',
    ):
        assert argument in dockerfile

    for annotation in (
        'org.opencontainers.image.created',
        'org.opencontainers.image.title',
        'org.opencontainers.image.description',
        'org.opencontainers.image.documentation',
        'org.opencontainers.image.licenses',
    ):
        assert annotation in dockerfile


def test_rc_publication_attaches_real_sbom_and_provenance_to_immutable_digest() -> None:
    workflow = read('.github/workflows/publish-staging-image.yml')

    assert 'id-token: write' in workflow
    assert 'OCI_CREATED=' in workflow
    assert '--platform linux/amd64' in workflow
    assert 'KAORI_IMAGE_PLATFORM=' in workflow
    assert '--build-arg OCI_CREATED="$OCI_CREATED"' in workflow
    assert '--build-arg OCI_TITLE="KAORI"' in workflow
    assert '--build-arg OCI_LICENSES="Apache-2.0"' in workflow

    assert 'trivy image' in workflow
    assert '--format spdx-json' in workflow
    assert 'kaori-sbom.spdx.json' in workflow
    assert 'https://slsa.dev/provenance/v1' in workflow
    assert 'kaori-provenance.json' in workflow

    assert 'COSIGN_IMAGE: ghcr.io/sigstore/cosign/cosign:v3.1.3' in workflow
    assert workflow.count('attest --yes') >= 2
    assert '--type spdxjson' in workflow
    assert '--type slsaprovenance1' in workflow
    assert workflow.count('verify-attestation') >= 2
    assert '.payload // empty' in workflow
    assert 'base64 -d' in workflow
    assert 'sbom-attestation-statements.jsonl' in workflow
    assert 'provenance-attestation-statements.jsonl' in workflow
    assert 'SPDXRef-DOCUMENT' in workflow
    assert 'resolvedDependencies' in workflow
    assert 'internalParameters' in workflow
    assert 'systemParameters' not in workflow
    assert 'candidateTag' in workflow
    assert 'KAORI_IMAGE_REF' in workflow


def test_release_verification_checks_full_oci_metadata_and_attestations() -> None:
    release_lib = read('.github/ci/release-lib.sh')
    stable = read('.github/workflows/release-image.yml')

    for annotation in (
        'org.opencontainers.image.source',
        'org.opencontainers.image.revision',
        'org.opencontainers.image.version',
        'org.opencontainers.image.created',
        'org.opencontainers.image.title',
        'org.opencontainers.image.description',
        'org.opencontainers.image.documentation',
        'org.opencontainers.image.licenses',
    ):
        assert annotation in release_lib

    assert "OCI_LICENSES_EXPECTED='Apache-2.0'" in release_lib
    assert 'LicenseRef-KAORI-Internal-Use' not in release_lib
    assert 'sbom: true' not in release_lib
    assert 'provenance: true' not in release_lib
    assert 'verification_sha256' in release_lib
    assert '[[ "$actual_platform" == \'linux/amd64\' ]]' in release_lib
    assert 'Verify RC Attestations' in stable
    assert stable.count('verify-attestation') >= 2
    assert '.payload // empty' in stable
    assert 'base64 -d' in stable
    assert 'accepted-rc-sbom-statement.jsonl' in stable
    assert 'accepted-rc-provenance-statement.jsonl' in stable
    assert '--type spdxjson' in stable
    assert '--type slsaprovenance1' in stable
    assert 'SPDXRef-DOCUMENT' in stable
    assert 'RC_SOURCE_SHA' in stable
    assert 'candidateTag' in stable
    assert 'verify-labels "$source_ref" "$CANDIDATE_TAG" "$RC_SOURCE_SHA"' in stable
    assert 'Verify Stable Signature' in stable
    assert 'stable-signature-verification.json' in stable
    assert 'RC_SIGNATURE_VERIFICATION_SHA256' in stable
    assert 'signature_verification_sha' in stable


def test_stable_promotion_remains_digest_preserving() -> None:
    stable = read('.github/workflows/release-image.yml')

    assert 'docker buildx build' not in stable
    assert 'source_ref="${REGISTRY_IMAGE}@${RC_IMAGE_DIGEST}"' in stable
    assert 'Promote Digest' in stable
    assert 'docker buildx imagetools create' in stable


def test_rc_registry_identity_is_resolved_only_in_protected_publisher() -> None:
    workflow = read('.github/workflows/publish-staging-image.yml')
    gate, publisher = workflow.split('  publish:\n', 1)
    publisher, automatic = publisher.split('  request-auto-deployment:\n', 1)

    assert 'KAORI_DOCKER_REGISTRY_HOST' not in gate
    assert 'candidate_image:' not in gate
    assert 'packages: write' not in gate
    assert 'packages: write' not in automatic
    assert 'environment:\n      name: staging' in publisher
    assert 'packages: write' in publisher
    assert 'ghcr.io/oxy7o/kaori' in publisher
    assert 'CANDIDATE_IMAGE=%s:%s' in publisher
    assert 'GHCR_TOKEN: ${{ github.token }}' in publisher
    assert '--username "$GITHUB_ACTOR" --password-stdin' in publisher


def test_rc_registry_authentication_is_isolated_from_runner_credentials() -> None:
    workflow = read('.github/workflows/publish-staging-image.yml')

    assert 'mktemp -d "$RUNNER_TEMP/kaori-rc-registry.XXXXXXXX"' in workflow
    assert 'DOCKER_CONFIG=%s' in workflow
    assert 'KAORI_RC_DOCKER_CONFIG=%s' in workflow
    assert 'docker --config "$auth_dir" login' in workflow
    assert '$HOME/.docker:/root/.docker' not in workflow
    assert workflow.count('--volume "$KAORI_RC_DOCKER_CONFIG:/root/.docker:ro"') >= 4
    assert 'Remove Isolated Registry Authentication' in workflow
    assert 'rm -rf -- "$auth_dir"' in workflow
    assert 'if [[ "$REGISTRY_HOST" == ghcr.io ]]; then' in workflow
    assert 'Missing legacy registry password' in workflow


def test_oci_license_identity_matches_existing_source_license_and_notice() -> None:
    assert read('LICENSE').lstrip().startswith('Apache License\nVersion 2.0')
    notice = read('NOTICE')
    assert 'Only KAORI-authored software source is licensed under Apache License' in notice
    assert 'Third-party code and assets retain their respective upstream licenses' in notice
    assert 'brand artwork are not licensed by' in notice
    assert 'COPY --chown=kaori:kaori LICENSE NOTICE /app/' in read('Dockerfile')
