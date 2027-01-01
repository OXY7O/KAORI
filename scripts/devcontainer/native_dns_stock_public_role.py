"""Dedicated networkless public DNS writer or non-root reader.

Only a single exact policy generation mount and read-only source code enter
this child. The typed App policy implementation independently verifies the
native signature and target binding, and checks the stock host each boundary.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime

from app.infrastructure_automation.remote_combined_dns_policy import (
    qualify_combined_dns_policy,
    read_protected_combined_dns_policy,
)
from scripts.devcontainer import combined_native_witness_installer as installer
from scripts.devcontainer import native_preinstall_dns_policy_role_job as role
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.native_dns_stock_publication import expected_guard
from scripts.devcontainer.native_preinstall_dns_policy_signer import SignedPreinstallDnsPolicy


def _deny():
    return ValueError('Protected public DNS generation incomplete')


def run_public_role(mode, packet, completion, *, read_current, clock):
    from app.infrastructure_automation.remote_preflight_facts import RemoteFactsTarget
    from app.infrastructure_automation.remote_technical_context import TechnicalInventoryMember, TechnicalReviewContext
    from scripts.devcontainer.portable_native_setup_display import _utc

    expected = expected_guard(packet, completion)
    intent, _ = role.qualify_role_packet(packet, clock=clock)
    row = packet['context']
    context = TechnicalReviewContext(
        **{**row, 'members': tuple(TechnicalInventoryMember(**m) for m in row['members']), 'dns_requirements': ()}
    )
    targets = tuple(RemoteFactsTarget(**t) for t in packet['targets'])
    expires = _utc(packet['scope_expires_at'])
    wire = bytes.fromhex(completion['wire'])
    generation = completion['generation']
    verified = qualify_combined_dns_policy(
        wire,
        root_public_key=intent.pin.public_key,
        expected_fingerprint=generation,
        base_context=context,
        targets=targets,
        scope_expires_at=expires,
        now=clock(),
    )
    signed = SignedPreinstallDnsPolicy(intent.fingerprint, wire, generation, verified)

    def current_intent():
        if read_current() != expected or clock() >= expires:
            raise _deny()
        return intent

    current_intent()
    if mode == 'writer' and os.geteuid() == 0:
        state = installer.publish_preinstall_native_dns_policy(
            intent=intent,
            expected_generation=generation,
            read_current_intent=current_intent,
            read_signed=lambda: signed,
            read_context=lambda: (context, targets, expires),
            read_active_generation=lambda: None,
            clock=clock,
        )
    elif mode == 'reader' and os.geteuid() == 1000:
        observed = read_protected_combined_dns_policy(
            base_context=context,
            targets=targets,
            scope_expires_at=expires,
            now=clock(),
            expected_root_public_key=intent.pin.public_key,
            expected_policy_fingerprint=generation,
        )
        if observed != verified:
            raise _deny()
        state = 'verified'
    else:
        raise _deny()
    current_intent()
    if mode == 'reader':
        # Final actual readonly read follows the last protected host
        # approval/currentness frame, never just a cached successful status.
        if (
            read_protected_combined_dns_policy(
                base_context=context,
                targets=targets,
                scope_expires_at=expires,
                now=clock(),
                expected_root_public_key=intent.pin.public_key,
                expected_policy_fingerprint=generation,
            )
            != verified
            or clock() >= expires
        ):
            raise _deny()
    return dict(state=state, generation=generation, execution_authorized=False, mutation_authorized=False)


def main(mode):
    if mode not in ('writer', 'reader') or sys.stdin.isatty() or sys.stdout.isatty():
        raise _deny()

    def receive():
        raw = sys.stdin.buffer.readline(131073)
        if not raw.endswith(b'\n') or len(raw) > 131072:
            raise _deny()
        value = json.loads(raw)
        if canonical(value) + b'\n' != raw:
            raise _deny()
        return value

    def send(value):
        sys.stdout.buffer.write(canonical(value) + b'\n')
        sys.stdout.buffer.flush()

    initial = receive()
    if type(initial) is not dict or set(initial) != {'packet', 'completion'}:
        raise _deny()

    def read_current():
        send({'op': 'current'})
        response = receive()
        if type(response) is not dict or set(response) != {'value'}:
            raise _deny()
        return response['value']

    result = run_public_role(
        mode, initial['packet'], initial['completion'], read_current=read_current, clock=lambda: datetime.now(UTC)
    )
    send({'result': result})


if __name__ == '__main__':
    try:
        if len(sys.argv) != 2:
            raise _deny()
        main(sys.argv[1])
    except (Exception, KeyboardInterrupt):
        raise SystemExit('ABORT: protected public DNS generation refused') from None
