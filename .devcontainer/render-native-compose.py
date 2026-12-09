"""Bind existing native Compose fragments to the checkout-specific VS Code target."""
from __future__ import annotations

import os
import re
import stat
import sys
from pathlib import Path

TOKEN = re.compile(r'\$\{([A-Z][A-Z0-9_]*):\?[^}]+\}')
SAFE_VALUE = re.compile(r'[a-zA-Z0-9_./:@-]+')
PROJECT = re.compile(r'kaori-dev-fresh-vscode-[0-9a-f]{16}')
SELECTORS = ('FLASK', 'INTEGRATION', 'RESOLVER', 'DATABASE', 'REDIS')
FRAGMENTS = (
    ('compose.secret-store.yml', 'compose.vscode-secret-store.yml'),
    ('compose.fresh-openbao.yml', 'compose.vscode-infrastructure.yml'),
    ('compose.fresh-native.yml', 'compose.vscode-native.yml'),
)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def render(source: str, values: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        require(key in values and SAFE_VALUE.fullmatch(values[key]) is not None,
                'Unexpected native Compose selector')
        return values[key]

    result = TOKEN.sub(replace, source)
    require('${KAORI_FRESH_' not in result and '${KAORI_SECRET_STORE_' not in result,
            'Unresolved native Compose selector')
    return result


def values_for(root: Path, state: Path, project: str, image: str) -> dict[str, str]:
    require(PROJECT.fullmatch(project) is not None and state.name == project, 'Invalid native project')
    require(root.resolve() == root and state.resolve() == state, 'Canonical native paths required')
    require((state / 'checkout').read_text().strip() == str(root)
            and (state / 'web-port').read_text().strip() == '5000'
            and (state / 'install-mode').read_text().strip() == 'native', 'Native target receipt mismatch')
    values = {
        'KAORI_FRESH_NATIVE_DIR': str(state / 'startup'),
        'KAORI_FRESH_PROJECT': project,
        'KAORI_FRESH_WEB_PORT': '5000',
        'KAORI_FRESH_DB_ENV_FILE': str(state / 'postgres-secret-store.env'),
        'KAORI_FRESH_PG_TLS_DIR': str(state / 'pg-tls'),
        'KAORI_FRESH_PUBLIC_CA_FILE': str(state / 'public-ca.crt'),
        'KAORI_FRESH_FRONTEND_DIR': str(state / 'frontend'),
        'KAORI_SECRET_STORE_IMAGE': image,
        'KAORI_SECRET_STORE_ENV_FILE': str(state / 'secret-store.env'),
        'KAORI_SECRET_STORE_CONFIG_DIR': str(state / 'config'),
        'KAORI_SECRET_STORE_AUDIT_DIR': str(state / 'audit'),
    }
    env = (root / '.env').read_text().splitlines()
    for scope in SELECTORS:
        key = scope + '_OPENBAO_VERSION'
        matches = [line.partition('=')[2] for line in env if line.startswith(key + '=')]
        require(len(matches) == 1 and re.fullmatch(r'[1-9][0-9]{0,9}', matches[0]) is not None,
                'Invalid committed native startup version selector')
        values[key] = matches[0]
    return values


def write_owned(path: Path, content: str) -> None:
    if os.path.lexists(path):
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1,
                'Unexpected generated Compose file custody')
        if path.read_text() == content:
            return
    temp = path.with_suffix('.pending')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write(content)
    os.replace(temp, path)


def main(root: Path, state: Path, project: str, image: str) -> None:
    values = values_for(root, state, project, image)
    target = root / 'secrets/devcontainer'
    require(target.resolve() == target and target.is_dir(), 'Canonical generated Compose directory required')
    outputs = {}
    for name, output in FRAGMENTS:
        text = render((root / '.devcontainer' / name).read_text(), values)
        if output == 'compose.vscode-native.yml':
            text = f'name: {project}\n' + text
        outputs[output] = text
    for output, text in outputs.items():
        write_owned(target / output, text)


if __name__ == '__main__':
    try:
        main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    except (OSError, ValueError, IndexError):
        raise SystemExit('ABORT: native DevContainer Compose binding failed; preserve existing state') from None
