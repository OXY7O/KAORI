"""The native source adapters cannot infer trust or broad policy."""

from hashlib import sha256

import pytest

from scripts.devcontainer import combined_linux_native_sources as native


def test_dns_answers_bounded_and_nonlocal():
    assert native.dns_answers(b'192.0.2.10 STREAM x.example\n192.0.2.10 DGRAM x.example\n') == ('192.0.2.10',)
    for raw in (b'127.0.0.1 STREAM x\n', b'not-an-ip STREAM x\n', b'192.0.2.10 BAD x\n'):
        with pytest.raises(native.SourceRefused):
            native.dns_answers(raw)


def test_actual_kernel_policy_only_observes_simple_complete_endpoint_policy():
    raw = b'{"nftables":[{"metainfo":{"version":"1.0"}},{"table":{"family":"inet","name":"filter"}},{"chain":{"family":"inet","table":"filter","name":"input","type":"filter","hook":"input","prio":0,"policy":"drop"}},{"chain":{"family":"inet","table":"filter","name":"output","type":"filter","hook":"output","prio":0,"policy":"accept"}}]}'
    assert native.endpoint_policy(raw) == ('denied', 'allowed')
    assert native.endpoint_policy(b'{"nftables":[]}') == ('unknown', 'unknown')
    with_rule = raw[:-2] + b',{"rule":{"family":"inet","table":"filter","chain":"input","expr":[]}}]}'
    assert native.endpoint_policy(with_rule) == ('unknown', 'unknown')


def test_native_policy_listing_is_not_command_execution():
    uid = b'lab:x:1001:1001:Lab:/home/lab:/bin/bash\n'
    policy = b'Matching Defaults entries for lab on labhost:\n    env_reset\n\nUser lab may run the following commands on labhost:\n    (ALL : ALL) NOPASSWD: ALL\n'
    assert native.privilege_metadata(uid, policy, principal='lab', expected_uid=1001) == 'eligible'
    assert (
        native.privilege_metadata(uid, policy + b'    (root) !/usr/bin/bash\n', principal='lab', expected_uid=1001)
        == 'unknown'
    )
    assert (
        native.privilege_metadata(uid, policy.replace(b'NOPASSWD:', b'PASSWD:'), principal='lab', expected_uid=1001)
        == 'unknown'
    )
    assert native.privilege_metadata(uid, policy, principal='lab', expected_uid=1002) == 'unknown'
    assert (
        native.privilege_metadata(
            uid, policy.replace(b'env_reset', b'env_reset, requiretty'), principal='lab', expected_uid=1001
        )
        == 'unknown'
    )


def test_independent_clock_requires_actual_sync_and_bounded_monotonic_sample():
    assert native.clock_sample(b'yes\n', b'yes\n', epoch_ms=1000, elapsed_ms=15) == 1000
    for state, elapsed in [(b'no\n', 1), (b'yes\n', 5001), (b'yes\n', -1)]:
        with pytest.raises(native.SourceRefused):
            native.clock_sample(b'yes\n', state, epoch_ms=1000, elapsed_ms=elapsed)


def test_local_binding_checks_exact_owner_admitted_identity(monkeypatch):
    binding = native.LocalSourceBinding('dns_resolution', 'asset1', '1' * 64, '2' * 64, resolver_fingerprint='3' * 64)
    monkeypatch.setattr(native, '_machine_fingerprint', lambda: '1' * 64)
    monkeypatch.setattr(native, '_implementation_fingerprint', lambda: '2' * 64)
    native.qualify_local_binding(binding, 'dns_resolution')
    with pytest.raises(native.SourceRefused):
        native.qualify_local_binding(binding, 'network_path_policy')
    monkeypatch.setattr(native, '_machine_fingerprint', lambda: sha256(b'different').hexdigest())
    with pytest.raises(native.SourceRefused):
        native.qualify_local_binding(binding, 'dns_resolution')


