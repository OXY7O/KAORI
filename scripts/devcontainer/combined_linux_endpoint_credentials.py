"""Protected per-attempt native TLS ceremony, no listener or authority creation.

The installed source owner independently approves the exact public selection
and authenticated CSR. The server key stays on the source endpoint, client
key stays with protected owner, and ephemeral CA never leaves the process.
Existing deployment-owner signature is required before endpoint launch.
"""

import json
import os
import stat
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from ipaddress import IPv4Address
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from scripts.devcontainer import combined_linux_endpoint_launcher as endpoint
from scripts.devcontainer import combined_linux_native_sources as source
from scripts.devcontainer import combined_linux_read_transport as transport


def _deny():
    return ValueError('Protected endpoint TLS preparation refused; preserve attempt')


@dataclass(frozen=True, slots=True)
class EndpointCsrSelection:
    binding: source.LocalSourceBinding
    scope: str
    address: tuple
    expires_ms: int
    dns_names: tuple
    policy_reader_uid: int | None
    network_paths: tuple
    config_dir: str
    claims_dir: str


@dataclass(frozen=True, slots=True, repr=False)
class EndpointCsrOffer:
    selection: EndpointCsrSelection
    config_identity: tuple
    claims_identity: tuple
    csr_pem: bytes


@dataclass(frozen=True, slots=True, repr=False)
class OwnerTlsMaterial:
    admission: transport.ReadAdmission
    ca_pin: str
    ca_cert: bytes
    server_cert: bytes


def _name(value):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, value)])


def _der(key):
    return key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _pin(cert):
    return sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def _spki(cert):
    return sha256(_der(cert.public_key())).hexdigest()


def _selection(se):
    if type(se) is not EndpointCsrSelection:
        raise _deny()
    endpoint._address(se.address)
    admission = transport.ReadAdmission(
        se.scope,
        se.binding,
        'a' * 64,
        'b' * 64,
        'c' * 64,
        'd' * 64,
        se.expires_ms,
        se.dns_names,
        se.policy_reader_uid,
        se.network_paths,
    )
    admission.qualify()
    config, claims = Path(se.config_dir), Path(se.claims_dir)
    if (
        not config.is_absolute()
        or not claims.is_absolute()
        or str(config) != se.config_dir
        or str(claims) != se.claims_dir
        or '..' in config.parts
        or '..' in claims.parts
        or config == claims
        or config in claims.parents
        or claims in config.parents
    ):
        raise _deny()
    return config, claims


def selection_fingerprint(se):
    _selection(se)
    return sha256(
        transport._canonical(
            dict(
                schema='kaori.native-endpoint-csr-selection.v1',
                selection=asdict(se),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def _protected(config):
    identity = endpoint._identity(config)
    info = config.lstat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise _deny()
    return identity


def _create(directory, name, raw, identity):
    if _protected(directory) != identity:
        raise _deny()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != identity or info.st_uid != os.geteuid():
            raise _deny()
        child = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        with os.fdopen(child, 'wb') as out:
            out.write(raw)
            out.flush()
            os.fchmod(out.fileno(), 0o600)
            os.fsync(out.fileno())
        os.fsync(fd)
    finally:
        os.close(fd)
    if _protected(directory) != identity:
        raise _deny()


def _private(key):
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def _pem(value):
    return value.public_bytes(serialization.Encoding.PEM)


def prepare_endpoint_csr(selection, *, read_current, read_approval):
    """Create one locally held server identity under the exact selected attempt."""
    try:
        config, claims = _selection(selection)
        ref = selection_fingerprint(selection)
        cid, kid = _protected(config), transport._directory_identity(claims)

        def current():
            if (
                read_current() != selection
                or read_approval() != ref
                or selection_fingerprint(selection) != ref
                or _protected(config) != cid
                or transport._directory_identity(claims) != kid
            ):
                raise _deny()
            source.qualify_local_binding(selection.binding, selection.binding.purpose)
            if selection_fingerprint(selection) != ref:
                raise _deny()

        current()
        if list(config.iterdir()) or list(claims.iterdir()):
            raise _deny()  # never replace an incomplete or previously selected key
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(_name('kaori-native-source'))
            .add_extension(
                x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(selection.address[0]))]), critical=False
            )
            .sign(key, hashes.SHA256())
        )
        current()
        _create(config, 'server.key', _private(key), cid)
        current()
        _create(config, 'server.csr', _pem(csr), cid)
        current()
        return EndpointCsrOffer(selection, cid, kid, _pem(csr))
    except Exception:
        raise _deny() from None


