import os
import re

from app.config.default import Config

_namespace = os.getenv('KAORI_DEV_SESSION_NAMESPACE', '').strip()
if _namespace and re.fullmatch(r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}', _namespace) is None:
    raise ValueError('Invalid isolated development session namespace.')


class DevelopmentConfig(Config):
    DEBUG = True
    SESSION_COOKIE_NAME = f'{_namespace}-session' if _namespace else 'session'
    REMEMBER_COOKIE_NAME = f'{_namespace}-remember' if _namespace else 'remember_token'