def test_endpoint_allow_is_not_end_to_end_network_authority():
    src = native.LocalSourceBinding('network_path_policy', 'a', '1' * 64, '2' * 64, network_namespace_ref='3' * 64)
    dst = native.LocalSourceBinding('network_path_policy', 'b', '4' * 64, '2' * 64, network_namespace_ref='5' * 64)
    path = ('api', 'a', 'b', 'tcp', 6443)
    a = native.EndpointPolicyObservation(src, 'allowed', 'allowed', 'a' * 64)
    b = native.EndpointPolicyObservation(dst, 'allowed', 'allowed', 'b' * 64)
    denied = native.EndpointPolicyObservation(dst, 'denied', 'allowed', 'b' * 64)
    external = native.ExternalPathObservation(path, 'allowed', 'c' * 64)
    assert native.qualify_path(a, b, None, path)[0] == 'unknown'
    assert native.qualify_path(a, denied, external, path)[0] == 'denied'
    assert native.qualify_path(a, b, external, path)[0] == 'allowed'
    with pytest.raises(native.SourceRefused):
        native.qualify_path(a, b, native.ExternalPathObservation(path, 'allowed', 'not-a-digest'), path)
    with pytest.raises(native.SourceRefused):
        native.qualify_path(
            a, b, native.ExternalPathObservation(('api', 'a', 'b', 'tcp', 443), 'allowed', 'c' * 64), path
        )
    with pytest.raises(native.SourceRefused):
        native.qualify_path(a, a, external, path)


def test_clock_capture_cannot_invent_or_replay_windows(monkeypatch):
    binding = native.LocalSourceBinding('independent_clock_reference', 'ref', '1' * 64, '2' * 64)
    readings = iter((1000, 1010, 1020, 1030, 1040, 1050))
    monkeypatch.setattr(native, 'observe_reference_clock', lambda actual: next(readings))
    clock = native.ReferenceClockCapture(binding, ('a', 'b', 'c'))
    with pytest.raises(native.SourceRefused):
        clock.rows('a' * 64)
    with pytest.raises(native.SourceRefused):
        clock.begin('a')
    clock.arm(binding, ('a', 'b', 'c'), 'a' * 64, 1000)
    clock.begin('a')
    with pytest.raises(native.SourceRefused):
        clock.begin('a')
    clock.end('a')
    clock.begin('b')
    clock.end('b')
    clock.begin('c')
    clock.end('c')
    assert clock.rows('a' * 64) == {
        'reference_synchronized': True,
        'windows': [
            {'asset_id': 'a', 'before_epoch_ms': 1000, 'after_epoch_ms': 1010},
            {'asset_id': 'b', 'before_epoch_ms': 1020, 'after_epoch_ms': 1030},
            {'asset_id': 'c', 'before_epoch_ms': 1040, 'after_epoch_ms': 1050},
        ],
    }
    with pytest.raises(native.SourceRefused):
        clock.rows('a' * 64)


def test_reference_capture_refuses_concurrent_close(monkeypatch):
    binding = native.LocalSourceBinding('independent_clock_reference', 'ref', '1' * 64, '2' * 64)
    capture = native.ReferenceClockCapture(binding, ('a', 'b', 'c'))
    capture.arm(binding, ('a', 'b', 'c'), 'a' * 64, 1000)

    def sample(actual):
        with pytest.raises(native.SourceRefused):
            capture.close()
        return 1000

    monkeypatch.setattr(native, 'observe_reference_clock', sample)
    capture.begin('a')
    capture.close()
    with pytest.raises(native.SourceRefused):
        capture.end('a')


