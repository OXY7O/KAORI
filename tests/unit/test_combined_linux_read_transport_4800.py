import hashlib
import json
import os
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from scripts.devcontainer import combined_linux_native_sources as sources
from scripts.devcontainer import combined_linux_read_transport as transport


def cert(root, name, ca=False):
    key, crt = root / (name + '.key'), root / (name + '.crt')
    if ca:
        args = [
            'req',
            '-new',
            '-x509',
            '-newkey',
            'rsa:2048',
            '-nodes',
            '-days',
            '1',
            '-subj',
            '/CN=FixtureCA',
            '-keyout',
            str(key),
            '-out',
            str(crt),
        ]
        subprocess.run(['openssl', *args], check=True, capture_output=True)
    else:
        csr = root / (name + '.csr')
        subprocess.run(
            [
                'openssl',
                'req',
                '-new',
                '-newkey',
                'rsa:2048',
                '-nodes',
                '-subj',
                '/CN=' + name,
                '-keyout',
                str(key),
                '-out',
                str(csr),
            ],
            check=True,
            capture_output=True,
        )
        ext = root / (name + '.ext')
        ext.write_text('subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth,clientAuth\n')
        subprocess.run(
            [
                'openssl',
                'x509',
                '-req',
                '-in',
                str(csr),
                '-CA',
                str(root / 'ca.crt'),
                '-CAkey',
                str(root / 'ca.key'),
                '-CAcreateserial',
                '-days',
                '1',
                '-extfile',
                str(ext),
                '-out',
                str(crt),
            ],
            check=True,
            capture_output=True,
        )
    return crt, key


def pin(crt):
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(crt.read_text())).hexdigest()


class TransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.ca, _ = cert(cls.root, 'ca', True)
        cls.server_cert, cls.server_key = cert(cls.root, 'server')
        cls.client_cert, cls.client_key = cert(cls.root, 'client')
        cls.foreign_cert, cls.foreign_key = cert(cls.root, 'foreign')

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def session(self, purpose, *, network_paths=(), **fields):
        binding = sources.LocalSourceBinding(
            purpose, 'asset-one', sources._machine_fingerprint(), sources._implementation_fingerprint(), **fields
        )
        admit = transport.ReadAdmission(
            'a' * 64,
            binding,
            pin(self.client_cert),
            pin(self.server_cert),
            transport.spki_pin(ssl.PEM_cert_to_DER_cert(self.client_cert.read_text())),
            transport.spki_pin(ssl.PEM_cert_to_DER_cert(self.server_cert.read_text())),
            int(time.time() * 1000) + 120000,
            ('example.com',) if purpose == 'dns_resolution' else (),
            network_paths=network_paths,
        )
        claim = self.root / ('claims-' + str(time.monotonic_ns()))
        claim.mkdir(mode=0o700)
        return admit, transport.ReadServer(
            admit, self.ca, self.server_cert, self.server_key, claim, (claim.stat().st_dev, claim.stat().st_ino)
        )

    def exchange(self, admit, server, call, foreign=False):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(2)
            errors = []

            def work():
                try:
                    conn, _ = listener.accept()
                    with conn:
                        server.serve(conn)
                except Exception as exc:
                    errors.append(exc)

            thread = threading.Thread(target=work)
            thread.start()
            cert, key = (self.foreign_cert, self.foreign_key) if foreign else (self.client_cert, self.client_key)
            try:
                client_admit = (
                    replace(
                        admit,
                        client_pin=pin(cert),
                        client_spki=transport.spki_pin(ssl.PEM_cert_to_DER_cert(cert.read_text())),
                    )
                    if foreign
                    else admit
                )
                client = transport.ReadClient(client_admit, self.ca, cert, key, listener.getsockname())
                return call(client)
            finally:
                thread.join(15)
                self.assertFalse(thread.is_alive())

    def test_same_key_with_distinct_leafs_refused(self):
        same_key_leaf = self.root / 'same-leaf.crt'
        csr = self.root / 'same-leaf.csr'
        ext = self.root / 'same-leaf.ext'
        ext.write_text('subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth,clientAuth\n')
        subprocess.run(
            ['openssl', 'req', '-new', '-key', str(self.client_key), '-subj', '/CN=same-leaf', '-out', str(csr)],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            [
                'openssl',
                'x509',
                '-req',
                '-in',
                str(csr),
                '-CA',
                str(self.ca),
                '-CAkey',
                str(self.root / 'ca.key'),
                '-CAcreateserial',
                '-days',
                '1',
                '-extfile',
                str(ext),
                '-out',
                str(same_key_leaf),
            ],
            check=True,
            capture_output=True,
        )
        self.assertNotEqual(pin(same_key_leaf), pin(self.client_cert))
        self.assertEqual(
            transport.spki_pin(ssl.PEM_cert_to_DER_cert(same_key_leaf.read_text())),
            transport.spki_pin(ssl.PEM_cert_to_DER_cert(self.client_cert.read_text())),
        )
        admit, _ = self.session('independent_clock_reference')
        duplicate = replace(admit, server_pin=pin(same_key_leaf), server_spki=admit.client_spki)
        with self.assertRaises(transport.ReadRefused):
            duplicate.qualify()

    def test_real_clock_and_wrong_peer(self):
        admit, server = self.session('independent_clock_reference')
        sample = self.exchange(admit, server, lambda c: c.clock())
        self.assertLess(abs(sample - int(time.time() * 1000)), 5000)
        with self.assertRaises(transport.ReadRefused):
            self.exchange(admit, server, lambda c: c.clock(), foreign=True)

    def test_wrong_scope_and_replay(self):
        admit, server = self.session('independent_clock_reference')
        request = transport.make_request(admit, None)
        self.exchange(admit, server, lambda c: c.read(request))
        with self.assertRaises(transport.ReadRefused):
            self.exchange(admit, server, lambda c: c.read(request))
        wrong = replace(admit, scope='b' * 64)
        with self.assertRaises(transport.ReadRefused):
            self.exchange(wrong, server, lambda c: c.clock())
        wrong = replace(admit, binding=replace(admit.binding, machine_fingerprint='f' * 64))
        with self.assertRaises(transport.ReadRefused):
            self.exchange(wrong, server, lambda c: c.clock())

    def test_actual_dns(self):
        admit, server = self.session('dns_resolution', resolver_fingerprint=sources.resolver_policy_fingerprint())
        result = self.exchange(admit, server, lambda c: c.dns('example.com'))
        self.assertEqual(result.binding, admit.binding)
        self.assertEqual(result.name, 'example.com')
        self.assertEqual(result.state, 'resolved')
        self.assertTrue(result.answers)

    def test_privilege_reader_requires_current_exact_admission(self):
        admit, server = self.session('privileged_identity', principal='root', uid=0)
        admitted = replace(admit, policy_reader_uid=os.getuid())
        admitted.qualify()
        with self.assertRaises(transport.ReadRefused):
            transport.ReadServer(
                admitted, self.ca, self.server_cert, self.server_key, server.directory, server.identity
            )
        with self.assertRaises(transport.ReadRefused):
            transport.ReadServer(
                replace(admitted, policy_reader_uid=os.getuid() + 1),
                self.ca,
                self.server_cert,
                self.server_key,
                server.directory,
                server.identity,
                require_current=lambda: None,
            )
        selected = transport.ReadServer(
            admitted,
            self.ca,
            self.server_cert,
            self.server_key,
            server.directory,
            server.identity,
            require_current=lambda: None,
        )
        from unittest.mock import patch

        with patch.object(
            sources,
            'observe_privilege_policy',
            return_value=sources.PrivilegeObservation(admitted.binding, 'eligible', 'e' * 64),
        ) as reader:
            self.assertEqual(self.exchange(admitted, selected, lambda c: c.privilege()).state, 'eligible')
            reader.assert_called_once_with(admitted.binding, admitted.binding.principal, admitted.binding.uid)
        wrong = replace(admitted, policy_reader_uid=None)
        # An eligible response may never be promoted by a legacy unadmitted client.
        client = object.__new__(transport.ReadClient)
        client.admission = wrong
        with patch.object(
            transport.ReadClient,
            'read',
            return_value={
                'binding': {},
                'state': 'eligible',
                'evidence_ref': 'e' * 64,
            },
        ):
            with self.assertRaises(transport.ReadRefused):
                client.privilege()
        nonprivilege, _ = self.session('independent_clock_reference')
        with self.assertRaises(transport.ReadRefused):
            replace(nonprivilege, policy_reader_uid=os.getuid()).qualify()

    def test_network_and_privilege_not_promoted(self):
        admit, server = self.session(
            'network_path_policy', network_namespace_ref=sources._network_namespace_fingerprint()
        )
        result = self.exchange(admit, server, lambda c: c.endpoint())
        self.assertNotIn('allowed', (result.ingress, result.egress))
        admit, server = self.session('privileged_identity', principal='root', uid=0)
        result = self.exchange(admit, server, lambda c: c.privilege())
        self.assertEqual(result.state, 'unknown')

    def test_exact_path_candidates_traverse_real_mtls_without_authority_promotion(self):
        from test_combined_linux_path_policy_4800 import firewall

        from scripts.devcontainer.combined_linux_path_policy import PeerPacket

        packet = PeerPacket('api', 'asset-two', 'asset-one', '10.22.33.11', '10.22.33.10', 'tcp', 6443)
        admit, server = self.session(
            'network_path_policy',
            network_paths=(packet,),
            network_namespace_ref=sources._network_namespace_fingerprint(),
        )
        raw = json.dumps({'nftables': firewall()}).encode()
        with patch.object(sources, '_command', return_value=(0, raw)):
            outcome = self.exchange(admit, server, lambda c: c.endpoint())
        self.assertEqual(outcome.ingress, 'unknown')
        self.assertEqual(outcome.path_candidates[0].packet, packet)
        self.assertEqual(outcome.path_candidates[0].candidate, 'allowed')
        self.assertIsNone(outcome.path_candidates[0].qualified)


if __name__ == '__main__':
    unittest.main()
