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
import secrets
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.bootstrap.worker_authority_ledger_operator import decode_bound_ledger
from app.infrastructure_automation.remote_preflight_source import RemoteSourceReview, review_remote_source_candidate
from app.infrastructure_automation.remote_runtime_measurement import _selector as measurement_selector
from app.infrastructure_automation.remote_runtime_measurement import _time
from app.infrastructure_automation.remote_runtime_preparation import RemoteRuntimeLedger
from scripts.devcontainer import worker_authority_observation as obs
from scripts.devcontainer.worker_attachment_install import _read_public
from scripts.devcontainer.worker_authority_controller import (
    DeploymentReview,
    _prepare_measurement,
    _Prepared,
    _qualify,
    _Snapshot,
    bind_verified_ee_measurement,
)
from scripts.devcontainer.worker_authority_inputs import WorkerArtifact, WorkerReviewInputs
from scripts.devcontainer.worker_authority_principals import (
    PrincipalAppointment,
    RoleProof,
    authenticated_evidence_ports,
    authority_policy,
    observer_content_ref,
    registry_content_ref,
    role_statement,
    verify_role_proof,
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


def _current_selector(
    p: PrincipalAppointment,
    ledger: RemoteRuntimeLedger,
    value: obs.ObservedWorkerAndEE,
    now: datetime,
    *,
    max_age: int = 30,
) -> dict[str, object]:
    if (
        type(value) is not obs.ObservedWorkerAndEE
        or type(ledger) is not RemoteRuntimeLedger
        or ledger.intent.connection_id != p.connection_id
        or value.worker.project != p.project
        or value.ee_release.manifest_digest != ledger.intent.ee_digest
        or value.request_fingerprint != ledger.request['request_fingerprint']
        or value.acknowledgement_fingerprint != ledger.acknowledgement['acknowledgement_fingerprint']
        or value.measured_at != value.worker.observed_at
        or not value.measured_at <= now < min(value.measured_at + timedelta(seconds=max_age), ledger.expires_at)
    ):
        raise _deny()
    ack = ledger.acknowledgement
    acknowledged = _time(ack['acknowledged_at'])
    if acknowledged is None or not acknowledged <= value.measured_at:
        raise _deny()
    selector = measurement_selector(
        ledger.request,
        ack,
        connection_id=p.connection_id,
        maker_id=ledger.intent.actor_id,
        checker_id=ack['acknowledged_by'],
        worker_identity=value.worker.worker_identity,
        runtime_identity=value.worker.runtime_id,
        request_fingerprint=value.request_fingerprint,
    )
    if selector is None:
        raise _deny()
    return selector


def prove_current_measurement(
    p: PrincipalAppointment,
    key: Ed25519PrivateKey,
    *,
    ledger: RemoteRuntimeLedger,
    value: obs.ObservedWorkerAndEE,
    nonce: str,
    now: datetime,
) -> RoleProof:
    """Authenticate a current paired observation, not a generic caller digest."""
    if key.public_key().public_bytes_raw() != p.observer_key or not _utc(now) or _HEX.fullmatch(nonce) is None:
        raise _deny()
    selector = _current_selector(p, ledger, value, now)
    statement = role_statement(
        p,
        role='observer',
        operation='observe-worker-ee',
        content_ref=observer_content_ref(selector, value),
        nonce=nonce,
        issued_at=now,
        expires_at=now + timedelta(seconds=60),
    )
    return RoleProof(statement, key.sign(statement), nonce)


def qualify_current_measurement(
    p: PrincipalAppointment,
    *,
    wire: bytes,
    ledger_nonce: str,
    source: RemoteSourceReview,
    pair: obs.ObservedWorkerAndEE,
    worker: obs.VerifiedRegistryWorker,
    ee: obs.VerifiedRegistryWorker,
    observer_proof: RoleProof,
    observer_nonce: str,
    worker_proof: RoleProof,
    worker_nonce: str,
    ee_proof: RoleProof,
    ee_nonce: str,
    now: datetime,
    issued: datetime | None = None,
) -> _Prepared | None:
    """Connect independently authenticated producers to the existing controller.

    Only a transient unsigned candidate is returned. No native custody, delivery,
    runtime admission, or host operation occurs in this input-only path.
    """
    try:
        ledger = decode_bound_ledger(wire, appointment=p, nonce=ledger_nonce, now=now)
        if ledger is None or len({ledger_nonce, observer_nonce, worker_nonce, ee_nonce}) != 4:
            return None
        _current_selector(p, ledger, pair, now, max_age=60)
        issued = now if issued is None else issued
        if not pair.measured_at <= issued <= now:
            return None
        policy = authority_policy(p)
        ports = authenticated_evidence_ports(
            p,
            observer_proof=observer_proof,
            observer_nonce=observer_nonce,
            registry_proofs=(worker_proof, ee_proof),
            registry_nonces=(worker_nonce, ee_nonce),
            clock=lambda: now,
        )
        reviewed = _time(ledger.acknowledgement['acknowledged_at'])
        if reviewed is None:
            return None
        observed = pair.worker
        artifact = WorkerArtifact(
            observed.release.platform, None, observed.release.manifest_digest, observed.release.config_digest
        )
        current = WorkerReviewInputs(
            source,
            ledger.intent,
            observed.worker_identity,
            observed.runtime_id,
            observed.runtime_revision,
            artifact,
            policy.reviewer_id,
            policy.observer_id,
            policy.provenance_verifier_id,
            reviewed,
        )
        # Stable for the same canonical ledger, independent of read challenge.
        ledger_statement = json.loads(wire)
        ledger_statement.pop('nonce')
        deployment = DeploymentReview(
            current, observed.volume, observed.consumers, hashlib.sha256(_json(ledger_statement)).hexdigest()
        )

        def auth_observer(current_policy, selector, paired):
            return ports.observer(current_policy, selector, paired)

        bound = bind_verified_ee_measurement(
            policy,
            deployment,
            pair,
            worker,
            ee,
            ledger=ledger,
            authenticate_observer=auth_observer,
            authenticate_provenance=ports.provenance,
            now=now,
        )
        if bound is None:
            return None
        observation, provenance, measurement = bound
        snapshot = _Snapshot(deployment, (observation,), (provenance,), measurement)
        comparison = _qualify(policy, snapshot, purpose='measurement', now=now)
        if comparison is None:
            return None
        prepared = _prepare_measurement(policy, snapshot, comparison, issued=issued, now=now)
        if prepared is None:
            return None
        # Authenticated role proofs are independently bounded to 60 seconds.
        # A signed candidate may not promise a later deadline than any proof
        # the guarded writer must still verify at each currentness challenge.
        deadline = prepared.deadline
        for proof in (worker_proof, ee_proof, observer_proof):
            expiry = _time(json.loads(proof.statement)['expires_at'])
            if expiry is None or not now < expiry:
                return None
            deadline = min(deadline, expiry)
        if not now < deadline:
            return None
        return _Prepared(prepared.name, {**prepared.payload, 'expires_at': deadline.isoformat()}, deadline)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def _json(value) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(',', ':'),
        ensure_ascii=True,
        allow_nan=False,
        default=lambda t: t.isoformat() if _utc(t) else (_ for _ in ()).throw(TypeError()),
    ).encode('ascii')


