import os

from app.config.default import BASE_DIR, Config


class TestingConfig(Config):
    TESTING = True
    WTF_CSRF_ENABLED = False

    # Native deployment connection material must never be selected by tests.
    DATABASE_URL_SOURCE = 'env'
    DATABASE_OPENBAO_VERSION = None
    DATABASE_MATERIAL_FILE = None
    SQLALCHEMY_DATABASE_URI = os.getenv(
        'TEST_DATABASE_URL',
        'postgresql://postgres:postgres@localhost:5432/kaori_test',
    )

    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Test signing material has its own authority, not the deployed file selector.
    SECRET_KEY_SOURCE = 'env'
    FLASK_OPENBAO_VERSION = None
    FLASK_SIGNING_KEY_FILE = None
    SECRET_KEY = os.getenv(
        'TEST_SECRET_KEY',
        'test-secret-key',
    )

    # Preserve the existing isolated ENV-based CI services. When a native
    # deployment supplies protected material, use explicit test-only values
    # instead of reading its files or inheriting its live service URLs.
    REDIS_CONNECTION_SOURCE = 'env'
    REDIS_OPENBAO_VERSION = None
    REDIS_MATERIAL_FILE = None
    REDIS_URL = os.getenv('TEST_REDIS_URL', Config.REDIS_URL if Config.REDIS_CONNECTION_SOURCE == 'env' else None)
    CELERY_BROKER_URL = os.getenv(
        'TEST_CELERY_BROKER_URL',
        Config.CELERY_BROKER_URL if Config.REDIS_CONNECTION_SOURCE == 'env' else REDIS_URL or 'memory://',
    )
    CELERY_RESULT_BACKEND = os.getenv(
        'TEST_CELERY_RESULT_BACKEND',
        Config.CELERY_RESULT_BACKEND if Config.REDIS_CONNECTION_SOURCE == 'env' else REDIS_URL or 'cache+memory://',
    )
    RATELIMIT_STORAGE_URI = os.getenv(
        'TEST_RATELIMIT_STORAGE_URI',
        Config.RATELIMIT_STORAGE_URI if Config.REDIS_CONNECTION_SOURCE == 'env' else 'memory://',
    )

    INTEGRATION_CREDENTIAL_KEY_SOURCE = 'env'
    INTEGRATION_OPENBAO_VERSION = None
    INTEGRATION_KEYRING_FILE = None
    INTEGRATION_CREDENTIAL_KEY = os.getenv(
        'TEST_INTEGRATION_CREDENTIAL_KEY',
        Config.INTEGRATION_CREDENTIAL_KEY
        if Config.INTEGRATION_CREDENTIAL_KEY_SOURCE == 'env'
        else 'synthetic-test-integration-key',
    )
    INTEGRATION_CREDENTIAL_PREVIOUS_KEYS = os.getenv(
        'TEST_INTEGRATION_CREDENTIAL_PREVIOUS_KEYS',
        Config.INTEGRATION_CREDENTIAL_PREVIOUS_KEYS if Config.INTEGRATION_CREDENTIAL_KEY_SOURCE == 'env' else '',
    )

    RESOLVER_TOKEN_SIGNING_KEY_SOURCE = 'env'
    RESOLVER_OPENBAO_VERSION = None
    RESOLVER_SIGNING_KEY_FILE = None
    RESOLVER_TOKEN_SIGNING_KEY = os.getenv(
        'TEST_RESOLVER_TOKEN_SIGNING_KEY',
        Config.RESOLVER_TOKEN_SIGNING_KEY if Config.RESOLVER_TOKEN_SIGNING_KEY_SOURCE == 'env' else None,
    )

    REPORT_STORAGE_BACKEND = (
        os.getenv(
            'TEST_REPORT_STORAGE_BACKEND',
            'local',
        )
        .strip()
        .lower()
    )

    REPORT_LOCAL_STORAGE_DIR = os.getenv(
        'TEST_REPORT_LOCAL_STORAGE_DIR',
        str(
            BASE_DIR / 'instance' / 'test-reports',
        ),
    )

    REPORT_RENDER_STAGING_DIR = os.getenv(
        'TEST_REPORT_RENDER_STAGING_DIR',
        str(
            BASE_DIR / 'instance' / 'test-report-render-staging',
        ),
    )

    REPORT_DOWNLOAD_CACHE_DIR = os.getenv(
        'TEST_REPORT_DOWNLOAD_CACHE_DIR',
        str(
            BASE_DIR / 'instance' / 'test-report-download-cache',
        ),
    )

    ARCHIVE_STORAGE_BACKEND = 'local'
    ARCHIVE_LOCAL_STORAGE_DIR = os.getenv(
        'TEST_ARCHIVE_LOCAL_STORAGE_DIR',
        str(BASE_DIR / 'instance' / 'test-archives'),
    )
    ARCHIVE_DOWNLOAD_CACHE_DIR = os.getenv(
        'TEST_ARCHIVE_DOWNLOAD_CACHE_DIR',
        str(BASE_DIR / 'instance' / 'test-archive-download-cache'),
    )
    ARCHIVE_STAGING_DIR = os.getenv(
        'TEST_ARCHIVE_STAGING_DIR',
        str(BASE_DIR / 'instance' / 'test-archive-staging'),
    )
    ACTIVITY_RETENTION_SCHEDULE_ENABLED = False
    CELERY = {
        **Config.CELERY,
        'broker_url': CELERY_BROKER_URL,
        'result_backend': CELERY_RESULT_BACKEND,
        'beat_schedule': {},
    }
