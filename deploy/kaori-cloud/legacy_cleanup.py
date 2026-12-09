"""Fixture-qualified cleanup planning and sequencing; no live mutation adapter."""

import hashlib
import json
import re
from copy import deepcopy

from legacy_preflight import NETWORK_LABEL, PROJECT, PROJECT_LABEL, SERVICE_LABEL, VOLUME_LABEL, assess

CORE_VOLUMES = {
    'kaori-production-instance': 'kaori_production_instance',
    'kaori-vps-postgres-data': 'kaori_vps_postgres_data',
    'kaori-vps-redis-data': 'kaori_vps_redis_data',
}
STATE_SERVICES = {'postgres', 'redis'}


class CleanupBlocked(RuntimeError):
    """Stop at the first failed precondition or postcondition."""


def _full_id(identity):
    if not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{64}', identity):
        raise CleanupBlocked('Expected a full Docker resource ID.')
    return identity


def _insert(mapping, key, value):
    if key in mapping:
        raise CleanupBlocked('Duplicate resource identity.')
    mapping[key] = value


def inventory_view(inventory):
    """Build a private, deterministic resource projection without ENV or raw labels."""
    host = inventory['host']
    daemon = inventory['daemon_id']
    if not isinstance(host, str) or not host or not isinstance(daemon, str) or not daemon:
        raise CleanupBlocked('Trusted host and daemon identity are required.')
    network_ids = {item['Name']: item['Id'] for item in inventory['networks']}
    containers = {}
    for item in inventory['containers']:
        labels = item['Config'].get('Labels') or {}
        project = labels.get(PROJECT_LABEL)
        state = item['State']
        mounts = [
            [m['Type'], m.get('Name'), m.get('Source'), m.get('Destination'), m.get('RW')]
            for m in item['Mounts']
        ]
        networks = item['NetworkSettings']['Networks'] or {}
        attachments = {}
        for name, network in networks.items():
            network_id = network.get('NetworkID')
            if not network_id and state['Running'] is False:
                network_id = network_ids.get(name)
            if not network_id or network_ids.get(name) != network_id:
                raise CleanupBlocked('Unverified container network identity.')
            attachments[name] = network_id
        _insert(
            containers,
            _full_id(item['Id']),
            {
                'project': project,
                'service': labels.get(SERVICE_LABEL),
                'running': state['Running'],
                'health': None if project == PROJECT else (state.get('Health') or {}).get('Status'),
                'mounts': sorted(mounts, key=json.dumps),
                'networks': attachments,
            },
        )
    volumes = {}
    for item in inventory['volumes']:
        labels = item.get('Labels') or {}
        _insert(
            volumes,
            item['Name'],
            {
                'project': labels.get(PROJECT_LABEL),
                'compose_volume': labels.get(VOLUME_LABEL),
                'driver': item['Driver'],
                'created': item.get('CreatedAt'),
                'mountpoint': item.get('Mountpoint'),
                'has_options': bool(item.get('Options')),
            },
        )
    networks = {}
    for item in inventory['networks']:
        labels = item.get('Labels') or {}
        _insert(
            networks,
            _full_id(item['Id']),
            {
                'name': item['Name'],
                'project': labels.get(PROJECT_LABEL),
                'compose_network': labels.get(NETWORK_LABEL),
                'driver': item['Driver'],
                'scope': item['Scope'],
                'members': sorted(
                    key
                    for key in (item.get('Containers') or {})
                    if key not in containers or containers[key]['running'] is not False
                ),
            },
        )
    return {'host': host, 'daemon_id': daemon, 'containers': containers, 'volumes': volumes, 'networks': networks}


