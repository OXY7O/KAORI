from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding='utf-8')


def test_example_components_are_standalone_compose_stacks() -> None:
    required = (
        'example/README.md',
        'example/.env.example',
        'example/compose.demo.yml',
        'example/prometheus/compose.yml',
        'example/prometheus/prometheus.yml',
        'example/alertmanager/compose.yml',
        'example/alertmanager/alertmanager.yml',
        'example/minio/compose.yml',
        'example/thanos/compose.yml',
        'example/thanos/bucket.yml',
        'example/kaori/compose.yml',
        'example/kaori/README.md',
        'example/kaori/run.sh',
        'example/kaori/.env.example',
    )
    missing = [path for path in required if not (ROOT / path).is_file()]
    assert not missing, f'missing cycle #188/#218 example files: {missing}'
    assert not (ROOT / 'example' / 'runner').exists()


def test_example_docs_make_standalone_authority_explicit() -> None:
    readme = _read('example/README.md')
    assert 'standalone' in readme.lower()
    for component in ('Prometheus', 'Alertmanager', 'MinIO', 'Thanos'):
        assert component in readme
    assert 'docker compose -f' in readme
    assert 'CI runner lifecycle' in readme


def test_repository_front_has_branding_demo_security_and_license() -> None:
    readme = _read('README.md')
    assert 'app/static/images/kaori-logo.svg' in readme
    assert 'example/README.md' in readme
    assert 'example/kaori' in readme
    assert 'SECURITY.md' in readme
    assert 'LICENSE' in readme
    assert 'badge.svg?branch=main' in readme
    assert (ROOT / 'LICENSE').is_file()
    assert (ROOT / 'SECURITY.md').is_file()


def test_authorized_apache_license_has_protected_brand_and_asset_boundaries() -> None:
    license_text = _read('LICENSE')
    notice = _read('NOTICE')
    readme = _read('README.md')
    assert 'Apache License\nVersion 2.0, January 2004' in license_text
    assert 'TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION' in license_text
    assert 'END OF TERMS AND CONDITIONS' in license_text
    assert 'KAORI-authored software source is licensed under the [Apache License 2.0](LICENSE)' in readme
    assert 'Third-party code and assets retain their respective upstream licenses and notices.' in notice
    assert 'KAORI and OXY7O names, logos, trademarks and brand artwork are not licensed' in notice
    assert 'hosted-service access' in notice
    assert 'KAORI INTERNAL USE LICENSE' not in license_text


def test_runtime_artifact_boundary_is_application_only() -> None:
    dockerignore = _read('.dockerignore')
    assert 'example/' in dockerignore
    dockerfile = _read('Dockerfile')
    assert 'COPY . /app' not in dockerfile

    builder = _read('scripts/build_runtime_archive.sh')
    for required in ('app', 'migrations', 'run.py', 'celery_worker.py', 'gunicorn.conf.py'):
        assert required in builder
    for forbidden in ('/tests/', '/example/', '/.github/', '/docs/', '/.devcontainer/'):
        assert forbidden in builder


def test_release_authority_and_changelog_are_explicit() -> None:
    version_line = _read('VERSION').strip()
    release_doc = _read('docs/releases/README.md')
    readme = _read('README.md')
    environment_authority = _read('docs/operations/environment-configuration.md')
    app_defaults = _read('app/config/default.py')

    # First-public source authority is v0.3.0; historical 0.2.0 records stay intact.
    assert version_line == '0.3.0'
    assert 'product version line' in release_doc
    assert 'vX.Y.Z-rc.N' in release_doc
    assert 'APP_VERSION' in release_doc
    assert 'Docker Hub' in release_doc
    assert 'immutable OCI digest' in release_doc
    assert 'without rebuilding application bits' in release_doc
    assert 'kaori-runtime-vX.Y.Z.zip' in release_doc
    assert f'Version-{version_line}-7C3AED' in readme
    # Public inputs cannot select an exact release. The existing source
    # development default stays aligned with VERSION, not a deployed receipt.
    assert f"'APP_VERSION',\n        '{version_line}'," in app_defaults
    assert 'Do not reintroduce these keys in either public template.' in environment_authority
    for template in ('.env.example', '.env.production.example'):
        env_example = _read(template)
        for key in ('KAORI_IMAGE', 'APP_VERSION', 'APP_BUILD_SHA', 'APP_BUILD_DATE'):
            assert f'{key}=' not in env_example
        assert 'immutable version/build identity are adapter-owned' in env_example

    changelog = _read('CHANGELOG.md')
    assert '## [Unreleased]' in changelog
    assert 'docs/releases/README.md' in changelog

    finalizer = _read('scripts/finalize_changelog.py')
    assert 'finalize_changelog' in finalizer
    assert 'invalid stable SemVer' in finalizer
    assert "UNRELEASED = '## [Unreleased]'" in finalizer


def test_terminal_and_script_ownership_standards_are_documented() -> None:
    terminal = _read('docs/engineering/TERMINAL_OUTPUT.md')
    for result in ('PASS', 'FAIL', 'SKIP', 'REUSED'):
        assert result in terminal
    assert 'Staging Acceptance' in terminal
    assert 'Production Promotion' in terminal

    scripts = _read('scripts/README.md')
    assert '`example/`' in scripts
    assert '`deploy/`' in scripts
    assert 'application lifecycle' in scripts


def test_branch_hygiene_is_ancestry_safe_and_protects_control_branches() -> None:
    workflow = _read('.github/workflows/branch-hygiene.yml')
    assert 'git merge-base --is-ancestor' in workflow
    assert 'git push origin --delete' in workflow
    for protected in ('main', 'kaori/staging', 'kaori/rc-request', 'kaori/uat-request'):
        assert protected in workflow
    assert 'kaori/tenant-*' in workflow


def test_example_configuration_contains_no_real_kaori_host() -> None:
    text = '\n'.join(path.read_text(encoding='utf-8') for path in (ROOT / 'example').rglob('*') if path.is_file())
    assert '62.171.187.206' not in text
    assert 'KAORI_HOST_SSH_PRIVATE_KEY' not in text
