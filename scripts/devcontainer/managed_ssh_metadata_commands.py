"""Protected metadata-only job rendering; no runtime invocation."""

from scripts.devcontainer.managed_ssh_evidence_commands import ManagedSSHCommands

TARGET = '/run/kaori/managed-ssh-metadata-install'
KEY = '/run/kaori/managed-ssh-metadata-role/identity.pem'
VOLUME = 'kaori-dev-native-portable-state-v1'


def _deny():
    return ValueError('Managed SSH metadata job command refused; preserve target.')


def metadata_command(base, operation):
    try:
        if type(base) is not ManagedSSHCommands or operation not in (
            'root',
            'prepare',
            'prepare-reuse',
            'health',
            'collect',
        ):
            raise _deny()
        base._qualify()
        key = base._state(f'managed-ssh-metadata/{base.fingerprint}/identity.pem', KEY)
        if operation == 'collect':
            return base._base() + [
                '--mount',
                key,
                '--env',
                'KAORI_MANAGED_SSH_METADATA_JOB=1',
                base.image,
                '-B',
                '-m',
                'scripts.devcontainer.managed_ssh_metadata_job',
                'collect',
            ]
        args = [
            'run',
            '--rm',
            '-i',
            '--pull',
            'never',
            '--user',
            '1000:1000',
            '--network',
            'none',
            '--read-only',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--label',
            'com.docker.compose.service=managed-ssh-metadata-installer-isolated',
            '--tmpfs',
            '/tmp:rw,noexec,nosuid,nodev,size=32m',
        ]
        if operation == 'root':
            args += [
                '--mount',
                f'type=volume,source={VOLUME},volume-nocopy,volume-subpath={base.project},target={TARGET}',
            ]
        elif operation in ('prepare', 'prepare-reuse'):
            args += [
                '--tmpfs',
                f'{TARGET}:rw,noexec,nosuid,nodev,mode=0700,uid=1000,gid=1000',
                '--mount',
                f'type=volume,source={VOLUME},volume-nocopy,volume-subpath={base.project}/managed-ssh-metadata,target={TARGET}/managed-ssh-metadata'
                + (',readonly' if operation == 'prepare-reuse' else ''),
                '--mount',
                f'type=volume,source={base.project}-issuer-authority,target=/run/kaori/issuer-authority,volume-nocopy,readonly',
                '--mount',
                f'type=bind,source={base.receipt},target=/run/kaori/ssh-evidence/{base.receipt.name},readonly',
            ]
        else:
            args += ['--mount', key]
        return args + [
            '--workdir',
            '/workspace/kaori',
            '--env',
            'APP_ENV=development',
            '--env',
            'PYTHONDONTWRITEBYTECODE=1',
            '--env',
            'FLASK_SKIP_DOTENV=1',
            '--env',
            'KAORI_MANAGED_SSH_METADATA_JOB=1',
            '--entrypoint',
            'python',
            base.image,
            '-B',
            '-m',
            'scripts.devcontainer.managed_ssh_metadata_job',
            operation,
        ]
    except Exception:
        raise _deny() from None