def test_exact_native_ordered_sudo_policy_for_default_root():
    uid = b'lab:x:1001:1001:Lab:/home/lab:/bin/bash\n'
    head = (
        b'Matching Defaults entries for lab on labhost:\n'
        b'    env_reset, mail_badpass, secure_path=/usr/local/sbin\\:/usr/bin, use_pty\n\n'
        b'User lab may run the following commands on labhost:\n'
    )
    normal = b'    (ALL : ALL) ALL\n    (ALL) NOPASSWD: ALL\n'

    def qualify(listing):
        return native.privilege_metadata(uid, listing, principal='lab', expected_uid=1001)

    assert qualify(head + normal) == 'eligible'
    assert qualify(head + b'    (ALL) NOPASSWD: ALL\n') == 'eligible'
    assert qualify(head + b'    (root) NOPASSWD: ALL\n') == 'eligible'
    for policy in (
        head + b'    (ALL) NOPASSWD: ALL\n    (ALL : ALL) ALL\n',
        head + normal + b'    (root) !/usr/bin/bash\n',
        head + normal + b'    (root) PASSWD: ALL\n',
        head + b'    (other) NOPASSWD: ALL\n',
        head.replace(b'use_pty', b'runas_default=other') + normal,
        head.replace(b'use_pty', b'NOEXEC') + normal,
        head.replace(b'\\:', b'\\q') + normal,
    ):
        assert qualify(policy) == 'unknown'


@pytest.fixture
def rhel_sudo_listing():
    account = b'lab:x:1001:1001:Lab:/home/lab:/bin/bash\n'
    policy = (
        b'Matching Defaults entries for lab on labhost:\n'
        b'    !visiblepw, always_set_home, match_group_by_gid, always_query_group_plugin, env_reset, '
        b'env_keep="COLORS DISPLAY HOSTNAME HISTSIZE KDEDIR LS_COLORS", '
        b'env_keep+="MAIL PS1 PS2 QTDIR USERNAME LANG LC_ADDRESS LC_CTYPE", '
        b'env_keep+="LC_COLLATE LC_IDENTIFICATION LC_MEASUREMENT LC_MESSAGES", '
        b'env_keep+="LC_MONETARY LC_NAME LC_NUMERIC LC_PAPER LC_TELEPHONE", '
        b'env_keep+="LC_TIME LC_ALL LANGUAGE LINGUAS _XKB_CHARSET XAUTHORITY", '
        b'secure_path=/sbin\\:/bin\\:/usr/sbin\\:/usr/bin\n\n'
        b'User lab may run the following commands on labhost:\n    (ALL) NOPASSWD: ALL\n'
    )
    return account, policy


def test_rhel_standard_sudo_defaults_preserve_exact_eligible_root_listing(rhel_sudo_listing):
    account, listing = rhel_sudo_listing
    assert native.privilege_metadata(account, listing, principal='lab', expected_uid=1001) == 'eligible'
    for changed in (
        listing.replace(b'COLORS DISPLAY', b'LD_PRELOAD DISPLAY'),
        listing.replace(b'!visiblepw', b'requiretty'),
        listing.replace(b'always_set_home', b'runas_default=other'),
        listing.replace(b'NOPASSWD', b'PASSWD'),
        listing + b'    (root) !/usr/bin/bash\n',
    ):
        assert native.privilege_metadata(account, changed, principal='lab', expected_uid=1001) == 'unknown'


def test_authselect_nsswitch_allows_only_exact_root_controlled_target(tmp_path):
    import os

    if os.geteuid() != 0:
        pytest.skip('disposable root-owned path fixture')
    etc = tmp_path / 'etc'
    etc.mkdir(mode=0o755)
    authselect = etc / 'authselect'
    authselect.mkdir(mode=0o755)
    expected = authselect / 'nsswitch.conf'
    expected.write_bytes(b'hosts: files dns\n')
    expected.chmod(0o644)
    origin = etc / 'nsswitch.conf'
    origin.symlink_to(expected)
    assert native._read_nsswitch_policy(origin, expected) == b'hosts: files dns\n'
    expected.chmod(0o666)
    with pytest.raises(native.SourceRefused):
        native._read_nsswitch_policy(origin, expected)
    expected.chmod(0o644)
    other = etc / 'other'
    other.write_bytes(b'hosts: files dns\n')
    origin.unlink()
    origin.symlink_to(other)
    with pytest.raises(native.SourceRefused):
        native._read_nsswitch_policy(origin, expected)


