"""One protected Development transition; host never receives native root."""

from __future__ import annotations

import base64
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from scripts.devcontainer.managed_issuer_host_controller import sign_with_existing_host_key
from scripts.devcontainer.managed_issuer_protocol import canonical_statement
from scripts.devcontainer.managed_ssh_metadata_rendezvous import (
    continuation_payload,
    publish_frame,
    read_frame,
    verify_ready,
)

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'kaori.local.managed_ssh_combined_install.v1'
PROOF = 'kaori.local.managed_ssh_combined_proof.v1'
READBACK = 'kaori.local.managed_ssh_combined_installed.v1'


def _deny():
    return ValueError('Managed SSH metadata combined transition refused; preserve target. No automatic retry.')


@dataclass(frozen=True, slots=True, repr=False)
class CombinedOutcome:
    observation: dict
    installation: object
    bound: bytes
    native_result: dict
    combined_result: dict


def wait_for_ready(process, directory, *, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise _deny()
        ready = read_frame(directory, 'metadata-ready.json')
        if ready is not None:
            return ready
        time.sleep(0.25)
    raise _deny()


def coordinate_combined(installer, metadata, prepared, process, requests, results, session_ref, *, timeout):
    """Only after exact native ready: refresh, then strict installer observe.

    The native recovery process waits on the independently signed public
    continuation, not host credentials, and owns its root retirement.
    """
    try:
        start = time.monotonic()
        ready = verify_ready(
            wait_for_ready(process, results, timeout=timeout),
            session_ref,
            prepared.permit.evidence_ref,
            prepared.permit.plan.fingerprint,
            now=datetime.now(UTC),
        )
        if metadata.current(prepared) is not True:
            raise _deny()
        count = metadata.collect(prepared)
        collected = datetime.now(UTC)
        observation, installation, bound, native, require_existing = installer.prepare_combined_proof()
        if metadata.current(prepared) is not True:
            raise _deny()
        payload = continuation_payload(
            ready,
            native,
            count,
            collected_at=collected,
            issuer_expiry=installer.issuer.expires_at,
            now=datetime.now(UTC),
            require_existing=require_existing,
        )
        signed = canonical_statement(
            {
                'payload': payload,
                'signature': sign_with_existing_host_key(
                    installer.host.directory, canonical_statement(payload), installer.pin
                ).hex(),
            }
        )
        publish_frame(
            requests,
            'proof.json',
            {'schema': PROOF, 'proof': native, 'continuation': base64.b64encode(signed).decode('ascii')},
        )
        if process.wait(timeout=max(1, timeout - (time.monotonic() - start))) != 0:
            raise _deny()
        combined = read_frame(results, 'combined-readback.json')
        expected = dict(
            schema=READBACK,
            session_ref=session_ref,
            metadata_ref=prepared.permit.evidence_ref,
            metadata_plan=prepared.permit.plan.fingerprint,
            proof_ref=installation.install_ref,
            proof_plan=installation.plan_ref,
            temporary_authority='retired',
        )
        native_result = read_frame(results, 'readback.json')
        if combined != expected or native_result != dict(
            schema='kaori.local.managed_ssh_native_installed.v1',
            install_ref=installation.install_ref,
            plan_ref=installation.plan_ref,
            temporary_authority='retired',
        ):
            raise _deny()
        return CombinedOutcome(observation, installation, bound, native_result, combined)
    except Exception:
        raise _deny() from None


def combined_native_transition(installer, metadata, prepared):
    """Explicit one-time interactive Development transition; no ordinary UI caller."""
    if not all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)):
        raise _deny()
    installer.runtime()
    runtime = Path('/run/user/1000')
    if (
        os.geteuid() != 1000
        or runtime.resolve(strict=True) != runtime
        or subprocess.check_output(['stat', '-f', '-c', '%T', str(runtime)], text=True, timeout=5).strip() != 'tmpfs'
    ):
        raise _deny()
    issuer = installer.issuer
    session = secrets.token_hex(32)
    directory = Path(tempfile.mkdtemp(prefix='kaori-ssh-combined-', dir=runtime))
    process = None
    safe_cleanup = False
    try:
        intake = directory / 'intake.json'
        initial = dict(
            schema=SCHEMA,
            session_ref=session,
            metadata_packet=prepared.packet,
            metadata_public=prepared.public,
            metadata_permit=base64.b64encode(prepared.permit.raw).decode('ascii'),
        )
        with intake.open('xb') as stream:
            stream.write(canonical_statement(initial))
            stream.flush()
            os.fsync(stream.fileno())
        intake.chmod(0o400)
        requests = directory / 'requests'
        results = directory / 'results'
        requests.mkdir(mode=0o700)
        results.mkdir(mode=0o700)
        args = [
            'docker',
            '--context',
            installer.host.context,
            'run',
            '--rm',
            '-i',
            '-t',
            '--pull',
            'never',
            '--user',
            '1000:1000',
            '--network',
            issuer.project + '_default',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--label',
            'com.docker.compose.service=managed-ssh-recovery-isolated',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
            '--mount',
            f'type=volume,source={issuer.authority_volume},target=/run/kaori/issuer-authority,volume-nocopy,readonly',
            '--mount',
            f'type=volume,source=kaori-dev-native-portable-state-v1,volume-nocopy,volume-subpath={issuer.project}/public-ca.crt,target=/run/kaori/operator-ca.crt,readonly',
            '--mount',
            f'type=bind,source={installer.receipt_path},target=/run/kaori/ssh-evidence/{installer.receipt.name},readonly',
            '--mount',
            f'type=bind,source={intake},target=/run/kaori/managed-ssh-installer/intake.json,readonly',
            '--mount',
            f'type=bind,source={requests},target=/run/kaori/managed-ssh-installer-requests,readonly',
            '--mount',
            f'type=bind,source={results},target=/run/kaori/managed-ssh-installer-result',
            '--workdir',
            '/workspace/kaori',
        ]
        environment = dict(
            APP_ENV='production',
            KAORI_LOCAL_RECOVERY_TARGET=issuer.project,
            KAORI_NATIVE_SSH_RECOVERY='1',
            KAORI_LOCAL_SSH_RECOVERY='1',
            KAORI_LOCAL_ISSUER_RECOVERY='1',
            KAORI_LOCAL_MANAGED_SSH_INSTALL_RECOVERY='1',
            KAORI_LOCAL_MANAGED_SSH_COMBINED_INSTALL='1',
            KAORI_MANAGED_ISSUER_SOURCE_SHA=issuer.source_sha,
            KAORI_NATIVE_RECOVERY_IMAGE=issuer.job_image,
            KAORI_MANAGED_SSH_INSTALL_READBACK='1',
            INTEGRATION_OPENBAO_ALLOWED_ORIGINS='https://secret-store:8200',
            INTEGRATION_OPENBAO_CA_BUNDLE='/run/kaori/operator-ca.crt',
            PYTHONDONTWRITEBYTECODE='1',
            FLASK_SKIP_DOTENV='1',
        )
        for key, value in environment.items():
            args += ['--env', key + '=' + value]
        args += [
            '--entrypoint',
            'python',
            issuer.job_image,
            '-B',
            '-m',
            'scripts.openbao_native_recovery',
            'install-managed-ssh-evidence-identities',
            issuer.cluster_id,
        ]
        process = subprocess.Popen(args, cwd=ROOT)
        outcome = coordinate_combined(installer, metadata, prepared, process, requests, results, session, timeout=900)
        safe_cleanup = True
        return outcome
    except Exception:
        if process is not None and process.poll() is None:
            try:
                publish_frame(
                    requests,
                    'abort.json',
                    {'schema': 'kaori.local.managed_ssh_metadata.abort.v1', 'session_ref': session},
                )
            except Exception:
                pass
            # Do not kill a running native root holder. The protected
            # dispatcher owns retirement; retain public rendezvous on uncertainty.
            try:
                process.wait(timeout=300)
            except subprocess.TimeoutExpired:
                raise _deny() from None
        safe_cleanup = process is None or process.poll() is not None
        raise _deny() from None
    finally:
        if safe_cleanup:
            shutil.rmtree(directory)