def encode_result(
    proof: RoleProof, value: obs.ObservedDeploymentWorker | obs.VerifiedRegistryWorker | obs.ObservedWorkerAndEE
) -> bytes:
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
    if role == 'paired':
        w = v['worker'].copy()
        if w.pop('delivery_authorized', None) is not False or w.pop('execution_authorized', None) is not False:
            raise _deny()
        w['release'] = obs.WorkerRelease(**w['release'])
        w['observed_at'] = datetime.fromisoformat(w['observed_at'])
        v['worker'] = obs.ObservedDeploymentWorker(**w)
        v['ee_release'] = obs.WorkerRelease(**v['ee_release'])
        v['measured_at'] = datetime.fromisoformat(v['measured_at'])
        value = obs.ObservedWorkerAndEE(**v)
    elif role == 'observer':
        v['release'] = obs.WorkerRelease(**v['release'])
        v['observed_at'] = datetime.fromisoformat(v['observed_at'])
        value = obs.ObservedDeploymentWorker(**v)
    else:
        v['release'] = obs.WorkerRelease(**v['release'])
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


def _measurement_job(
    role: str, p: PrincipalAppointment, release: obs.WorkerRelease, nonce: str, *, defer_registry_proof: bool = False
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    if defer_registry_proof and role != 'measurement-provenance':
        raise _deny()
    maximum = 4 * _MAX_PUBLIC_BUNDLE + 4 * _MAX
    data = (
        sys.stdin.buffer.readline(maximum + 1)
        if defer_registry_proof
        else sys.stdin.buffer.readline(4 * _MAX + 1)
        if role == 'measurement-writer'
        else sys.stdin.buffer.read(maximum + 1)
    )
    if defer_registry_proof and not data.endswith(b'\n'):
        raise _deny()
    if not 0 < len(data) <= 4 * _MAX_PUBLIC_BUNDLE + 4 * _MAX:
        raise _deny()
    body = json.loads(data)
    wire = bytes.fromhex(body['wire'])
    ledger_nonce = body['ledger_nonce']
    ledger = decode_bound_ledger(wire, appointment=p, nonce=ledger_nonce, now=datetime.now(UTC))
    if ledger is None:
        raise _deny()
    ee = obs.selected_ee_release()
    if ledger.intent.ee_digest != ee.manifest_digest or ee == release:
        raise _deny()
    if role == 'measurement-provenance':
        # Verify both exact public artifacts independently before issuing the
        # short-lived role challenges. No caller can choose an arbitrary image.
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(_public_verification, release, body['worker_bundles'])
            b = pool.submit(_public_verification, ee, body['ee_bundles'])
            worker, selected = a.result(), b.result()
        if worker is None or selected is None:
            raise _deny()
        if len({nonce, ledger_nonce, body['ee_nonce']}) != 3:
            raise _deny()

        def issue_registry_proofs() -> bytes:
            now = datetime.now(UTC)
            if decode_bound_ledger(wire, appointment=p, nonce=ledger_nonce, now=now) != ledger:
                raise _deny()
            key = _role_key()
            wp = prove_qualification(p, key, role='provenance', value=worker, nonce=nonce, now=now)
            ep = prove_qualification(p, key, role='provenance', value=selected, nonce=body['ee_nonce'], now=now)
            return _json({'worker': encode_result(wp, worker).hex(), 'ee': encode_result(ep, selected).hex()})

        if defer_registry_proof:
            import signal

            from scripts.devcontainer.worker_registry_epoch import serve_deferred_registry

            # Bounded process lifetime only; no proof expiry has started yet.
            signal.alarm(120)
            serve_deferred_registry(sys.stdin.buffer, sys.stdout.buffer, issue_registry_proofs)
        else:
            sys.stdout.buffer.write(issue_registry_proofs())
        return
    wp, worker = _decode(bytes.fromhex(body['registry']['worker']), 'provenance')
    ep, selected = _decode(bytes.fromhex(body['registry']['ee']), 'provenance')
    if type(worker) is not obs.VerifiedRegistryWorker or type(selected) is not obs.VerifiedRegistryWorker:
        raise _deny()
    if worker.release != release or selected.release != ee:
        raise _deny()
    now = datetime.now(UTC)
    for proof, value, n in ((wp, worker, body['worker_nonce']), (ep, selected, body['ee_nonce'])):
        if not verify_role_proof(
            p,
            proof.statement,
            proof.signature,
            role='provenance',
            operation='verify-registry',
            content_ref=registry_content_ref(value),
            nonce=n,
            now=now,
        ):
            raise _deny()
    if role == 'measurement-observer':
        scope = {
            'selected_digest': ledger.intent.ee_digest,
            'request_fingerprint': ledger.request['request_fingerprint'],
            'acknowledgement_fingerprint': ledger.acknowledgement['acknowledgement_fingerprint'],
            'acknowledged_at': _time(ledger.acknowledgement['acknowledged_at']),
            'expires_at': ledger.expires_at,
        }
        pair = obs.replay_paired_observer(p.project, release, selected, body['capture'], scope=scope, now=now)
        if pair is None:
            raise _deny()
        proof = prove_current_measurement(p, _role_key(), ledger=ledger, value=pair, nonce=nonce, now=datetime.now(UTC))
        sys.stdout.buffer.write(encode_result(proof, pair))
        return
    if role in ('measurement-verify', 'measurement-reviewer', 'measurement-custody', 'measurement-writer'):
        from app.common.credential_version_proof import canonical_statement
        from scripts.devcontainer import worker_measurement_delivery as delivery

        proof, pair = _decode(bytes.fromhex(body['observer']), 'paired')
        if type(pair) is not obs.ObservedWorkerAndEE:
            raise _deny()
        source_path = '/run/kaori/remote-preflight-source'
        if not os.statvfs(source_path).f_flag & os.ST_RDONLY:
            raise _deny()
        issued = (
            datetime.now(UTC)
            if role in ('measurement-verify', 'measurement-reviewer')
            else datetime.fromisoformat(body['issued_at'])
        )

        def prepare():
            return qualify_current_measurement(
                p,
                wire=wire,
                ledger_nonce=ledger_nonce,
                source=review_remote_source_candidate(source_path),
                pair=pair,
                worker=worker,
                ee=selected,
                observer_proof=proof,
                observer_nonce=body['observer_nonce'],
                worker_proof=wp,
                worker_nonce=body['worker_nonce'],
                ee_proof=ep,
                ee_nonce=body['ee_nonce'],
                now=datetime.now(UTC),
                issued=issued,
            )

        prepared = prepare()
        if prepared is None:
            raise _deny()
        if role == 'measurement-verify':
            print('CURRENT_MEASUREMENT_INPUTS=PASS; unsigned only; no runtime or execution authority')
            return
        statement = canonical_statement(prepared.payload)
        statement_nonce = body['statement_nonce']
        delivery_nonce = body['delivery_nonce']
        if (
            len(
                {
                    ledger_nonce,
                    body['observer_nonce'],
                    body['worker_nonce'],
                    body['ee_nonce'],
                    statement_nonce,
                    delivery_nonce,
                }
            )
            != 6
        ):
            raise _deny()
        if role == 'measurement-reviewer':
            auth = delivery.authorize_prepared(
                p,
                _role_key(),
                prepared,
                statement_nonce=statement_nonce,
                delivery_nonce=delivery_nonce,
                now=datetime.now(UTC),
            )
            sys.stdout.buffer.write(
                _json(
                    {
                        'statement': statement.hex(),
                        'issued_at': issued.isoformat(),
                        'authorization': delivery.encode_authorization(auth),
                    }
                )
            )
            return
        authorization = delivery.decode_authorization(body['authorization'])
        if bytes.fromhex(body['statement']) != statement:
            raise _deny()
        policy = authority_policy(p)

        def authorized():
            return prepare() == prepared and delivery.verify_authorization(
                p,
                authorization,
                statement=statement,
                statement_nonce=statement_nonce,
                delivery_nonce=delivery_nonce,
                now=datetime.now(UTC),
            )

        if not authorized():
            raise _deny()
        if role == 'measurement-custody':
            from scripts.devcontainer.worker_authority_custody import OpenBaoWorkerCustody

            custody = OpenBaoWorkerCustody(
                policy=policy,
                cluster_id=p.cluster,
                purpose='measurement',
                key_version=1,
                workload_public_sha256=p.measurement_identity_ref,
                authorize_statement=lambda candidate, purpose, raw: (
                    candidate == policy and purpose == 'measurement' and raw == statement and authorized()
                ),
                clock=lambda: datetime.now(UTC),
            )
            signed = custody.sign(statement)
            if signed.custodian_id != policy.custodian_id or not authorized():
                raise _deny()
            sys.stdout.buffer.write(_json({'signature': signed.signature.hex()}))
            return
        from scripts.devcontainer.worker_authority_delivery import install_worker_authority_candidate

        content = canonical_statement({'payload': prepared.payload, 'signature': body['signature']})

        def verify_current():
            if not authorized():
                raise _deny()
            challenge = secrets.token_hex(32)
            print(json.dumps({'kind': 'verify-current', 'challenge': challenge}), flush=True)
            line = sys.stdin.buffer.readline(4 * _MAX + 1)
            if not 0 < len(line) <= 4 * _MAX:
                raise _deny()
            fresh = json.loads(line)
            if fresh.get('challenge') != challenge:
                raise _deny()
            timestamp = datetime.now(UTC)
            latest = decode_bound_ledger(
                bytes.fromhex(fresh['wire']), appointment=p, nonce=fresh['ledger_nonce'], now=timestamp
            )
            if latest is None or not delivery.same_ledger(ledger, latest):
                raise _deny()
            scope = {
                'selected_digest': latest.intent.ee_digest,
                'request_fingerprint': latest.request['request_fingerprint'],
                'acknowledgement_fingerprint': latest.acknowledgement['acknowledgement_fingerprint'],
                'acknowledged_at': _time(latest.acknowledgement['acknowledged_at']),
                'expires_at': latest.expires_at,
            }
            renewed = obs.replay_paired_observer(
                p.project, release, selected, fresh['capture'], scope=scope, now=timestamp
            )
            if not delivery.same_observation(pair, renewed) or not authorized():
                raise _deny()
            return timestamp

        if not install_worker_authority_candidate(
            project=p.project,
            purpose='measurement',
            name=prepared.name,
            content=content,
            review_root=policy.review_root,
            runtime_root=policy.runtime_root,
            verify_current=verify_current,
        ):
            raise _deny()
        print('CURRENT_MEASUREMENT_DELIVERY=PASS; signed evidence only; no runtime or execution authority', flush=True)
        return

    raise _deny()


def main() -> None:
    if len(sys.argv) not in (5, 6, 7):
        raise _deny()
    role, project, connection, nonce = sys.argv[1:5]
    deferred = len(sys.argv) == 6
    if deferred and (role != 'measurement-provenance' or sys.argv[5] != '--defer-registry-proof'):
        raise _deny()
    launch = None
    if len(sys.argv) == 7:
        launch = sys.argv[6]
        if (
            sys.argv[5] != '--prewarm'
            or role not in ('measurement-observer', 'measurement-reviewer', 'measurement-custody', 'measurement-writer')
            or re.fullmatch(r'[a-f0-9]{64}', launch) is None
        ):
            raise _deny()
        import signal

        signal.alarm(180)
    if os.geteuid() != (0 if role == 'measurement-writer' else 1000):
        raise _deny()
    if re.fullmatch(r'[1-9][0-9]{0,8}', connection) is None:
        raise _deny()
    i = json.loads(_read_public('intake.json'))
    p, _ = _context(
        project, i['cluster'], i['source'], i['image'], int(connection), writer=role == 'measurement-writer'
    )
    release = obs.read_worker_release(_ROOT)
    if launch is not None:
        from scripts.devcontainer.worker_result_identity import public_release_hashes

        sys.stdout.buffer.write(
            _json(
                {
                    'schema': 'kaori.automation.producer_ready.v1',
                    'role': role,
                    'project': project,
                    'connection': int(connection),
                    'nonce': nonce,
                    'launch': launch,
                    'release_hashes': public_release_hashes(_ROOT),
                }
            )
            + b'\n'
        )
        sys.stdout.buffer.flush()
    if role.startswith('measurement-'):
        _measurement_job(role, p, release, nonce, defer_registry_proof=deferred)
    elif role == 'observer':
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
