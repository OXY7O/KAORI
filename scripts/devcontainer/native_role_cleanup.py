"""Standard-library daemon cessation verification for a transient protected role."""

import re
import subprocess

from scripts.devcontainer.combined_native_setup_owner_transport import LABEL


def _deny():
    return ValueError('Protected native role cleanup incomplete; preserve attempt')


def require_signer_child_absent(*, docker_context, name, nonce, image):
    """Read daemon inventory even after the attached CLI process exits."""
    return _require_child_absent(
        args=['docker', '--context', docker_context], label=LABEL, name=name, nonce=nonce, image=image
    )


def require_setup_child_absent(*, nonce, image):
    if (
        type(nonce) is not str
        or re.fullmatch(r'[a-f0-9]{32}', nonce) is None
        or type(image) is not str
        or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
    ):
        raise _deny()
    return _require_child_absent(
        args=['docker'],
        label='org.kaori.native-source-setup',
        name='kaori-native-source-setup-' + nonce,
        nonce=nonce,
        image=image,
    )


def _require_child_absent(*, args, label, name, nonce, image):

    def inventory():
        result = subprocess.run(
            [*args, 'ps', '-a', '--no-trunc', '--filter', 'name=^/' + name + '$', '--format', '{{.ID}}|{{.Names}}'],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        if result.returncode != 0:
            raise _deny()
        return result.stdout.strip().splitlines() if result.stdout.strip() else []

    rows = inventory()
    if not rows:
        return
    if len(rows) != 1:
        raise _deny()
    ident, actual_name = rows[0].split('|')
    if actual_name != name or re.fullmatch(r'[a-f0-9]{64}', ident) is None:
        raise _deny()
    probe = subprocess.run(
        [
            *args,
            'inspect',
            '--type',
            'container',
            '--format',
            '{{.Name}}|{{.Image}}|{{.Id}}|{{index .Config.Labels "' + label + '"}}',
            ident,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if probe.returncode != 0 or probe.stdout.strip().split('|') != ['/' + name, image, ident, nonce]:
        raise _deny()
    subprocess.run([*args, 'rm', '-f', ident], check=True, capture_output=True, timeout=30)
    if inventory():
        raise _deny()
    # Cessation was restored, but the earlier result is uncertain.
    raise _deny()
