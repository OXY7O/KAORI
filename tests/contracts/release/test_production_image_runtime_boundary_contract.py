from pathlib import Path

DOCKERFILE = Path('Dockerfile')


def _production_stage() -> str:
    dockerfile = DOCKERFILE.read_text(encoding='utf-8')
    return dockerfile.split('FROM base AS production', maxsplit=1)[1]


def test_production_stage_forbids_repository_wide_copy() -> None:
    production = _production_stage()

    assert 'COPY --chown=kaori:kaori . /app' not in production
    assert 'COPY . /app' not in production


def test_production_stage_uses_explicit_runtime_allowlist() -> None:
    production = _production_stage()

    expected_copy_contracts = (
        'COPY --chown=kaori:kaori app /app/app',
        'COPY --chown=kaori:kaori migrations /app/migrations',
        'COPY --chown=kaori:kaori LICENSE NOTICE /app/',
        'COPY --chown=kaori:kaori run.py celery_worker.py gunicorn.conf.py /app/',
        'COPY --chown=kaori:kaori \\\n    scripts/wait_for_db.py \\\n    scripts/validate_production_env.py \\\n    scripts/server_database_boundary.py \\\n    scripts/server_migrate_db.sh \\\n    scripts/server_native_migrate.py \\\n    scripts/report_native_publication.py \\\n    scripts/report_publication_handoff_writer.py \\\n    scripts/openbao_native_recovery.py \\\n    /app/scripts/',
    )

    for expected in expected_copy_contracts:
        assert expected in production


def test_production_stage_does_not_copy_development_or_governance_surfaces() -> None:
    production = _production_stage()
    production_copy_lines = '\n'.join(
        line.strip() for line in production.splitlines() if line.lstrip().startswith('COPY ')
    )

    forbidden_sources = (
        'tests',
        'docs',
        '.github',
        '.devcontainer',
        '.vscode',
        'deploy',
        'frontend/',
        'package.json',
        'package-lock.json',
        'pyproject.toml',
        'pytest.ini',
    )

    for forbidden in forbidden_sources:
        assert forbidden not in production_copy_lines


def test_base_stage_removes_python_requirement_manifest_after_install() -> None:
    dockerfile = DOCKERFILE.read_text(encoding='utf-8')
    base_stage = dockerfile.split('FROM base AS development', maxsplit=1)[0]

    assert 'rm -f /tmp/requirements/base.txt' in base_stage


def test_base_stage_refreshes_pcre2_before_runtime_package_install() -> None:
    dockerfile = DOCKERFILE.read_text(encoding='utf-8')
    base_stage = dockerfile.split('FROM base AS development', maxsplit=1)[0]

    repository_refresh = 'apt-get update'
    pcre2_refresh = 'apt-get install -y --no-install-recommends --only-upgrade libpcre2-8-0'
    runtime_install = 'apt-get install -y --no-install-recommends \\\n        ca-certificates'

    assert pcre2_refresh in base_stage
    assert base_stage.index(repository_refresh) < base_stage.index(pcre2_refresh)
    assert base_stage.index(pcre2_refresh) < base_stage.index(runtime_install)


def test_base_stage_rejects_unpatched_libpq5_from_cached_security_layer() -> None:
    dockerfile = DOCKERFILE.read_text(encoding='utf-8')
    base_stage = dockerfile.split('FROM base AS development', maxsplit=1)[0]

    assert 'ARG LIBPQ5_MIN_VERSION=15.20-0+deb12u1' in base_stage
    assert "dpkg-query -W -f='${Version}' libpq5" in base_stage
    assert 'dpkg --compare-versions' in base_stage
    assert 'ge "$LIBPQ5_MIN_VERSION"' in base_stage
    assert base_stage.index('apt-get update') < base_stage.index('libpq5')
    assert base_stage.index('libpq5') < base_stage.index('dpkg --compare-versions')


def test_base_stage_refreshes_and_verifies_inherited_bookworm_packages() -> None:
    base_stage = DOCKERFILE.read_text(encoding='utf-8').split('FROM base AS development', maxsplit=1)[0]
    update = base_stage.split('RUN apt-get update', maxsplit=1)[1]
    refresh = update.split('&& apt-get install -y --no-install-recommends', maxsplit=2)[1]
    pam_packages = ('libpam-modules', 'libpam-modules-bin', 'libpam-runtime', 'libpam0g')

    for package in (*pam_packages, 'libzstd1', 'zlib1g'):
        assert package in refresh.split()

    for floor in (
        'ARG PAM_MIN_VERSION=1.5.2-6+deb12u3',
        'ARG LIBZSTD1_MIN_VERSION=1.5.4+dfsg2-5+deb12u1',
        'ARG ZLIB1G_MIN_VERSION=1:1.2.13.dfsg-1+deb12u1',
    ):
        assert floor in base_stage

    installed_pam_check = ' '.join(pam_packages)
    assert f'for pam_package in {installed_pam_check}; do' in update
    assert 'ge "$PAM_MIN_VERSION" || exit 1;' in update
    assert 'ge "$LIBZSTD1_MIN_VERSION"' in update
    assert 'ge "$ZLIB1G_MIN_VERSION"' in update


def test_base_stage_refreshes_util_linux_and_glibc_security_floors() -> None:
    base_stage = DOCKERFILE.read_text(encoding='utf-8').split('FROM base AS development', maxsplit=1)[0]
    update = base_stage.split('RUN apt-get update', maxsplit=1)[1]
    refresh = update.split('&& apt-get install -y --no-install-recommends', maxsplit=2)[1]
    util_packages = ('libblkid1', 'libmount1', 'libsmartcols1', 'libuuid1', 'mount', 'util-linux', 'util-linux-extra')
    glibc_packages = ('libc-bin', 'libc6')

    for package in ('bsdutils', *util_packages, *glibc_packages):
        assert package in refresh.split()

    assert 'ARG UTIL_LINUX_MIN_VERSION=2.38.1-5+deb12u4' in base_stage
    assert 'ARG BSDUTILS_MIN_VERSION=1:2.38.1-5+deb12u4' in base_stage
    assert 'ARG GLIBC_MIN_VERSION=2.36-9+deb12u15' in base_stage
    assert 'ge "$BSDUTILS_MIN_VERSION"' in update
    assert f'for util_package in {" ".join(util_packages)}; do' in update
    assert 'ge "$UTIL_LINUX_MIN_VERSION" || exit 1;' in update
    assert f'for glibc_package in {" ".join(glibc_packages)}; do' in update
    assert 'ge "$GLIBC_MIN_VERSION" || exit 1;' in update


def test_automation_worker_normalizes_code_modes_for_portable_editor_uid() -> None:
    dockerfile = DOCKERFILE.read_text(encoding='utf-8')
    builder = dockerfile.split('FROM base AS automation-worker-build', maxsplit=1)[1].split(
        'FROM automation-worker-build AS automation-worker', maxsplit=1
    )[0]
    assert 'chmod -R a+rX /app/app /app/scripts' in builder
    assert 'chmod a+r /app/celery_worker.py' in builder
    assert '/run/kaori/startup' not in builder
