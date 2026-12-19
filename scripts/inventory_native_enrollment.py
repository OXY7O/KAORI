"""One-shot bundled OpenBao operator. Never launched by web, F5, or workers."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta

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
    raw: str, *, target: str, source: str, image: str, cluster: str, now: datetime
) -> tuple[InventoryStoreReference, str]:
    """Rebuild the plan from its public inputs; reject substituted provider rules."""
    if len(raw) > _MAX_ADMISSION or not raw.isascii() or now.utcoffset() is None:
        raise _deny()
    try:
        packet = json.loads(raw, object_pairs_hook=_unique)
        if (
            not isinstance(packet, dict)
            or set(packet) != {'schema', 'target', 'source_sha', 'image', 'cluster_id', 'expires_at', 'plan'}
            or packet['schema'] != 'kaori.inventory.publisher.native_admission.v1'
            or re.fullmatch(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*', target) is None
            or re.fullmatch(r'[a-f0-9]{40}', source) is None
            or re.fullmatch(r'ghcr\.io/oxy7o/kaori@sha256:[a-f0-9]{64}', image) is None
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


def main() -> None:
    token = ''
    try:
        if os.getenv('APP_ENV') != 'production' or len(sys.argv) != 5:
            raise _deny()
        target, source, image, cluster = sys.argv[1:]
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
