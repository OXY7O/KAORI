"""Explicit disposable inventory/config migration and readback."""

from typing import TypedDict, Unpack

import click
from flask.cli import with_appcontext

from app.infrastructure_automation.kubernetes.inventory_kv import render_inventory_publication_policy
from app.infrastructure_automation.kubernetes.inventory_store import (
    LocalInventoryStoreIntent,
    observe_inventory_store,
    plan_inventory_store,
)


class _InventoryStoreOperationOptions(TypedDict):
    """Exact Click operation flags, separate from inventory identity."""

    publish: bool
    check_ansible: bool
    plan: bool
    show_policy: bool


@click.command(
    'automation-inventory-store', short_help='Publish or compare one local Kubespray inventory/config snapshot.'
)
@click.option('--connection-id', type=click.IntRange(min=1), required=True, help='Canonical Ansible integration ID.')
@click.option(
    '--provider-id', type=click.IntRange(min=1), required=True, help='Canonical OpenBao or Vault integration ID.'
)
@click.option('--cluster-id', required=True, help='Independently verified native cluster UUID.')
@click.option('--mount', required=True, help='Independently approved local KV v2 mount.')
@click.option('--pod-cidr', required=True)
@click.option('--service-cidr', required=True)
@click.option('--plan', is_flag=True, help='Show exact provider data ACL path without token, I/O or writes.')
@click.option('--show-policy', is_flag=True, help='With --plan, render the exact OpenBao create/read policy candidate.')
@click.option('--publish', is_flag=True, help='Create immutable version 1; default is read/compare only.')
@click.option(
    '--check-ansible', is_flag=True, help='Verify the exact readback with pinned Ansible inventory parser; read-only.'
)
@with_appcontext
def automation_inventory_store(
    connection_id: int,
    provider_id: int,
    cluster_id: str,
    mount: str,
    pod_cidr: str,
    service_cidr: str,
    **operation: Unpack[_InventoryStoreOperationOptions],
) -> None:
    intent = LocalInventoryStoreIntent(connection_id, provider_id, cluster_id, mount, pod_cidr, service_cidr)
    _run_inventory_store(intent, **operation)


def _run_inventory_store(
    intent: LocalInventoryStoreIntent, *, publish: bool, check_ansible: bool, plan: bool, show_policy: bool = False
) -> None:
    if show_policy and not plan:
        raise click.ClickException('Policy preview requires --plan and never performs a provider operation.')
    if plan:
        if publish or check_ansible:
            raise click.ClickException('Plan must be separate from publication and parser verification.')
        try:
            reference = plan_inventory_store(intent)
            policy = render_inventory_publication_policy(reference) if show_policy else None
        except Exception:
            raise click.ClickException(
                'Inventory plan blocked; review committed source, hosts and provider scope.'
            ) from None
        click.echo(f'Exact KV v2 ACL path: {reference.path.removeprefix("/v1/")}')
        click.echo('Expected version=1; PLAN ONLY: no provider access or write.')
        if policy is not None:
            click.echo('OpenBao policy candidate (not installed):')
            click.echo(policy)
        return
    if publish and check_ansible:
        raise click.ClickException('Publish and parser verification must be separate operations.')
    token = click.prompt('Short-lived scoped operator token', hide_input=True)
    try:
        receipt = observe_inventory_store(intent, token=token, publish=publish, check_ansible=check_ansible)
    except Exception as exc:
        raise click.ClickException(
            'Inventory store observation blocked; review scope, current source/hosts, native policy and readback.'
        ) from exc
    finally:
        del token
    click.echo(f'Exact provider inventory readback: version={receipt["version"]}, fingerprint={receipt["fingerprint"]}')
    click.echo(f'Ansible inventory parser: {receipt["ansible_inventory_parser"]}')
    click.echo('Historical evidence committed. No host or cluster execution authorized.')
