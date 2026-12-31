"""Disposable process-level selected native endpoint tests."""

import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from hashlib import sha256
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from test_combined_linux_read_transport_4800 import cert, pin

from scripts.devcontainer import combined_linux_endpoint_launcher as launcher
from scripts.devcontainer import combined_linux_native_sources as source
from scripts.devcontainer import combined_linux_read_transport as transport


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.config = root / 'config'
        self.claims = root / 'claims'
        self.config.mkdir(mode=0o700)
        self.claims.mkdir(mode=0o700)
        self.ca, _ = cert(root, 'ca', True)
        self.server_cert, self.server_key = cert(root, 'server')
        self.client_cert, self.client_key = cert(root, 'client')
        for a, b in ((self.ca, 'ca.crt'), (self.server_cert, 'server.crt'), (self.server_key, 'server.key')):
            p = self.config / b
            p.write_bytes(a.read_bytes())
            p.chmod(0o600)
        self.owner = Ed25519PrivateKey.generate()
        self.owner_pin = self.owner.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    def prepare(self, purpose, *, policy_reader_uid=None, **fields):
        binding = source.LocalSourceBinding(
            purpose, 'asset-one', source._machine_fingerprint(), source._implementation_fingerprint(), **fields
        )
        admit = transport.ReadAdmission(
            'a' * 64,
            binding,
            pin(self.client_cert),
            pin(self.server_cert),
            transport.spki_pin(ssl.PEM_cert_to_DER_cert(self.client_cert.read_text())),
            transport.spki_pin(ssl.PEM_cert_to_DER_cert(self.server_cert.read_text())),
            int(time.time() * 1000) + 60000,
            ('example.com',) if purpose == 'dns_resolution' else (),
            policy_reader_uid=policy_reader_uid,
        )
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            endpoint = s.getsockname()
        payload = launcher.deployment_payload(
            admit,
            endpoint,
            pin(self.ca),
            self.config,
            self.claims,
            read_count=1,
            installation_fingerprint='b' * 64,
            provider_source_fingerprint='c' * 64,
            transport_manifest_fingerprint='d' * 64,
        )
        wire = transport._canonical(
            {'payload': payload, 'signature': self.owner.sign(transport._canonical(payload)).hex()}
        )
        manifest = self.config / 'deployment.json'
        manifest.write_bytes(wire)
        manifest.chmod(0o600)
        return admit, endpoint, sha256(wire).hexdigest()

    def launch(self, digest):
        args = [
            sys.executable,
            '-m',
            'scripts.devcontainer.combined_linux_endpoint_launcher',
            '--config-dir',
            str(self.config),
            '--claims-dir',
            str(self.claims),
            '--owner-pin',
            self.owner_pin,
            '--deployment-sha256',
            digest,
        ]
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def cleanup():
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()

        self.addCleanup(cleanup)
        return proc

    def test_actual_endpoint_clock(self):
        admit, address, digest = self.prepare('independent_clock_reference')
        proc = self.launch(digest)
        self.assertEqual(proc.stdout.readline().strip(), 'NATIVE_READ_ENDPOINT=READY')
        client = transport.ReadClient(admit, self.ca, self.client_cert, self.client_key, address)
        self.assertLess(abs(client.clock() - int(time.time() * 1000)), 5000)
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertEqual(proc.stdout.readline().strip(), 'NATIVE_READ_ENDPOINT=COMPLETE; reads=1; authority=none')
        self.assertEqual(len(list(self.claims.glob('*.claim'))), 1)
        self.assertEqual(len(list(self.claims.glob('*.launch'))), 1)
        replay = self.launch(digest)
        self.assertNotEqual(replay.wait(timeout=10), 0)
        self.assertNotIn('READY', replay.stdout.read())

    def test_actual_endpoint_dns(self):
        admit, address, digest = self.prepare(
            'dns_resolution', resolver_fingerprint=source.resolver_policy_fingerprint()
        )
        proc = self.launch(digest)
        self.assertEqual(proc.stdout.readline().strip(), 'NATIVE_READ_ENDPOINT=READY')
        client = transport.ReadClient(admit, self.ca, self.client_cert, self.client_key, address)
        self.assertEqual(client.dns('example.com').state, 'resolved')
        self.assertEqual(proc.wait(timeout=10), 0)

    def test_actual_endpoint_no_privileged_policy_authority(self):
        admit, address, digest = self.prepare('privileged_identity', principal='root', uid=0)
        proc = self.launch(digest)
        self.assertEqual(proc.stdout.readline().strip(), 'NATIVE_READ_ENDPOINT=READY')
        client = transport.ReadClient(admit, self.ca, self.client_cert, self.client_key, address)
        self.assertEqual(client.privilege().state, 'unknown')
        self.assertEqual(proc.wait(timeout=10), 0)

    def test_actual_endpoint_no_external_network_authority(self):
        admit, address, digest = self.prepare(
            'network_path_policy', network_namespace_ref=source._network_namespace_fingerprint()
        )
        proc = self.launch(digest)
        self.assertEqual(proc.stdout.readline().strip(), 'NATIVE_READ_ENDPOINT=READY')
        client = transport.ReadClient(admit, self.ca, self.client_cert, self.client_key, address)
        result = client.endpoint()
        self.assertNotIn('allowed', (result.ingress, result.egress))
        self.assertEqual(proc.wait(timeout=10), 0)

    def test_exact_owner_deployment_refuses_tamper(self):
        _, _, digest = self.prepare('independent_clock_reference')
        manifest = self.config / 'deployment.json'
        manifest.write_bytes(manifest.read_bytes() + b' ')
        proc = self.launch(digest)
        self.assertNotEqual(proc.wait(timeout=10), 0)
        self.assertNotIn('READY', proc.stdout.read())
        self.assertEqual(len(list(self.claims.glob('*.claim'))), 0)

    def test_claim_identity_replacement_refuses(self):
        _, _, digest = self.prepare('independent_clock_reference')
        self.claims.rename(self.claims.with_name('former'))
        self.claims.mkdir(mode=0o700)
        proc = self.launch(digest)
        self.assertNotEqual(proc.wait(timeout=10), 0)
        self.assertNotIn('READY', proc.stdout.read())


if __name__ == '__main__':
    unittest.main()