def _csr(offer):
    if type(offer) is not EndpointCsrOffer:
        raise _deny()
    se = offer.selection
    _selection(se)
    for identity in (offer.config_identity, offer.claims_identity):
        if type(identity) is not tuple or len(identity) != 2 or any(type(x) is not int or x < 0 for x in identity):
            raise _deny()
    if type(offer.csr_pem) is not bytes or not 0 < len(offer.csr_pem) <= 4096:
        raise _deny()
    csr = x509.load_pem_x509_csr(offer.csr_pem)
    public = csr.public_key()
    if (
        not csr.is_signature_valid
        or not isinstance(public, ec.EllipticCurvePublicKey)
        or public.curve.name != 'secp256r1'
        or csr.subject != _name('kaori-native-source')
        or len(csr.extensions) != 1
        or csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        != x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(se.address[0]))])
    ):
        raise _deny()
    return csr


def offer_fingerprint(offer):
    _csr(offer)
    return sha256(
        transport._canonical(
            dict(
                schema='kaori.native-endpoint-csr-offer.v1',
                selection=asdict(offer.selection),
                config_identity=offer.config_identity,
                claims_identity=offer.claims_identity,
                csr_sha256=sha256(offer.csr_pem).hexdigest(),
                execution_authorized=False,
                mutation_authorized=False,
            )
        )
    ).hexdigest()


def prepare_owner_tls_material(offer, client_directory, *, read_current, read_approval):
    """Owner signs only the approved CSR and keeps one separately generated client leaf."""
    try:
        csr = _csr(offer)
        se = offer.selection
        ref = offer_fingerprint(offer)
        identity = _protected(client_directory)

        def current():
            if (
                read_current() != offer
                or read_approval() != ref
                or offer_fingerprint(offer) != ref
                or _protected(client_directory) != identity
            ):
                raise _deny()
            _selection(se)

        current()
        if list(client_directory.iterdir()):
            raise _deny()
        ca_key = ec.generate_private_key(ec.SECP256R1())
        client_key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.fromtimestamp(transport._now() / 1000, UTC)
        expiry = datetime.fromtimestamp(se.expires_ms / 1000, UTC)

        def build(subject, key):
            return (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(_name('kaori-attempt-ca'))
                .public_key(key)
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(seconds=5))
                .not_valid_after(expiry)
            )

        ca = (
            build(_name('kaori-attempt-ca'), ca_key.public_key())
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .sign(ca_key, hashes.SHA256())
        )

        def leaf(subject, public, usage, server=False):
            cert = build(subject, public).add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            cert = cert.add_extension(x509.ExtendedKeyUsage([usage]), critical=True)
            if server:
                cert = cert.add_extension(
                    x509.SubjectAlternativeName([x509.IPAddress(IPv4Address(se.address[0]))]), critical=False
                )
            return cert.sign(ca_key, hashes.SHA256())

        server = leaf(csr.subject, csr.public_key(), ExtendedKeyUsageOID.SERVER_AUTH, True)
        client = leaf(_name('kaori-attempt-reader'), client_key.public_key(), ExtendedKeyUsageOID.CLIENT_AUTH)
        admission = transport.ReadAdmission(
            se.scope,
            se.binding,
            _pin(client),
            _pin(server),
            _spki(client),
            _spki(server),
            se.expires_ms,
            se.dns_names,
            se.policy_reader_uid,
            se.network_paths,
        )
        admission.qualify()
        for name, raw in (('client.key', _private(client_key)), ('client.crt', _pem(client)), ('ca.crt', _pem(ca))):
            current()
            _create(client_directory, name, raw, identity)
        current()
        return OwnerTlsMaterial(admission, _pin(ca), _pem(ca), _pem(server))
    except Exception:
        raise _deny() from None


