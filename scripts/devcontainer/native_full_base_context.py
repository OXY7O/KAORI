"""Independent public scope for full-mode attachment before workspace policy mount.

The source-only App context is explicitly read from the existing current
deployment. The separate fixed role mounts the actual signed policy and
derives the full target; browser data, resolver observations and defaults
are not accepted as evidence. No request, ACK, grant or execution.
"""

from scripts.devcontainer.native_dns_base_context import (
    FLAGS,
    freeze_base_context,
    qualify_base_context,
    typed_base_context,
)
from scripts.devcontainer.portable_native_setup_display import _hex

SCHEMA = 'kaori.automation.native_full_attachment_base.v1'


def _deny():
    return ValueError('Full attachment base context unavailable or changed')


def build_full_base(packet, *, inventory_source_revision):
    if not _hex(inventory_source_revision, 40):
        raise _deny()
    return dict(
        schema=SCHEMA,
        base=packet,
        inventory_source_revision=inventory_source_revision,
        **{flag: False for flag in FLAGS},
    )


def qualify_full_base(value, *, scope, deployment, now):
    if (
        type(value) is not dict
        or set(value) != {'schema', 'base', 'inventory_source_revision', *FLAGS}
        or value['schema'] != SCHEMA
        or not _hex(value['inventory_source_revision'], 40)
        or any(value[k] is not False for k in FLAGS)
    ):
        raise _deny()
    return build_full_base(
        qualify_base_context(value['base'], scope=scope, deployment=deployment, now=now),
        inventory_source_revision=value['inventory_source_revision'],
    )


def freeze_full_base(value, *, until, now):
    return build_full_base(
        freeze_base_context(value['base'], until=until, now=now),
        inventory_source_revision=value['inventory_source_revision'],
    )


def derive_full_target(value, *, policy_scope, clock):
    """Only the isolated typed reader consumes the actual mounted signed policy."""
    from dataclasses import asdict

    from app.infrastructure_automation.remote_combined_dns_policy import read_protected_combined_dns_policy
    from app.infrastructure_automation.remote_combined_technical_context import (
        CombinedTechnicalContextSnapshot,
        combined_target_authority_ref,
    )
    from app.infrastructure_automation.remote_combined_technical_source import (
        TECHNICAL_CANDIDATE_SHA,
        combined_technical_source_fingerprint,
    )
    from scripts.devcontainer.combined_native_policy_review_install import (
        QualifiedNativePolicyReaderScope,
        _valid,
    )

    try:
        if type(policy_scope) is not QualifiedNativePolicyReaderScope or not _valid(policy_scope):
            raise _deny()
        scope = asdict(policy_scope.scope)
        checked = qualify_full_base(value, scope=scope, deployment=value['base']['deployment'], now=clock())
        base, targets, expires = typed_base_context(checked['base'])
        revision = checked['inventory_source_revision']
        authority = combined_target_authority_ref(
            actor_id=checked['base']['deployment']['source_owner_id'],
            connection_id=scope['connection_id'],
            source_review_fingerprint=scope['source_review_fingerprint'],
            inventory_source_revision=revision,
            inventory_store_binding=base.inventory_store_binding,
            host_registry_fingerprint=base.host_registry_fingerprint,
            access_prerequisite_fingerprint=base.host_access_fingerprint,
            targets=targets,
            execution_environment_digest=scope['ee_digest'],
        )
        if (
            authority != base.target_authority_ref
            or scope['source_review_fingerprint'] != combined_technical_source_fingerprint()
            or not clock() < policy_scope.expires_at
        ):
            raise _deny()
        evidence = read_protected_combined_dns_policy(
            base_context=base,
            targets=targets,
            scope_expires_at=expires,
            now=clock(),
            expected_root_public_key=policy_scope.root_public_key,
            expected_policy_fingerprint=policy_scope.policy_generation,
        )
        if evidence is None or not clock() < min(evidence.expires_at, policy_scope.expires_at):
            raise _deny()
        return CombinedTechnicalContextSnapshot(
            evidence.context,
            targets,
            evidence.context.fingerprint(targets),
            TECHNICAL_CANDIDATE_SHA,
            revision,
            scope['ee_digest'],
            evidence.expires_at,
        )
    except Exception:
        raise _deny() from None
