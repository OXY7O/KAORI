"""One-shot bundled OpenBao operator. Never launched by web, F5, or workers."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from app.bootstrap import inventory_publisher_operator as operator
from app.common.secret_provider_contracts import SecretProviderError
from app.infrastructure_automation.kubernetes.inventory_kv import InventoryStoreReference
from app.infrastructure_automation.kubernetes.inventory_publisher_enrollment import plan_inventory_publisher_enrollment
from app.integrations.secrets_management.secrets_pki.providers.kv2_http import KV2HTTPTransport, KV2TransportPolicy

_MAX_ADMISSION = 32768
_MAX_TOKEN = 4096


def _deny() -> ValueError:
    return ValueError('Invalid or expired native inventory publisher admission.')


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    values: dict[str, object] = {}
    for key, item in pairs:
        if key in values:
            raise _deny()
        values[key] = item
    return values


def parse_admission(
    raw: str, *, target: str, source: str, image: str, cluster: str, now: datetime, local: bool = False
) -> tuple[InventoryStoreReference, str]:
    """Rebuild the plan from its public inputs; reject substituted provider rules."""
    if len(raw) > _MAX_ADMISSION or not raw.isascii() or now.utcoffset() is None:
        raise _deny()
    try:
        packet = json.loads(raw, object_pairs_hook=_unique)
        schema = (
            'kaori.inventory.publisher.local_admission.v1' if local else 'kaori.inventory.publisher.native_admission.v1'
        )
        target_pattern = (
            r'kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}' if local else r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*'
        )
        image_pattern = r'sha256:[a-f0-9]{64}' if local else r'ghcr\.io/oxy7o/kaori@sha256:[a-f0-9]{64}'
        if (
            not isinstance(packet, dict)
            or set(packet) != {'schema', 'target', 'source_sha', 'image', 'cluster_id', 'expires_at', 'plan'}
            or packet['schema'] != schema
            or re.fullmatch(target_pattern, target) is None
            or re.fullmatch(r'[a-f0-9]{40}', source) is None
            or re.fullmatch(image_pattern, image) is None
            or (packet['target'], packet['source_sha'], packet['image'], packet['cluster_id'])
            != (target, source, image, cluster)
        ):
            raise _deny()
        expiry = datetime.fromisoformat(packet['expires_at'])
        if expiry.utcoffset() != timedelta(0) or not now < expiry <= now + timedelta(minutes=15):
            raise _deny()
        plan = packet['plan']
        keys = plan['auth_config']['jwt_validation_pubkeys']
        if not isinstance(keys, list) or len(keys) != 1 or not isinstance(keys[0], str):
            raise _deny()
        reference = InventoryStoreReference(
            plan['provider_id'],
            'openbao',
            cluster,
            'kaori-automation',
            plan['connection_id'],
            plan['inventory_fingerprint'],
        )
        if plan_inventory_publisher_enrollment(reference, keys[0]) != plan:
            raise _deny()
        return reference, keys[0]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise _deny() from None


def verify_completed_local_enrollment(
    raw: bytes,
    receipt: bytes,
    *,
    target: str,
    source: str,
    original_image: str,
    cluster: str,
    recorded_at: datetime,
    now: datetime,
    pending: bool,
) -> tuple[InventoryStoreReference, str]:
    """Verify past recovery evidence; this never admits a new publisher or a publication.

    The caller must have independently checked the installation's state directory,
    receipt ownership and absence of links, and held its lifecycle lock. The
    recorded timestamp is when the installer opened the completed transaction,
    not a substitute for the current time of any future operation.
    """
    if (
        pending is not False
        or type(raw) is not bytes
        or not 0 < len(raw) <= _MAX_ADMISSION
        or not raw.isascii()
        or not isinstance(recorded_at, datetime)
        or not isinstance(now, datetime)
        or recorded_at.utcoffset() != timedelta(0)
        or now.utcoffset() != timedelta(0)
        or recorded_at > now
        or not isinstance(source, str)
        or re.fullmatch(r'[a-f0-9]{40}', source) is None
        or not isinstance(cluster, str)
        or re.fullmatch(r'[a-f0-9-]{36}', cluster) is None
    ):
        raise _deny()
    if receipt != f'{cluster} {source} {sha256(raw).hexdigest()}\n'.encode('ascii'):
        raise _deny()
    return parse_admission(
        raw.decode('ascii'),
        target=target,
        source=source,
        image=original_image,
        cluster=cluster,
        now=recorded_at,
        local=True,
    )


def run_enrollment(
    transport: KV2HTTPTransport, reference: InventoryStoreReference, public_key: str, *, token: str
) -> operator.InventoryPublisherEnrollmentResult:
    """Retire only a qualified enrollment credential and verify its retirement."""
    if (
        transport.endpoint != operator.native.ENDPOINT
        or transport.namespace
        or not 1 <= len(token) <= _MAX_TOKEN
        or not token.isascii()
        or any(not 33 <= ord(char) <= 126 for char in token)
    ):
        raise _deny()
    operator.native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    name, acl = operator.native_inventory_enrollment_operator_acl(reference, public_key)
    operator._require_authority(transport, token, name, acl)
    try:
        return operator.enroll_native_inventory_publisher(reference, public_key, token=token, transport=transport)
    finally:
        try:
            operator.native._require_current_cluster(transport, cluster_id=reference.cluster_id)
            operator.native._write(transport, token, '/v1/auth/token/revoke-self', {})
            status, _ = transport._request('/v1/auth/token/lookup-self', token=token)
            if status != 403:
                raise _deny()
            operator.native._require_current_cluster(transport, cluster_id=reference.cluster_id)
        except (OSError, SecretProviderError, ValueError):
            raise SecretProviderError(
                'Enrollment credential retirement not confirmed. Preserve pending state.'
            ) from None


def run_installer_enrollment(
    transport: KV2HTTPTransport, reference: InventoryStoreReference, public_key: str, *, bootstrap_root: str
) -> operator.InventoryPublisherEnrollmentResult:
    """Use in-memory installer authority only to delegate the bounded enrollment.

    The installer still owns the initial root and its retirement. The enrollment
    itself only receives the disposable child token; no root token is passed to
    provider role creation, kept by the writer, or returned to the caller.
    """
    native = operator.native
    if (
        transport.endpoint != native.ENDPOINT
        or transport.namespace
        or not 1 <= len(bootstrap_root) <= _MAX_TOKEN
        or not bootstrap_root.isascii()
        or any(not 33 <= ord(char) <= 126 for char in bootstrap_root)
    ):
        raise _deny()
    native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    authority = native._data(transport, bootstrap_root, '/v1/auth/token/lookup-self')
    if (
        authority is None
        or authority.get('policies') != ['root']
        or authority.get('identity_policies') not in (None, [])
    ):
        raise _deny()
    native._verify_internal_audit(native._read_metadata(transport, bootstrap_root, '/v1/sys/audit'))
    name, acl = operator.native_inventory_enrollment_operator_acl(reference, public_key)
    policy_path = '/v1/sys/policies/acl/' + name
    if native._data(transport, bootstrap_root, policy_path) is not None:
        raise _deny()
    native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    native._write(transport, bootstrap_root, policy_path, {'policy': acl})
    status, response = transport._request(
        '/v1/auth/token/create',
        token=bootstrap_root,
        method='POST',
        payload={
            'policies': [name],
            'no_default_policy': True,
            'renewable': False,
            'type': 'service',
            'ttl': '300s',
            'explicit_max_ttl': '300s',
        },
    )
    auth = response.get('auth')
    child = auth.get('client_token') if isinstance(auth, dict) else None
    if status != 200 or not isinstance(child, str) or child == bootstrap_root:
        raise _deny()
    # An uncertain enrollment or revocation must keep the policy for audit;
    # the issued child is non-renewable and time-limited by the provider.
    result = run_enrollment(transport, reference, public_key, token=child)
    del child, auth, response
    native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    current_policy = native._data(transport, bootstrap_root, policy_path)
    if current_policy is None or not native._policy_matches(current_policy, acl):
        raise _deny()
    status, _ = transport._request(policy_path, token=bootstrap_root, method='DELETE')
    if status != 204 or native._data(transport, bootstrap_root, policy_path) is not None:
        raise _deny()
    native._require_current_cluster(transport, cluster_id=reference.cluster_id)
    return result


def main() -> None:
    token = ''
    try:
        installer = len(sys.argv) == 6 and sys.argv[5] == '--installer-bootstrap'
        if os.getenv('APP_ENV') != 'production' or (len(sys.argv) != 5 and not installer):
            raise _deny()
        target, source, image, cluster = sys.argv[1:5]
        if installer and (
            os.getenv('KAORI_NATIVE_INVENTORY_INSTALLER_BOOTSTRAP') != '1'
            or not stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode)
        ):
            raise _deny()
        if os.getenv('KAORI_SERVER_NATIVE_TARGET') != target:
            raise _deny()
        admission = sys.stdin.readline(_MAX_ADMISSION + 2).removesuffix('\n')
        reference, public_key = parse_admission(
            admission, target=target, source=source, image=image, cluster=cluster, now=datetime.now(UTC)
        )
        token = sys.stdin.readline(_MAX_TOKEN + 2).removesuffix('\n')
        if sys.stdin.read(1):
            raise _deny()
        transport = KV2HTTPTransport(
            endpoint=operator.native.ENDPOINT,
            policy=KV2TransportPolicy(
                provider_label='OpenBao',
                allowed_origins_env='INTEGRATION_OPENBAO_ALLOWED_ORIGINS',
                ca_bundle_env='INTEGRATION_OPENBAO_CA_BUNDLE',
            ),
        )
        if installer:
            result = run_installer_enrollment(transport, reference, public_key, bootstrap_root=token)
        else:
            result = run_enrollment(transport, reference, public_key, token=token)
        print(f'NATIVE_INVENTORY_ENROLLMENT_READBACK=PASS objects_created={result.objects_created} credential=retired')
    except Exception:
        raise SystemExit(
            'Native enrollment blocked or incomplete; preserve state and inspect provider audit.'
        ) from None
    finally:
        del token


if __name__ == '__main__':
    main()
