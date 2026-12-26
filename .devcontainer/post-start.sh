#!/usr/bin/env bash
set -Eeuo pipefail
cd /workspace/kaori
if [[ "${KAORI_DEV_VSCODE_NATIVE:-}" != 1 ]]; then
    bash .devcontainer/ensure-frontend.sh
    exit 0
fi
test -s app/static/css/output.css
test -s app/static/vendor/manifest.json
test -s app/static/fonts/inter/inter-latin-wght-normal.woff2
python -c 'from scripts.wait_for_db import _database_url, _current_migration_heads, _expected_migration_heads, _runtime_database_admitted
try:
    url = _database_url()
    assert _current_migration_heads(url) == _expected_migration_heads()
    assert _runtime_database_admitted(url)
except Exception:
    raise SystemExit("ABORT: schema or runtime role not admitted; no automatic migration") from None'
python -m scripts.devcontainer.worker_readiness
printf 'KAORI_DEVCONTAINER_READY=PASS; select KAORI: Flask (HTTPS), press F5 and verify https://localhost:5443/auth/login.\n'
