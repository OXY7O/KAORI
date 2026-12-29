"""Exact independent inspection contract for four prepared combined roles.

Only fixed source-created arguments can be qualified. No actual Docker
dispatch, root writer, host access or private role discovery occurs here.
"""

from __future__ import annotations

import re

from app.infrastructure_automation.remote_combined_technical_lifecycle import valid_reservation
from app.infrastructure_automation.remote_runtime_measurement import _digest
from scripts.devcontainer.worker_authority_ledger_launcher import BoundLedger
from scripts.devcontainer.worker_combined_technical_key_transport import (
    combined_key_custody_job,
    combined_key_reviewer_job,
)
from scripts.devcontainer.worker_combined_technical_owner_session import prewarmed_owner_job
from scripts.devcontainer.worker_result_launch import WorkerMount

ROLES = frozenset(('owner', 'reviewer', 'key-reviewer', 'measurement-custody'))


def prepared_role_args(bound, reservation, request_fingerprint, role, *, split_receipt=False):
    if (
        type(bound) is not BoundLedger
        or not valid_reservation(reservation)
        or not _digest(request_fingerprint)
        or role not in ROLES
        or type(split_receipt) is not bool
    ):
        raise ValueError('Exact prepared combined role required')
    if role in ('owner', 'reviewer'):
        return prewarmed_owner_job(bound, reservation, request_fingerprint, role, split_receipt=split_receipt)
    if role == 'key-reviewer':
        return combined_key_reviewer_job(bound, reservation, split_receipt=split_receipt)
    return combined_key_custody_job(bound, reservation, split_receipt=split_receipt)


def qualify_prepared_role(
    bound, reservation, request_fingerprint, role, identifier, image_env, row, *, phase, split_receipt=False
):
    """Independent daemon inspection, not self-reported command evidence."""
    try:
        args = prepared_role_args(bound, reservation, request_fingerprint, role, split_receipt=split_receipt)
        return _qualify_fixed_role(bound.image, args, identifier, image_env, row, phase=phase)
    except Exception:
        return False


