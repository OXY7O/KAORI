"""Disposable stock-Python operator launcher harness.

The fixture substitutes only synthetic current deployment binding and volume
names. Production launcher creates/reads exact approval, reserves claim,
holds native child lease/cessation and stores pending public evidence.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from scripts.devcontainer import fresh_native_custody_portable_launch as launch
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_custody_records as records
from scripts.devcontainer import fresh_native_custody_retirement as finish
from scripts.devcontainer import portable_worker_custody_setup as worker_setup

MODULE = 'tests.integrations.fresh_native_custody_job_fixture_4800'


def main():
    if len(sys.argv) != 8:
        raise SystemExit('Disposable stock parent only')
    state_volume, pin_volume, project, cluster, revision, image, checkout = sys.argv[1:]
    suffix = project.removeprefix('kaori-dev-fresh-vscode-')
    if (
        re.fullmatch(r'[a-f0-9]{16}', suffix) is None
        or state_volume != 'kaori-fresh-job-qa-state-' + suffix
        or pin_volume != 'kaori-fresh-job-qa-pin-' + suffix
    ):
        raise SystemExit('Disposable bound volume only')
    assert not any(
        name == 'app' or name.startswith('app.') or name == 'flask' or name.startswith('cryptography')
        for name in sys.modules
    )
    binding = public.Binding(project, cluster, revision, image)
    finish.PARENT = Path('/fixture')
    worker_setup.VOLUME = state_volume
    launch._issuer_volume = lambda binding: pin_volume
    # The surrounding canonical fresh bootstrap locks/workspace are
    # explicitly fixture-simulated; actual protected native children and
    # exact state file checks run unchanged.
    finish.current_binding = lambda p, c, retired: (
        (binding, checkout)
        if (p, c, retired) == (project, cluster, False)
        else (_ for _ in ()).throw(ValueError('foreign fixture binding'))
    )
    state = finish._state(project)
    value = public.qualify_cohort(
        binding,
        tuple((state / relative / 'intake.json').read_bytes() for relative in records.GROUPS),
        datetime.now(UTC),
    )
    original = launch.job_command

    def command(value, *, checkout, phase, lease_nonce=None):
        args = original(value, checkout=checkout, phase=phase, lease_nonce=lease_nonce)
        idx = args.index(image)
        args[idx:idx] = ['--mount', f'type=bind,source={checkout}/tests,target=/workspace/kaori/tests,readonly']
        mid = args.index('-m', idx)
        if args[mid + 1] != 'scripts.devcontainer.fresh_native_custody_job':
            raise ValueError('Unexpected fixture child')
        args[mid + 1 : mid + 2] = [MODULE, 'job', state_volume, pin_volume]
        return args

    launch.job_command = command
    original_invoke = launch._invoke

    def invoke(value, checkout, phase, data):
        try:
            result = original_invoke(value, checkout, phase, data)
        except Exception:
            print('FRESH_FIXTURE_STOCK_PHASE=' + phase + '; refused', file=sys.stderr, flush=True)
            raise
        print('FRESH_FIXTURE_STOCK_PHASE=' + phase + '; pass', file=sys.stderr, flush=True)
        return result

    launch._invoke = invoke
    root = sys.stdin.buffer.read(4098).decode('ascii').removesuffix(chr(10))
    receipt = (state / 'fixture-owner-approval.json').read_bytes()
    result = launch.launch_and_store(value, receipt, root)
    saved = (state / public.PENDING_FILE).read_bytes()
    if public.read_pending_record(binding, value.raw_intakes, saved) != result:
        raise ValueError('Stored pending mismatch')
    sys.stdout.buffer.write(public.canonical(json.loads(saved)['pending']))


if __name__ == '__main__':
    main()
