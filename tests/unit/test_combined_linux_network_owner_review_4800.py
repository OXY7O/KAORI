from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer.combined_linux_native_sources import (
    EndpointPolicyObservation,
    LocalSourceBinding,
    SourceRefused,
)
from scripts.devcontainer.combined_linux_network_authority import NetworkPolicyAuthority, canonical_statement
from scripts.devcontainer.combined_linux_network_owner_review import (
    EndpointCompleteness,
    ForwardingEvidence,
    prepare_network_policy_review,
    sign_network_policy_review,
)
from scripts.devcontainer.combined_linux_path_policy import NativePathCandidate, packets_for_asset


@pytest.fixture
def cohort():
    key = Ed25519PrivateKey.generate()
    authority = NetworkPolicyAuthority(key.public_key().public_bytes_raw(), 'a' * 64, 'b' * 64)
    assets = ('master', 'worker1', 'worker2')
    inventory = {a: {'address': f'10.0.0.{i + 1}'} for i, a in enumerate(assets)}
    paths = tuple(
        [
            SimpleNamespace(kind='api', source_asset=w, destination_asset=assets[0], protocol='tcp', port=6443)
            for w in assets[1:]
        ]
        + [
            SimpleNamespace(kind='kubelet', source_asset=assets[0], destination_asset=w, protocol='tcp', port=10250)
            for w in assets[1:]
        ]
        + [
            SimpleNamespace(kind='vxlan', source_asset=a, destination_asset=b, protocol='udp', port=4789)
            for a in assets
            for b in assets
            if a != b
        ]
    )
    endpoint = {
        a: EndpointPolicyObservation(
            LocalSourceBinding(
                'network_path_policy', a, sha256(a.encode()).hexdigest(), 'c' * 64, network_namespace_ref='d' * 64
            ),
            'unknown',
            'unknown',
            'e' * 64,
            path_candidates=tuple(NativePathCandidate(p, 'allowed') for p in packets_for_asset(inventory, paths, a)),
        )
        for a in assets
    }
    complete = {
        a: EndpointCompleteness(
            authority,
            a,
            sha256(canonical_statement(asdict(o))).hexdigest(),
            'f' * 64,
            tuple((c.packet, 'allowed') for c in o.path_candidates),
        )
        for a, o in endpoint.items()
    }
    now = datetime.now(UTC)
    end = now + timedelta(seconds=90)
    current = [now]
    scope = '1' * 64
    ports = dict(
        scope=scope,
        authority=authority,
        inventory=inventory,
        paths=paths,
        read_scope=lambda: scope,
        read_authority=lambda: authority,
        read_inventory=lambda: inventory,
        read_paths=lambda: paths,
        read_endpoint=endpoint.__getitem__,
        read_completeness=complete.__getitem__,
        read_forwarding=lambda p: ForwardingEvidence(authority, p, 'allowed', '2' * 64),
        clock=lambda: current[0],
        not_before=now,
        not_after=end,
        issued_at=now,
        expires_at=end,
    )
    return ports, key, endpoint, complete, current


def test_exact_review_signs_only_approved_current_authority(cohort):
    ports, key, _, _, _ = cohort
    review = prepare_network_policy_review(**ports)
    calls = []

    def sign(data):
        calls.append(data)
        return key.sign(data)

    with pytest.raises(SourceRefused):
        sign_network_policy_review(review, read_approval=lambda: '3' * 64, sign=sign, **ports)
    assert calls == []
    wire = sign_network_policy_review(review, read_approval=lambda: review.fingerprint, sign=sign, **ports)
    assert wire and calls == [review.statement]


def test_unknown_candidate_not_promoted_by_owner(cohort):
    ports, _, endpoint, complete, _ = cohort
    observed = endpoint['master']
    endpoint['master'] = replace(
        observed,
        path_candidates=(replace(observed.path_candidates[0], candidate='unknown'), *observed.path_candidates[1:]),
    )
    complete['master'] = replace(
        complete['master'], observation_sha256=sha256(canonical_statement(asdict(endpoint['master']))).hexdigest()
    )
    with pytest.raises(SourceRefused):
        prepare_network_policy_review(**ports)


def test_changed_completeness_or_expiry_refuses_before_signing(cohort):
    ports, key, _, complete, current = cohort
    review = prepare_network_policy_review(**ports)
    complete['master'] = replace(complete['master'], evidence_ref='9' * 64)
    calls = []

    def sign(data):
        calls.append(data)
        return key.sign(data)

    with pytest.raises(SourceRefused):
        sign_network_policy_review(review, read_approval=lambda: review.fingerprint, sign=sign, **ports)
    assert not calls
    current[0] = ports['expires_at']
    with pytest.raises(SourceRefused):
        prepare_network_policy_review(**ports)


def test_forwarding_from_unselected_authority_refused(cohort):
    ports, _, _, _, _ = cohort
    authority = NetworkPolicyAuthority(Ed25519PrivateKey.generate().public_key().public_bytes_raw(), '1' * 64, '2' * 64)
    with pytest.raises(SourceRefused):
        prepare_network_policy_review(
            **dict(ports, read_forwarding=lambda p: ForwardingEvidence(authority, p, 'allowed', '2' * 64))
        )


def test_approval_read_cannot_change_completeness_before_signature(cohort):
    ports, key, _, complete, _ = cohort
    review = prepare_network_policy_review(**ports)
    calls = []

    def approval():
        complete['master'] = replace(complete['master'], evidence_ref='9' * 64)
        return review.fingerprint

    def sign(data):
        calls.append(data)
        return key.sign(data)

    with pytest.raises(SourceRefused):
        sign_network_policy_review(review, read_approval=approval, sign=sign, **ports)
    assert calls == []