def finalize_endpoint_tls(
    offer, server_cert, ca_cert, wire, *, owner_pin, expected_digest, read_current, read_approval
):
    """Verify signed exact deployment and write only public certificate/owner records."""
    try:
        csr = _csr(offer)
        se = offer.selection
        config, claims = _selection(se)

        def current():
            if (
                read_current() != se
                or read_approval() != expected_digest
                or _protected(config) != offer.config_identity
                or transport._directory_identity(claims) != offer.claims_identity
                or sha256(wire).hexdigest() != expected_digest
            ):
                raise _deny()
            source.qualify_local_binding(se.binding, se.binding.purpose)
            _selection(se)

        current()
        if set(p.name for p in config.iterdir()) != {'server.key', 'server.csr'} or list(claims.iterdir()):
            raise _deny()
        if endpoint._public(config / 'server.csr') != offer.csr_pem:
            raise _deny()
        endpoint._file(config / 'server.key', private=True)
        key = serialization.load_pem_private_key((config / 'server.key').read_bytes(), None)
        actual = x509.load_pem_x509_certificate(server_cert)
        ca = x509.load_pem_x509_certificate(ca_cert)
        if _der(key.public_key()) != _der(csr.public_key()) or _der(actual.public_key()) != _der(csr.public_key()):
            raise _deny()
        ca.public_key().verify(
            actual.signature, actual.tbs_certificate_bytes, ec.ECDSA(actual.signature_hash_algorithm)
        )
        if (
            actual.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            != csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        ):
            raise _deny()
        envelope = json.loads(wire)
        payload = envelope['payload']
        if (
            type(owner_pin) is not bytes
            or len(owner_pin) != 32
            or set(envelope) != {'payload', 'signature'}
            or transport._canonical(envelope) != wire
        ):
            raise _deny()
        Ed25519PublicKey.from_public_bytes(owner_pin).verify(
            bytes.fromhex(envelope['signature']), transport._canonical(payload)
        )
        admission = endpoint._admission(payload['admission'])
        expected = endpoint.deployment_payload(
            admission,
            se.address,
            _pin(ca),
            config,
            claims,
            read_count=payload['read_count'],
            installation_fingerprint=payload['installation_fingerprint'],
            provider_source_fingerprint=payload['provider_source_fingerprint'],
            transport_manifest_fingerprint=payload['transport_manifest_fingerprint'],
        )
        if (
            (
                admission.scope,
                admission.binding,
                admission.expires_ms,
                admission.dns_names,
                admission.policy_reader_uid,
                admission.network_paths,
            )
            != (se.scope, se.binding, se.expires_ms, se.dns_names, se.policy_reader_uid, se.network_paths)
            or admission.server_pin != _pin(actual)
            or admission.server_spki != _spki(actual)
            or transport._canonical(expected) != transport._canonical(payload)
        ):
            raise _deny()
        for name, raw in (('server.crt', server_cert), ('ca.crt', ca_cert), ('deployment.json', wire)):
            current()
            _create(config, name, raw, offer.config_identity)
        result = endpoint.SelectedEndpoint(config, claims, owner_pin.hex(), expected_digest)
        current()
        return result
    except Exception:
        raise _deny() from None


def owner_deployment_statement(
    offer, material, *, installation_fingerprint, provider_source_fingerprint, manifest_fingerprint
):
    """Exact public remote directory identity from independently read CSR offer."""
    csr = _csr(offer)
    se = offer.selection
    if type(material) is not OwnerTlsMaterial or not all(
        transport._hex(v)
        for v in (installation_fingerprint, provider_source_fingerprint, manifest_fingerprint, material.ca_pin)
    ):
        raise _deny()
    a = material.admission
    a.qualify()
    cert = x509.load_pem_x509_certificate(material.server_cert)
    ca = x509.load_pem_x509_certificate(material.ca_cert)
    if (
        (a.scope, a.binding, a.expires_ms, a.dns_names, a.policy_reader_uid, a.network_paths)
        != (se.scope, se.binding, se.expires_ms, se.dns_names, se.policy_reader_uid, se.network_paths)
        or a.server_pin != _pin(cert)
        or a.server_spki != _spki(cert)
        or material.ca_pin != _pin(ca)
        or _der(cert.public_key()) != _der(csr.public_key())
    ):
        raise _deny()
    ca.public_key().verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm))
    count = {
        'dns_resolution': len(a.dns_names),
        'network_path_policy': 2,
        'privileged_identity': 1,
        'independent_clock_reference': 6,
    }[a.binding.purpose]
    return transport._canonical(
        dict(
            schema=endpoint.SCHEMA,
            installation_fingerprint=installation_fingerprint,
            provider_source_fingerprint=provider_source_fingerprint,
            transport_manifest_fingerprint=manifest_fingerprint,
            admission=asdict(a),
            address=list(se.address),
            ca_sha256=material.ca_pin,
            config_dir=se.config_dir,
            config_identity=list(offer.config_identity),
            claims_dir=se.claims_dir,
            claims_identity=list(offer.claims_identity),
            read_count=count,
            execution_authorized=False,
            mutation_authorized=False,
        )
    )


def sign_owner_endpoint_deployment(
    offer,
    material,
    *,
    installation_fingerprint,
    provider_source_fingerprint,
    manifest_fingerprint,
    owner_pin,
    read_current,
    read_approval,
    sign,
):
    """Use the protected existing deployment owner only for this exact attempt."""
    try:
        args = dict(
            installation_fingerprint=installation_fingerprint,
            provider_source_fingerprint=provider_source_fingerprint,
            manifest_fingerprint=manifest_fingerprint,
        )
        statement = owner_deployment_statement(offer, material, **args)
        approval = sha256(statement).hexdigest()

        def current():
            if (
                read_current() != (offer, material)
                or read_approval() != approval
                or owner_deployment_statement(offer, material, **args) != statement
            ):
                raise _deny()

        if type(owner_pin) is not bytes or len(owner_pin) != 32:
            raise _deny()
        current()
        signature = sign(statement)
        Ed25519PublicKey.from_public_bytes(owner_pin).verify(signature, statement)
        current()
        return transport._canonical(dict(payload=json.loads(statement), signature=signature.hex()))
    except Exception:
        raise _deny() from None
