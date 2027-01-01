"""Internal installer-only read of a selected local endpoint's public binding.

The protected source owner chooses the exact asset, role, implementation
digest and expected principal; the installer authenticates transport.
This job has no file writes, arbitrary command input or credential output.
"""

import json
import sys
from dataclasses import asdict

from scripts.devcontainer import combined_linux_native_sources as source

LIMIT = 4096


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii')


def capture(request):
    if type(request) is not dict or set(request) != {
        'purpose',
        'asset_id',
        'expected_implementation',
        'principal',
        'uid',
    }:
        raise source.SourceRefused('Selected binding capture refused')
    return asdict(source.capture_local_binding(**request))


def main():
    if sys.stdin.isatty() or sys.stdout.isatty():
        raise source.SourceRefused('Selected binding capture refused')
    raw = sys.stdin.buffer.read(LIMIT + 1)
    if not 0 < len(raw) <= LIMIT:
        raise source.SourceRefused('Selected binding capture refused')
    value = json.loads(raw)
    if canonical(value) != raw:
        raise source.SourceRefused('Selected binding capture refused')
    print(canonical(capture(value)).decode('ascii'))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('ABORT: selected native source binding refused') from None
