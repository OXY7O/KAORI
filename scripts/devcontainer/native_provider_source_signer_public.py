"""Public-only native signer plan and source statement, safe on installer host."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from scripts.devcontainer.combined_native_setup_owner_transport import qualify_metadata_workload_result
from scripts.devcontainer.managed_issuer_protocol import canonical_statement as canonical
from scripts.devcontainer.managed_native_owner_registration import PURPOSES, provider_reference
from scripts.devcontainer.native_provider_metadata_cohort_public import qualify_cohort_presentation, qualify_packet
from scripts.devcontainer.portable_worker_custody_setup import _binding

IDENTITY = '/run/kaori/native-provider-signer/identity.pem'
SCHEMA = 'kaori.automation.native_provider_source_signer_cohort.v1'
SOURCE_SCHEMA = 'kaori.automation.combined_native_provider_source_identity.v2'
FLAGS = dict(execution_authorized=False, mutation_authorized=False, provider_registration_authorized=False)
SHORT = dict(
    dns_resolution='dns',
    network_path_policy='network',
    privileged_identity='privilege',
    independent_clock_reference='clock',
)


def _deny():
    return ValueError('Independent native source signer unavailable or unqualified')


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def signer_contract(project, purpose):
    match = re.fullmatch(r'kaori-dev-fresh-vscode-([a-f0-9]{16})', project) if type(project) is str else None
    if match is None or purpose not in SHORT:
        raise _deny()
    suffix, short = match.group(1), SHORT[purpose]
    authority = f'native-provider-{suffix}-{short}-signer'
    return authority, 'kaori-' + authority, f'kaori-native-provider-{suffix}', short + '-source'


def signer_policy(project, purpose):
    _, _, mount, key = signer_contract(project, purpose)
    return (
        'path "auth/token/lookup-self" { capabilities = ["read"] }\n'
        f'path "{mount}/sign/{key}" {{ capabilities = ["update"] }}\n'
    )


def canonical_workload(value):
    public = serialization.load_pem_public_key(value['public_key'].encode('ascii'))
    if not isinstance(public, rsa.RSAPublicKey) or public.key_size != 3072:
        raise _deny()
    encoded = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if sha256(encoded).hexdigest() != value['workload_public_sha256']:
        raise _deny()
    return value['workload_public_sha256']


def derive_signer_public(packet, *, now):
    try:
        if type(packet) is not dict or set(packet) != {'metadata', 'metadata_presentation', 'signers'}:
            raise _deny()
        request = packet['metadata']['request']
        if request['predecessor_fingerprint'] is not None:
            raise _deny()
        meta = qualify_cohort_presentation(packet['metadata'], packet['metadata_presentation'], now=now)
        fields = qualify_packet(packet['metadata'], now=now)
        if type(packet['signers']) is not dict or set(packet['signers']) != set(fields):
            raise _deny()
        scope = request['scope']
        seen = {canonical_workload(v) for v in packet['metadata']['workloads'].values()}
        if len(seen) != len(fields):
            raise _deny()
        roles = {}
        for purpose, row in sorted(fields.items()):
            value = qualify_metadata_workload_result(packet['signers'][purpose])
            digest = canonical_workload(value)
            if digest in seen:
                raise _deny()
            seen.add(digest)
            authority, policy, _, _ = signer_contract(scope['project'], purpose)
            mount = f'kaori-runtime-{authority}-jwt'
            acl = signer_policy(scope['project'], purpose)
            contract = dict(
                authority=authority,
                policy=policy,
                mount=mount,
                role='signer',
                acl=acl,
                workload_public_sha256=digest,
                token_type='batch',
                ttl=300,
                cluster=scope['cluster'],
            )
            roles[purpose] = dict(
                signer_workload_sha256=digest,
                metadata_workload_sha256=row['workload_public_sha256'],
                public_key=row['provider_public_key'],
                authority_ref=row['authority_ref'],
                source_fingerprint=row['source_fingerprint'],
                policy=policy,
                jwt_mount=mount,
                role_fingerprint=sha256(canonical(contract)).hexdigest(),
            )
        public = dict(
            schema=SCHEMA,
            scope=scope,
            catalog_fingerprint=request['catalog_fingerprint'],
            metadata_cohort_fingerprint=meta['cohort_fingerprint'],
            roles=roles,
            issued_at=request['issued_at'],
            expires_at=request['expires_at'],
            owner_public_key=packet['metadata']['owner_public_key'],
            **FLAGS,
        )
        return dict(public, cohort_fingerprint=sha256(canonical(public)).hexdigest())
    except Exception:
        raise _deny() from None


def signer_admin_payload(packet, public, *, now):
    if derive_signer_public(packet, now=now) != public:
        raise _deny()
    return dict(
        schema='kaori.automation.native_provider_source_signer_admin_approval.v1',
        operation='enroll-exact-source-signing-workloads',
        scope=public['scope'],
        catalog_fingerprint=public['catalog_fingerprint'],
        cohort_fingerprint=public['cohort_fingerprint'],
        owner_public_key=public['owner_public_key'],
        issued_at=public['issued_at'],
        expires_at=public['expires_at'],
        source_signing_role_authorized=True,
        **FLAGS,
    )


@dataclass(frozen=True, slots=True, repr=False)
class SourceSignerContext:
    scope: dict
    purpose: str
    workload_public_sha256: str
    public_key: str
    authority_ref: str
    source_fingerprint: str
    catalog_fingerprint: str
    issued_at: datetime
    expires_at: datetime


def source_receipt_statement(context):
    if (
        type(context) is not SourceSignerContext
        or type(context.scope) is not dict
        or set(context.scope)
        != {'project', 'cluster', 'source', 'image', 'connection_id', 'source_review_fingerprint', 'ee_digest'}
    ):
        raise _deny()
    scope = context.scope
    _binding(scope['project'], scope['cluster'], scope['source'], scope['image'])
    if (
        type(scope['connection_id']) is not int
        or scope['connection_id'] <= 0
        or not _digest(scope['source_review_fingerprint'])
        or type(scope['ee_digest']) is not str
        or re.fullmatch(r'sha256:[a-f0-9]{64}', scope['ee_digest']) is None
        or context.purpose not in PURPOSES
        or not all(
            _digest(v)
            for v in (
                context.workload_public_sha256,
                context.public_key,
                context.source_fingerprint,
                context.catalog_fingerprint,
            )
        )
        or context.authority_ref != provider_reference(scope, context.purpose)
        or type(context.issued_at) is not datetime
        or type(context.expires_at) is not datetime
    ):
        raise _deny()
    return dict(
        schema=SOURCE_SCHEMA,
        scope=scope,
        purpose=context.purpose,
        source_fingerprint=context.source_fingerprint,
        catalog_fingerprint=context.catalog_fingerprint,
        public_key=context.public_key,
        authority_ref=context.authority_ref,
        issued_at=context.issued_at.isoformat(),
        expires_at=context.expires_at.isoformat(),
        execution_authorized=False,
        mutation_authorized=False,
    )
