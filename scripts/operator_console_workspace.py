"""Protected read-only Development operator observation readback."""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

from app.common.credential_version_proof import canonical_statement
from app.infrastructure_automation.operator_console_review import current_operator_attestation
from app.security.authority_files import read_authority_file


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connection', type=int, required=True)
    parser.add_argument('--checker', type=int, required=True)
    parser.add_argument('--request-ref', required=True)
    parser.add_argument('--initial', action='store_true')
    args = parser.parse_args()
    try:
        if (
            os.getenv('APP_ENV') != 'development'
            or min(args.connection, args.checker) <= 0
            or re.fullmatch(r'[a-f0-9]{64}', args.request_ref) is None
        ):
            raise ValueError()
        os.environ.update(runpy.run_path('.vscode/automation-review.py')['publisher_review_scope']())
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                raw = current_operator_attestation(
                    args.connection, args.checker, args.request_ref, now=datetime.now(UTC), initial=args.initial
                )
                if raw is None:
                    raise ValueError()
                console_pin = read_authority_file(Path('/run/kaori/ssh-trust-authority'), 'root.pub', max_bytes=65)
                issuer_pin = read_authority_file(Path('/run/kaori/issuer-authority'), 'root.pub', max_bytes=65)
                if console_pin is None or issuer_pin is None:
                    raise ValueError()
                console_pin, issuer_pin = console_pin.decode('ascii').strip(), issuer_pin.decode('ascii').strip()
                if console_pin == issuer_pin or any(
                    re.fullmatch(r'[a-f0-9]{64}', x) is None for x in (console_pin, issuer_pin)
                ):
                    raise ValueError()
                raw = canonical_statement(dict(json.loads(raw), console_pin=console_pin, issuer_pin=issuer_pin))
        sys.stdout.buffer.write(raw)
    except Exception:
        raise SystemExit('Operator console request readback refused; no state changed.') from None


if __name__ == '__main__':
    main()
