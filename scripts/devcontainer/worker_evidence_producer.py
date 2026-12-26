"""Live protected observer and independent public registry producer.

Qualification proofs are deliberately outside the canonical request/ack
selector domain. No receipt, custody sign, runtime admission or host access.
The isolated producer obtains actual evidence itself; it never accepts a
caller-supplied evidence digest as a signing request.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.devcontainer import worker_authority_observation as obs
from scripts.devcontainer.worker_attachment_install import _read_public
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    authenticated_evidence_ports,
    authority_policy,
    observer_content_ref,
    registry_content_ref,
    role_statement,
)
from scripts.devcontainer.worker_ledger_transport import _context, _role_key

_MAX = 2 * 1024 * 1024
_MAX_PUBLIC_BUNDLE = 16 * 1024 * 1024
_HEX = re.compile(r'[a-f0-9]{64}')
_TOOLS = Path('/run/kaori/evidence-tools')
_ROOT = Path('/workspace/kaori')
_PACKAGE = 'oxy7o/kaori-automation-worker'
capture_observer = obs.capture_observer
replay_observer = obs.replay_observer


def _deny() -> ValueError:
    return ValueError('Independent producer qualification refused.')


def _selector(p: PrincipalAppointment) -> dict[str, object]:
    return {
        'schema': 'kaori.automation.deployment_producer_qualification.v1',
        'project': p.project,
        'connection_id': p.connection_id,
        'qualification_only': True,
    }


def _utc(t: object) -> bool:
    return type(t) is datetime and t.utcoffset() == timedelta(0)


def prove_qualification(
    p: PrincipalAppointment, key: Ed25519PrivateKey, *, role: str, value: object, nonce: str, now: datetime
) -> RoleProof:
    if not isinstance(key, Ed25519PrivateKey) or not _utc(now) or _HEX.fullmatch(nonce) is None:
        raise _deny()
    if role == 'observer' and type(value) is obs.ObservedDeploymentWorker:
        if (
            key.public_key().public_bytes_raw() != p.observer_key
            or value.project != p.project
            or not _utc(value.observed_at)
            or not value.observed_at <= now < value.observed_at + timedelta(seconds=30)
        ):
            raise _deny()
        ref = observer_content_ref(_selector(p), value)
        statement = role_statement(
            p,
            role='observer',
            operation='observe-worker',
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=now + timedelta(seconds=60),
        )
    elif role == 'provenance' and type(value) is obs.VerifiedRegistryWorker:
        if (
            key.public_key().public_bytes_raw() != p.provenance_key
            or not _utc(value.verified_at)
            or not _utc(value.expires_at)
            or not value.verified_at <= now < value.expires_at
            or not timedelta(0) < value.expires_at - value.verified_at <= timedelta(minutes=15)
        ):
            raise _deny()
        ref = registry_content_ref(value)
        statement = role_statement(
            p,
            role='provenance',
            operation='verify-registry',
            content_ref=ref,
            nonce=nonce,
            issued_at=now,
            expires_at=now + timedelta(seconds=60),
        )
    else:
        raise _deny()
    return RoleProof(statement, key.sign(statement), nonce)


def _json(value) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=True,
        allow_nan=False,
        default=lambda t: t.isoformat() if _utc(t) else (_ for _ in ()).throw(TypeError()),
    ).encode('ascii')


def encode_result(proof: RoleProof, value: obs.ObservedDeploymentWorker | obs.VerifiedRegistryWorker) -> bytes:
    return _json(
        {
            'schema': 'kaori.automation.producer_qualification_result.v1',
            'proof': {'statement': proof.statement.hex(), 'signature': proof.signature.hex(), 'nonce': proof.nonce},
            'value': asdict(value),
        }
    )


def _decode(raw: bytes, role: str):
    if type(raw) is not bytes or not 0 < len(raw) <= _MAX:
        raise _deny()
    obj = json.loads(raw)
    proof = obj['proof']
    v = obj['value'].copy()
    if v.pop('delivery_authorized', None) is not False or v.pop('execution_authorized', None) is not False:
        raise _deny()
    v['release'] = obs.WorkerRelease(**v['release'])
    if role == 'observer':
        v['observed_at'] = datetime.fromisoformat(v['observed_at'])
        value = obs.ObservedDeploymentWorker(**v)
    else:
        v['verified_at'] = datetime.fromisoformat(v['verified_at'])
        v['expires_at'] = datetime.fromisoformat(v['expires_at'])
        value = obs.VerifiedRegistryWorker(**v)
    rp = RoleProof(bytes.fromhex(proof['statement']), bytes.fromhex(proof['signature']), proof['nonce'])
    if encode_result(rp, value) != raw:
        raise _deny()
    return rp, value


def verify_qualification(
    p: PrincipalAppointment,
    observer: bytes,
    registry: bytes,
    *,
    observer_nonce: str,
    registry_nonce: str,
    now: datetime,
) -> bool:
    try:
        op, o = _decode(observer, 'observer')
        rp, r = _decode(registry, 'provenance')
        if (
            type(o) is not obs.ObservedDeploymentWorker
            or type(r) is not obs.VerifiedRegistryWorker
            or o.release != r.release
            or o.project != p.project
        ):
            return False
        if not o.observed_at <= now < o.observed_at + timedelta(seconds=60) or not r.verified_at <= now < r.expires_at:
            return False
        callbacks = authenticated_evidence_ports(
            p,
            observer_proof=op,
            observer_nonce=observer_nonce,
            registry_proofs=(rp,),
            registry_nonces=(registry_nonce,),
            clock=lambda: now,
        )
        policy = authority_policy(p)
        return callbacks.observer(policy, _selector(p), o) and callbacks.provenance(policy, r)
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        return False


class _PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != 'https':
            raise _deny()
        result = super().redirect_request(req, fp, code, msg, headers, newurl)
        if result is not None and urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            result.remove_header('Authorization')
        return result


def _public_material(release: obs.WorkerRelease) -> tuple[bytes, bytes]:
    opener = urllib.request.build_opener(_PublicRedirect())
    token_url = 'https://ghcr.io/token?' + urllib.parse.urlencode(
        {'service': 'ghcr.io', 'scope': 'repository:' + _PACKAGE + ':pull'}
    )
    with opener.open(token_url, timeout=30) as response:
        token = json.loads(response.read(16385))['token']
    if type(token) is not str or not 0 < len(token) < 16384:
        raise _deny()

    def get(path: str, accept: str | None = None) -> bytes:
        headers = {'Authorization': 'Bearer ' + token}
        if accept:
            headers['Accept'] = accept
        request = urllib.request.Request('https://ghcr.io/v2/' + _PACKAGE + '/' + path, headers=headers)
        with opener.open(request, timeout=40) as response:
            raw = response.read(_MAX + 1)
        if not 0 < len(raw) <= _MAX:
            raise _deny()
        return raw

    raw = get(
        'manifests/' + release.manifest_digest,
        'application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json',
    )
    if 'sha256:' + hashlib.sha256(raw).hexdigest() != release.manifest_digest:
        raise _deny()
    config = get('blobs/' + release.config_digest)
    if 'sha256:' + hashlib.sha256(config).hexdigest() != release.config_digest:
        raise _deny()
    return raw, config


def _public_verification(release: obs.WorkerRelease, bundles: dict) -> obs.VerifiedRegistryWorker | None:
    """Reverify untrusted public bundles, manifest/config and signature in this role."""
    if type(bundles) is not dict or set(bundles) != {obs._PROVENANCE, obs._SPXD}:
        raise _deny()
    from scripts.devcontainer.worker_public_evidence_host import _COSIGN_HASH, _GH_HASH

    if (
        not os.statvfs(_TOOLS).f_flag & os.ST_RDONLY
        or hashlib.sha256((_TOOLS / 'gh').read_bytes()).hexdigest() != _GH_HASH
        or hashlib.sha256((_TOOLS / 'cosign').read_bytes()).hexdigest() != _COSIGN_HASH
    ):
        raise _deny()
    raw, config = _public_material(release)
    with tempfile.TemporaryDirectory(prefix='public-evidence-', dir='/tmp') as d:
        folder = Path(d)
        manifest = folder / 'manifest.bin'
        manifest.write_bytes(raw)
        paths = {}
        for index, predicate in enumerate((obs._PROVENANCE, obs._SPXD)):
            file = folder / f'bundle-{index}.json'
            data = _json(bundles[predicate])
            if len(data) > _MAX_PUBLIC_BUNDLE:
                raise _deny()
            file.write_bytes(data)
            paths[predicate] = file
        env = {
            'HOME': d,
            'GH_CONFIG_DIR': d,
            'DOCKER_CONFIG': d,
            'GH_PROMPT_DISABLED': '1',
            'GH_NO_UPDATE_NOTIFIER': '1',
            'PATH': str(_TOOLS) + ':/usr/bin:/bin',
            'SSL_CERT_FILE': '/etc/ssl/certs/ca-certificates.crt',
        }

        def run(args: list[str], timeout: int) -> bytes:
            result = subprocess.run(args, env=env, capture_output=True, timeout=timeout, check=False)
            if result.returncode or not 0 < len(result.stdout) <= obs._MAX_OUTPUT:
                raise _deny()
            return result.stdout

        trusted = folder / 'trusted.jsonl'
        trusted.write_bytes(run([str(_TOOLS / 'gh'), 'attestation', 'trusted-root'], 75))

        def execute(args: list[str], *, timeout: int) -> bytes:
            if args == ['docker', 'buildx', 'imagetools', 'inspect', '--raw', release.reference]:
                return raw
            if args == ['docker', 'buildx', 'imagetools', 'inspect', '--format', '{{json .Image}}', release.reference]:
                return config
            if args[:2] == ['docker', 'run'] and obs._COSIGN in args:
                i = args.index(obs._COSIGN)
                return run([str(_TOOLS / 'cosign'), *args[i + 1 :]], timeout)
            for predicate in (obs._PROVENANCE, obs._SPXD):
                if args == obs._attestation_command(release, predicate):
                    tail = [x for x in args[4:] if x != '--bundle-from-oci']
                    return run(
                        [
                            str(_TOOLS / 'gh'),
                            'attestation',
                            'verify',
                            str(manifest),
                            '--bundle',
                            str(paths[predicate]),
                            '--custom-trusted-root',
                            str(trusted),
                            *tail,
                        ],
                        timeout,
                    )
            raise _deny()

        return obs._verify_registry_worker(release, execute=execute, clock=lambda: datetime.now(UTC))


def main() -> None:
    if len(sys.argv) != 5 or os.geteuid() != 1000:
        raise _deny()
    role, project, connection, nonce = sys.argv[1:]
    if re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None:
        raise _deny()
    i = json.loads(_read_public('intake.json'))
    p, _ = _context(project, i['cluster'], i['source'], i['image'], int(connection))
    release = obs.read_worker_release(_ROOT)
    if role == 'observer':
        data = sys.stdin.buffer.read(2 * _MAX + 1)
        if not 0 < len(data) <= 2 * _MAX:
            raise _deny()
        value = obs.replay_observer(project, release, json.loads(data), now=datetime.now(UTC))
        if value is None:
            raise _deny()
        proof = prove_qualification(p, _role_key(), role=role, value=value, nonce=nonce, now=datetime.now(UTC))
        sys.stdout.buffer.write(encode_result(proof, value))
    elif role == 'provenance':
        data = sys.stdin.buffer.read(2 * _MAX_PUBLIC_BUNDLE + 4097)
        if not 0 < len(data) <= 2 * _MAX_PUBLIC_BUNDLE + 4096:
            raise _deny()
        value = _public_verification(release, json.loads(data))
        if value is None:
            raise _deny()
        proof = prove_qualification(p, _role_key(), role=role, value=value, nonce=nonce, now=datetime.now(UTC))
        sys.stdout.buffer.write(encode_result(proof, value))
    elif role == 'verify':
        data = json.loads(sys.stdin.buffer.read(4 * _MAX + 1))
        if not verify_qualification(
            p,
            bytes.fromhex(data['observer']),
            bytes.fromhex(data['provenance']),
            observer_nonce=nonce,
            registry_nonce=data['registry_nonce'],
            now=datetime.now(UTC),
        ):
            raise _deny()
        print('INDEPENDENT_PRODUCER_QUALIFICATION=PASS; no runtime or execution authority')
    else:
        raise _deny()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Independent producer qualification refused; preserve target.') from None
