"""Disposable actual mounts for independently qualified public installer status.

Synthetic six custody roots, no registered independent providers, no live
provider or role. Web receives only the redacted read-only status file.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from test_remote_technical_context_summary_4800 import _context
from test_remote_technical_signed_handoff_4800 import _TARGETS

from app.infrastructure_automation import remote_combined_setup_status as status
from app.infrastructure_automation.remote_combined_technical_context import CombinedTechnicalContextSnapshot
from scripts.devcontainer import combined_native_installation_delivery as package_delivery
from scripts.devcontainer import combined_native_setup_status_delivery as delivery
from scripts.devcontainer import portable_docker
from tests.integrations.combined_native_installation_delivery_fixture_4800 import _END, _NOW, _SCOPE, ports


def fixture(role, volume):
    if re.fullmatch(r'kaori-status-fixture-[0-9a-f]{12}', volume) is None:
        raise RuntimeError('Disposable fixture only')
    package_delivery.VOLUME = delivery.VOLUME = portable_docker.VOLUME = volume
    data = json.loads(Path('/fixture/public.json').read_bytes())
    intent, p = ports(data)
    args = dict(intent=intent, expected_fingerprint=data['fingerprint'], **p)
    if role in ('write', 'installer-read'):
        package = package_delivery.read_public_package(**args)

        def read_roles():
            return dict(package.topology.roles)

        kwargs = dict(package_read_ports=args, read_role_mounts=read_roles)
        if role == 'write':
            assert delivery.install_native_setup_status(**kwargs) == 'published'
            assert delivery.install_native_setup_status(**kwargs) == 'already-recorded'
            print('NATIVE_SETUP_STATUS_WRITER=PASS; exact create-only projection')
        else:
            raw = delivery.read_installed_setup_status(**kwargs)
            assert status.parse_setup_status(raw)['registered'] == []
            fragment = delivery.setup_status_workspace_fragment(**kwargs)
            mount = fragment['services']['workspace']['volumes'][0]
            assert mount['read_only'] is True and mount['volume']['subpath'].endswith(intent.fingerprint)
            print('NATIVE_SETUP_STATUS_INSTALLER_READ=PASS; protected public mount')
        return
    base = _context()
    target = CombinedTechnicalContextSnapshot(
        base, _TARGETS, base.fingerprint(_TARGETS), 'a' * 40, 'b' * 40, _SCOPE.ee_digest, _END
    )
    source = SimpleNamespace(fingerprint=_SCOPE.source_review_fingerprint, revision=target.source_revision)
    posture = status.read_native_setup_status(source=source, target=target, now=_NOW + timedelta(seconds=1))
    if role == 'web-read':
        assert posture.state == 'setup_required' and posture.registered_count == 0 and len(posture.remaining) == 4
        assert posture.execution_authorized is posture.full_preflight_verified is False
        assert 'Clock Reference' in posture.remaining
        print('NATIVE_SETUP_STATUS_WEB_READ=PASS; nonroot, no package or signer')
    elif role == 'web-refuse':
        assert posture.state == 'unqualified' and posture.registered_count is None
        print('NATIVE_SETUP_STATUS_WEB_REFUSAL=PASS')
    elif role == 'web-absent':
        assert posture.state == 'not_recorded' and posture.registered_count is None
        print('NATIVE_SETUP_STATUS_WEB_ABSENCE=PASS')
    else:
        raise AssertionError('unknown fixture role')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(1)
    fixture(sys.argv[1], sys.argv[2])