def _qualify_fixed_role(
    image, args, identifier, image_env, row, *, phase, publication_writer=False, archive_writer_mount=None
):
    # Only concrete role wrappers derive and pass the canonical args.
    try:
        if (
            not _digest(identifier)
            or type(image_env) is not tuple
            or phase not in ('created', 'running', 'exited')
            or any(type(x) is not str or '=' not in x for x in image_env)
        ):
            return False
        if archive_writer_mount is not None:
            from scripts.devcontainer.portable_docker import VOLUME

            if (
                publication_writer
                or type(archive_writer_mount) is not str
                or re.fullmatch(
                    'type=volume,source='
                    + re.escape(VOLUME)
                    + r',volume-subpath=kaori-dev-fresh-vscode-[a-f0-9]{16}/combined-terminal-review/[1-9][0-9]{0,8},'
                    + r'volume-nocopy,target=/run/kaori/combined-terminal-review-writer',
                    archive_writer_mount,
                )
                is None
                or args.count(archive_writer_mount) != 1
            ):
                return False
        cfg, host, state = row['Config'], row['HostConfig'], row['State']
        env = dict(x.split('=', 1) for x in image_env)
        if len(env) != len(image_env):
            return False
        mounts = []
        labels = {}
        for i, arg in enumerate(args):
            if arg == '-e':
                k, v = args[i + 1].split('=', 1)
                env[k] = v
            if arg == '--label':
                k, v = args[i + 1].split('=', 1)
                labels[k] = v
            if arg != '--mount':
                continue
            flags = args[i + 1].split(',')
            fields = dict(x.split('=', 1) for x in flags if '=' in x)
            writable = (publication_writer and fields.get('target') == '/run/kaori/combined-authority-writer') or (
                archive_writer_mount is not None and args[i + 1] == archive_writer_mount
            )
            if (
                (('readonly' not in flags) != writable)
                or fields.get('type') not in ('bind', 'volume')
                or writable
                and fields['type'] != 'volume'
            ):
                return False
            mounts.append(WorkerMount(fields['type'], fields['source'], fields['target'], fields.get('volume-subpath')))
        if (
            len({m.target for m in mounts}) != len(mounts)
            or len(host['Mounts']) != len(mounts)
            or len(row['Mounts']) != len(mounts)
        ):
            return False
        for m in mounts:
            configs = [x for x in host['Mounts'] if x['Target'] == m.target]
            observed = [x for x in row['Mounts'] if x['Destination'] == m.target]
            if len(configs) != 1 or len(observed) != 1:
                return False
            conf, actual = configs[0], observed[0]
            if m.kind == 'bind':
                if conf.get('BindOptions', {}) not in ({}, {'Propagation': 'rprivate'}):
                    return False
                conf = {k: v for k, v in conf.items() if k != 'BindOptions'}
            writable = (publication_writer and m.target == '/run/kaori/combined-authority-writer') or (
                archive_writer_mount is not None and m.target == '/run/kaori/combined-terminal-review-writer'
            )
            expected = m.host_config()
            expected['ReadOnly'] = not writable
            # Docker omits default false ReadOnly only on the exact
            # permitted writable writer target. An explicit null or other
            # value is not equivalent to false; all other mounts require true.
            if writable and 'ReadOnly' not in conf:
                conf = {**conf, 'ReadOnly': False}
            if conf != expected or actual['Type'] != m.kind or actual['RW'] is not writable:
                return False
            if actual['Name' if m.kind == 'volume' else 'Source'] != m.source:
                return False
        # No cross-role label/mount, no extra inherited provider or DB secret,
        # no privileged capabilities or mutable source, no shared PID/IPC.
        labels_expected = {k: v for k, v in labels.items() if v}
        actual_labels = cfg['Labels']
        protected = {
            'kaori.combined.owner-role',
            'kaori.combined.result-key-role',
            'kaori.combined.launch-nonce',
            'kaori.combined.decision-role',
            'kaori.combined.decision-nonce',
            'kaori.combined.publication-role',
            'kaori.combined.publication-nonce',
            'kaori.combined.lifecycle-role',
            'kaori.combined.lifecycle-nonce',
            'kaori.combined.registry-role',
            'kaori.combined.registry-nonce',
            'kaori.combined.archive-role',
            'kaori.combined.archive-nonce',
        }
        if archive_writer_mount is not None and (
            labels_expected.get('kaori.combined.archive-role') != 'writer'
            or not _digest(labels_expected.get('kaori.combined.archive-nonce'))
            or cfg['Cmd'][:4] != ['-B', '-m', 'scripts.devcontainer.combined_completed_review_archive_role', 'writer']
        ):
            return False
        if any(actual_labels.get(k) != v for k, v in labels_expected.items()) or any(
            actual_labels.get(k) for k in protected - set(labels_expected)
        ):
            return False
        if any(
            actual_labels.get(k)
            for k in ('com.docker.compose.project', 'com.docker.compose.service', 'com.docker.compose.version')
        ):
            return False
        network = args[args.index('--network') + 1]
        networks = row.get('NetworkSettings', {}).get('Networks', {})
        if (
            type(networks) is not dict
            or (networks and set(networks) != {network})
            or phase == 'running'
            and set(networks) != {network}
        ):
            return False
        live = phase == 'running'
        return (
            row['Id'] == identifier
            and row['Image'] == image
            and cfg['Image'] == image
            and state['Status'] == phase
            and state['Running'] is live
            and type(state['Pid']) is int
            and (state['Pid'] > 0 if live else state['Pid'] == 0)
            and not any(state.get(k) for k in ('Paused', 'Restarting', 'Dead'))
            and (phase == 'exited' or not state.get('OOMKilled'))
            and cfg['User'] == ('0:0' if publication_writer else '1000:1000')
            and cfg['Entrypoint'] == ['python']
            and cfg['Cmd'] == args[args.index(image) + 1 :]
            and cfg['WorkingDir'] == '/workspace/kaori'
            and cfg['Healthcheck']['Test'] == ['NONE']
            and cfg['OpenStdin'] is True
            and cfg['Tty'] is False
            and len(cfg['Env']) == len(env)
            and dict(x.split('=', 1) for x in cfg['Env']) == env
            and host['NetworkMode'] == network
            and host['PidMode'] == ''
            and host['IpcMode'] == 'none'
            and host['Privileged'] is False
            and host['ReadonlyRootfs'] is True
            and host['CapDrop'] == ['ALL']
            and (
                host['CapAdd'] in (['DAC_OVERRIDE'], ['CAP_DAC_OVERRIDE']) if publication_writer else not host['CapAdd']
            )
            and host['SecurityOpt'] == ['no-new-privileges:true']
            and host['RestartPolicy'] == {'Name': 'no', 'MaximumRetryCount': 0}
            and host['AutoRemove'] is False
            and host['PidsLimit'] == 64
            and host['LogConfig'] == {'Type': 'none', 'Config': {}}
            and host['Tmpfs'] in ({'/tmp': 'rw,nosuid,nodev,size=64m'}, {'/tmp': 'rw,nosuid,nodev,size=64m,mode=1777'})
            and not any(
                host.get(k)
                for k in (
                    'Binds',
                    'Devices',
                    'DeviceRequests',
                    'DeviceCgroupRules',
                    'PortBindings',
                    'VolumesFrom',
                    'GroupAdd',
                    'ExtraHosts',
                    'Links',
                    'PublishAllPorts',
                    'Init',
                    'Sysctls',
                    'UsernsMode',
                )
            )
        )
    except Exception:
        return False
