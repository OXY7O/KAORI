"""Synthetic settings allowlist and source contracts."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('report_candidate_settings', ROOT / 'deploy/server/report-candidate-settings.py')
assert spec and spec.loader
parser = importlib.util.module_from_spec(spec)
spec.loader.exec_module(parser)
VALID = (
    'REPORT_OPENBAO_PROVIDER_ID=1\nREPORT_OPENBAO_VERSION=1\nREPORT_OPENBAO_ROLE_ID=role-id\n'
    'REPORT_S3_BUCKET=test-reports\nREPORT_S3_REGION=us-east-1\nREPORT_S3_ENDPOINT_URL=https://s3.internal\n'
    'REPORT_S3_PREFIX=kaori/reports\nREPORT_S3_FORCE_PATH_STYLE=true\nARCHIVE_S3_BUCKET=\n'
)


def test_accepts_exact_nonsecret_profile():
    assert parser.parse_candidate(VALID)['REPORT_OPENBAO_VERSION'] == '1'


@pytest.mark.parametrize('value', [
    VALID + 'SECRET_KEY=bad\n', VALID + 'REPORT_OPENBAO_VERSION=1\n',
    VALID.replace('https://', 'http://'), VALID.replace('kaori/reports', 'kaori/../reports'),
    VALID.replace('ARCHIVE_S3_BUCKET=', 'ARCHIVE_S3_BUCKET=archive'),
    VALID.replace('role-id', '${TOKEN}'), VALID.replace('VERSION=1', 'VERSION=2'),
])
def test_rejects_unqualified_input(value):
    with pytest.raises(ValueError):
        parser.parse_candidate(value)


def test_receipt_after_actual_candidate_probe():
    source = (ROOT / 'deploy/server/native-report-candidate.sh').read_text()
    assert source.index('require_qualified') < source.index('run --rm')
    assert source.index('run --rm') < source.index('record "$KAORI_STATE_DIR/report-candidate-verified"')
    assert 'sha256sum "$reader"' not in source
    assert 'Local remains active' in source