def test_authselect_refuses_indirect_symlink_even_if_it_resolves_to_expected(tmp_path):
    import os

    if os.geteuid() != 0:
        pytest.skip('disposable root-owned path fixture')
    etc = tmp_path / 'etc'
    etc.mkdir(mode=0o755)
    authselect = etc / 'authselect'
    authselect.mkdir(mode=0o755)
    expected = authselect / 'nsswitch.conf'
    expected.write_bytes(b'hosts: files dns\n')
    expected.chmod(0o644)
    intermediate = etc / 'intermediate'
    intermediate.symlink_to(expected)
    origin = etc / 'nsswitch.conf'
    origin.symlink_to(intermediate)
    with pytest.raises(native.SourceRefused):
        native._read_nsswitch_policy(origin, expected)


def test_stock_capture_uses_exact_installed_implementation_and_native_binding(monkeypatch):
    monkeypatch.setattr(native, '_machine_fingerprint', lambda: '1' * 64)
    monkeypatch.setattr(native, '_implementation_fingerprint', lambda: '2' * 64)
    monkeypatch.setattr(native, 'resolver_policy_fingerprint', lambda: '3' * 64)
    monkeypatch.setattr(native, '_network_namespace_fingerprint', lambda: '4' * 64)
    assert native.capture_local_binding('dns_resolution', 'lab-asset', expected_implementation='2' * 64) == (
        native.LocalSourceBinding('dns_resolution', 'lab-asset', '1' * 64, '2' * 64, resolver_fingerprint='3' * 64)
    )
    assert (
        native.capture_local_binding(
            'network_path_policy', 'lab-asset', expected_implementation='2' * 64
        ).network_namespace_ref
        == '4' * 64
    )
    with pytest.raises(native.SourceRefused):
        native.capture_local_binding('dns_resolution', 'lab-asset', expected_implementation='9' * 64)
    with pytest.raises(native.SourceRefused):
        native.capture_local_binding(
            'dns_resolution', 'lab-asset', expected_implementation='2' * 64, principal='lab', uid=1001
        )
    with pytest.raises(native.SourceRefused):
        native.capture_local_binding('independent_clock_reference', 'lab-asset', expected_implementation='2' * 64)


def test_stock_capture_refuses_drift_and_ineligible_privilege(monkeypatch):
    monkeypatch.setattr(native, '_machine_fingerprint', lambda: '1' * 64)
    monkeypatch.setattr(native, '_implementation_fingerprint', lambda: '2' * 64)
    resolver = iter(('3' * 64, '4' * 64))
    monkeypatch.setattr(native, 'resolver_policy_fingerprint', lambda: next(resolver))
    with pytest.raises(native.SourceRefused):
        native.capture_local_binding('dns_resolution', 'lab', expected_implementation='2' * 64)
    monkeypatch.setattr(
        native,
        'observe_privilege_policy',
        lambda binding, principal, uid: native.PrivilegeObservation(binding, 'unknown', 'a' * 64),
    )
    with pytest.raises(native.SourceRefused):
        native.capture_local_binding(
            'privileged_identity', 'lab', expected_implementation='2' * 64, principal='lab', uid=1001
        )


def test_composite_native_implementation_refuses_classifier_drift(monkeypatch):
    original = native._read_regular

    def changed(path, limit, *, owners=(0,)):
        raw = original(path, limit, owners=owners)
        if path.name == 'combined_linux_path_policy.py':
            return raw + b'\n# unexpected'
        return raw

    assert native._implementation_fingerprint() == native._LOADED_IMPLEMENTATION
    monkeypatch.setattr(native, '_read_regular', changed)
    with pytest.raises(native.SourceRefused):
        native._implementation_fingerprint()
