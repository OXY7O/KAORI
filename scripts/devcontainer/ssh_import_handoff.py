"""Read the current SSH import review using the matching public key only."""

from __future__ import annotations

import argparse
import json
import os
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime

from sqlalchemy.exc import SQLAlchemyError

from app.infrastructure_automation.ssh_import_review import approved_broker_handoff, public_fingerprint


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--connection', required=True, type=int)
    args = parser.parse_args()
    if os.environ.get('APP_ENV') != 'development' or os.getuid() != 1000:
        raise SystemExit('Local development workspace required.')
    try:
        raw = sys.stdin.buffer.read(513)
        if not (0 < len(raw) <= 512 and raw.isascii()):
            raise ValueError()
        fingerprint = public_fingerprint(raw.decode('ascii').strip())
        with redirect_stdout(sys.stderr):
            from run import app

            with app.app_context():
                result = approved_broker_handoff(args.connection, fingerprint=fingerprint, now=datetime.now(UTC))
    except (OSError, ValueError, SQLAlchemyError):
        raise SystemExit('SSH import handoff unavailable: no current approval matching this public key.') from None
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))


if __name__ == '__main__':
    main()