def build_plan(inventory):
    """Derive exact operations from an assessed inventory, never from user paths."""
    assessment = assess(inventory['containers'], inventory['volumes'], inventory['networks'])
    if assessment['blockers']:
        raise CleanupBlocked('Legacy inventory contains blockers.')
    view = inventory_view(inventory)
    owned = {key: item for key, item in view['containers'].items() if item['project'] == PROJECT}
    if not owned or any(type(item['running']) is not bool for item in owned.values()):
        raise CleanupBlocked('Legacy container state is incomplete.')
    # Historical edge volumes require separately proven identity; never infer
    # their logical Compose labels from a physical volume name.
    if set(assessment['candidate_volumes']) != set(CORE_VOLUMES):
        raise CleanupBlocked('Canonical volume set is incomplete or contains conditional legacy volumes.')
    for name, logical in CORE_VOLUMES.items():
        volume = view['volumes'][name]
        if volume['compose_volume'] != logical or not volume['created'] or not volume['mountpoint']:
            raise CleanupBlocked('Canonical volume identity is incomplete or mismatched.')
    networks = [key for key, item in view['networks'].items() if item['name'] == PROJECT]
    if len(networks) != 1 or assessment['candidate_networks'] != 1:
        raise CleanupBlocked('Dedicated network identity is incomplete.')
    order = sorted(owned, key=lambda key: (owned[key]['service'] in STATE_SERVICES, key))
    actions = [('stop-container', key) for key in order if owned[key]['running']]
    actions.extend(('remove-container', key) for key in order)
    actions.extend(('remove-volume', name) for name in sorted(CORE_VOLUMES))
    actions.append(('remove-network', networks[0]))
    return {'target': PROJECT, 'baseline': view, 'actions': actions}


def confirmation_for(plan):
    """Bind explicit confirmation to the exact private plan and target."""
    payload = json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()
    return f'DISCARD {PROJECT} {hashlib.sha256(payload).hexdigest()}'


def _advance(expected, operation, identity):
    if operation == 'stop-container':
        expected['containers'][identity]['running'] = False
        for network in expected['networks'].values():
            if identity in network['members']:
                network['members'].remove(identity)
    elif operation == 'remove-container':
        if expected['containers'][identity]['running']:
            raise CleanupBlocked('Refusing to remove a running container.')
        del expected['containers'][identity]
        for network in expected['networks'].values():
            if identity in network['members']:
                network['members'].remove(identity)
    elif operation == 'remove-volume':
        if any(m[1] == identity for c in expected['containers'].values() for m in c['mounts']):
            raise CleanupBlocked('Volume still has a container consumer.')
        del expected['volumes'][identity]
    elif operation == 'remove-network':
        if expected['networks'][identity]['members']:
            raise CleanupBlocked('Network still has a consumer.')
        if any(identity in c['networks'].values() for c in expected['containers'].values()):
            raise CleanupBlocked('Network still has an attachment.')
        del expected['networks'][identity]
    else:
        raise CleanupBlocked('Unexpected cleanup operation.')


def execute_plan(plan, confirmation, snapshot, fence, mutate):
    """Exercise the sequence through an injected adapter; no Docker CLI is provided.

    A real adapter requires separately admitted host writer fencing, path/edge
    ownership, exact identity checks and disposable Docker rehearsal. Failure
    stops immediately; no retry, rollback, or automatic continuation.
    """
    if confirmation != confirmation_for(plan):
        raise CleanupBlocked('Exact plan confirmation is required.')
    if fence() is not True or build_plan(snapshot()) != plan:
        raise CleanupBlocked('Fence or initial inventory changed.')
    expected = deepcopy(plan['baseline'])
    completed = []
    for operation, identity in plan['actions']:
        if fence() is not True or inventory_view(snapshot()) != expected:
            raise CleanupBlocked('Fence or resource inventory changed before operation.')
        _advance(expected, operation, identity)
        mutate(operation, identity)
        if inventory_view(snapshot()) != expected:
            raise CleanupBlocked('Resource preservation or operation postcondition failed.')
        completed.append(operation)
    if fence() is not True or inventory_view(snapshot()) != expected:
        raise CleanupBlocked('Final preservation or fence check failed.')
    return {'status': 'FIXTURE SEQUENCE PASS', 'completed_operations': completed, 'paths_preserved': True}
