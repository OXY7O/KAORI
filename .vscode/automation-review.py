"""Start the Dev Container's HTTPS review profile with optional local inventory scope."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_SCOPE_FILE = Path(__file__).with_name('automation-inventory-review.local.env')
_PROVIDER = 'KAORI_LOCAL_INVENTORY_PROVIDER_ID'
_MOUNT = 'KAORI_LOCAL_INVENTORY_KV_MOUNT'


def read_inventory_scope(path: Path) -> dict[str, str]:
    """Read only two nonsecret selectors, never other environment or credentials."""
    if path.is_symlink():
        raise ValueError('Inventory review scope must be a local file.')
    try:
        with path.open('rb') as source:
            data = source.read(1025)
    except FileNotFoundError:
        return {}
    if len(data) > 1024 or not data.isascii():
        raise ValueError('Inventory review scope must be a small ASCII file.')
    values = {}
    for line in data.decode('ascii').splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if sep != '=' or key not in {_PROVIDER, _MOUNT} or key in values:
            raise ValueError('Inventory review scope only accepts provider ID and KV mount once each.')
        values[key] = value
    if not values:
        return {}
    if re.fullmatch(r'[1-9][0-9]{0,8}', values.get(_PROVIDER, '')) is None or values.get(_MOUNT) != 'kaori-automation':
        raise ValueError('Inventory review needs a valid local provider ID and the kaori-automation mount.')
    return values


def main() -> None:
    from flask.cli import main as flask_main

    if os.environ.get('APP_ENV') != 'development':
        raise SystemExit('The VS Code automation review launcher is local-development only.')
    try:
        os.environ.update(read_inventory_scope(_SCOPE_FILE))
    except (OSError, ValueError) as exc:
        raise SystemExit(f'Cannot load local inventory review configuration: {exc}') from None
    if os.getenv('KAORI_LOCAL_DEV_RELOAD') == '1' and '--reload' in sys.argv:
        root = Path(__file__).resolve().parents[1]
        # Werkzeug already watches Python modules. Also watch existing app templates and frontend files.
        paths = [
            str(file)
            for directory, kinds in (('templates', {'.html'}), ('static/js', {'.js'}), ('static/css', {'.css'}))
            for file in (root / 'app' / directory).rglob('*')
            if file.is_file() and not file.is_symlink() and file.suffix in kinds
        ]
        if paths:
            sys.argv.extend(['--extra-files', os.pathsep.join(paths)])
    flask_main()


if __name__ == '__main__':
    main()
