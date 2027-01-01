"""Protected one-purpose DNS role transport and mounted custody requalification."""

import pytest
from test_combined_native_installation_package_4800 import package_fixture as package_fixture
from test_combined_native_witness_producer_4800 import prepared as prepared
from test_native_preinstall_dns_policy_signer_4800 import candidate as candidate
from test_native_preinstall_dns_policy_signer_4800 import transport_fixture
from test_remote_combined_technical_witness_4800 import witness_fixture as witness_fixture

from app.infrastructure_automation.source import AutomationPilotDenied
from scripts.devcontainer import native_preinstall_dns_policy_role_job as job


def test_exact_dns_role_command_only_mounts_existing_fixed_custody(candidate):
    f, intent, read, _ = candidate
    command = job.dns_policy_role_command(
        intent, read['read_custody'](), checkout='/home/fixture/KAORI', nonce='a' * 32
    )
    mounts = [command[i + 1] for i, arg in enumerate(command) if arg == '--mount']
    assert len(mounts) == 6  # two code mounts and four protected public/native workload mounts
    assert sum('technical-dns-policy.pem' in mount for mount in mounts) == 1
    assert all('readonly' in mount for mount in mounts)
    assert not any(
        'docker.sock' in mount or 'root.key' in mount or 'identities/technical-dns.pem' in mount for mount in mounts
    )
    assert command[command.index('--user') + 1] == '1000:1000'
    assert command[-3:] == ['-B', '-m', 'scripts.devcontainer.native_preinstall_dns_policy_role_job']


def test_bounded_role_packet_only_signs_exact_native_dns_policy(candidate, monkeypatch):
    f, intent, read, claim = candidate
    packet = job.build_role_packet(intent, **read)
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    snapshot = read['read_custody']()
    claim.claim_once(intent.fingerprint)
    guard = job.current_reply(intent)
    frames = []
    result = job.sign_role_packet(
        packet,
        read_mounted=lambda name: snapshot.intake if name == 'intake.json' else snapshot.proof,
        read_current=lambda: frames.append(True) or guard,
        clock=read['clock'],
    )
    assert result == f['keys']['dns-policy'].sign(intent.review.statement)
    assert len([p for p in calls if '/sign/' in p]) == 1
    assert len(frames) >= 3


@pytest.mark.parametrize(
    'change', ('wrong-local-intake', 'wrong-local-proof', 'wrong-claim', 'approval-withdrawn', 'late-claim')
)
def test_dns_role_packet_refuses_changed_independent_authority_and_mount(candidate, monkeypatch, change):
    f, intent, read, _ = candidate
    packet = job.build_role_packet(intent, **read)
    calls = []
    transport_fixture(monkeypatch, f, intent, calls=calls)
    snapshot = read['read_custody']()

    def local(name):
        if name == 'intake.json':
            return b'wrong' if change == 'wrong-local-intake' else snapshot.intake
        return b'wrong' if change == 'wrong-local-proof' else snapshot.proof

    def current():
        result = job.current_reply(intent)
        if change == 'wrong-claim' or change == 'late-claim' and any('/keys/' in path for path in calls):
            result['claim_fingerprint'] = '0' * 64
        if change == 'approval-withdrawn':
            result['policy_approval'] = None
        return result

    with pytest.raises(AutomationPilotDenied):
        job.sign_role_packet(packet, read_mounted=local, read_current=current, clock=read['clock'])
    assert not any('/sign/' in path for path in calls)
