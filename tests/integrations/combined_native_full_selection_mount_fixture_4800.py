"""Actual isolated full selection writer/reader: wholly synthetic public inputs."""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import combined_native_full_selection_install as selection
from scripts.devcontainer import combined_native_installation_delivery as delivery
from scripts.devcontainer import combined_native_installation_package as package
from scripts.devcontainer.combined_native_policy_review_install import qualify_native_policy_reader_scope
from scripts.devcontainer.combined_native_witness_producer import NativePublicPin, NativeWitnessScope
from scripts.devcontainer.combined_result_deployment import decode_combined_plan
from scripts.devcontainer.portable_technical_witness_install import CompletedTechnicalCustody, PriorCustody


def fixture(role, volume):
    if re.fullmatch(r'kaori-selection-fixture-[0-9a-f]{12}', volume) is None:
        raise RuntimeError('Disposable fixture only')
    selection.VOLUME = delivery.VOLUME = volume
    data = json.loads(Path('/fixture/public.json').read_bytes())
    scope = NativeWitnessScope(**data['scope'])

    def clock():
        return datetime.fromisoformat(data['now'])

    source = {
        p: package.NativeProviderSource(p, NativePublicPin(bytes.fromhex(x['key']), x['authority_ref']), x['ref'])
        for p, x in data['sources'].items()
    }
    pins = {p: NativePublicPin(bytes.fromhex(x['key']), x['ref']) for p, x in data['pins'].items()}
    custody = CompletedTechnicalCustody(
        data['origin'],
        bytes.fromhex(data['intake']),
        bytes.fromhex(data['proof']),
        PriorCustody(tuple(data['prior_workloads']), tuple(data['prior_roots'])),
        tuple(tuple(x) for x in data['custody_pins']),
    )
    root = bytes.fromhex(data['root'])
    excluded = tuple(bytes.fromhex(x) for x in data['excluded'])
    read = dict(
        read_scope=lambda: scope,
        read_custody=lambda: custody,
        read_custody_origin=lambda: custody.origin,
        qualify_custody_origin=lambda origin, current: origin == current.source,
        read_owner_authorities=lambda: (root, excluded),
        read_native_pin=pins.get,
        read_provider_source=source.get,
        read_policy_generation=lambda: data['policy_generation'],
        clock=clock,
    )
    intent = package.prepare_installation_intent(
        scope=scope,
        issued_at=datetime.fromisoformat(data['issued']),
        expires_at=datetime.fromisoformat(data['expires']),
        deployment_root=root,
        excluded_keys=excluded,
        **read,
    )
    assert intent.fingerprint == data['intent']
    args = dict(
        intent=intent, expected_fingerprint=data['expected_fingerprint'], read_approval=lambda: data['intent'], **read
    )
    if role == 'package':
        assert delivery.install_public_package(bytes.fromhex(data['wire']), **args) == 'published'
        print('NATIVE_FULL_SELECTION_PACKAGE=PASS')
        return
    installed = delivery.read_public_package(**args)

    def read_role_mounts():
        return dict(installed.topology.roles)

    plan = decode_combined_plan(bytes.fromhex(data['deployment']))
    kwargs = dict(
        expected_deployment=plan,
        read_deployment=lambda: plan,
        package_read_ports=args,
        read_role_mounts=read_role_mounts,
    )
    if role == 'write':
        assert selection.install_full_selection(**kwargs) == 'published'
        assert selection.install_full_selection(**kwargs) == 'already-recorded'
        print('NATIVE_FULL_SELECTION_WRITER=PASS; no request or signing')
        return
    policy = qualify_native_policy_reader_scope(package_read_ports=args, read_role_mounts=read_role_mounts)
    expected = selection.full_selection_record(plan, policy, clock=clock)
    if role == 'read':
        assert selection.read_protected_full_selection(expected, clock=clock) == expected
        from dataclasses import replace

        try:
            selection.read_protected_full_selection(replace(expected, public_package_fingerprint='0' * 64), clock=clock)
        except AutomationPilotDenied:
            pass
        else:
            raise AssertionError('wrong package accepted')
        print('NATIVE_FULL_SELECTION_READER=PASS; nonroot exact read-only selector')
    elif role == 'refuse':
        try:
            selection.read_protected_full_selection(expected, clock=clock)
        except AutomationPilotDenied:
            print('NATIVE_FULL_SELECTION_REQUIRED_REFUSAL=PASS')
        else:
            raise AssertionError('unqualified selection mount accepted')
    else:
        raise AssertionError('unknown fixture role')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(1)
    fixture(sys.argv[1], sys.argv[2])
