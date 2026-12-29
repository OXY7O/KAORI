"""Create-only metadata identity custody, separate from SSH proof identities."""

import fcntl
import os
import re

from scripts.devcontainer.managed_ssh_evidence_role_custody import _create, _dir, _identity
from scripts.devcontainer.managed_ssh_metadata_plan import MetadataPlan

SUBTREE = 'managed-ssh-metadata'


def _deny():
    return ValueError('Managed SSH metadata custody refused; preserve target.')


def prepare_metadata_root(project_directory):
    """Installer-only creation of one exact subtree, never other identities."""
    try:
        with _dir(project_directory) as project:
            if os.fstatvfs(project).f_flag & os.ST_RDONLY:
                raise _deny()
            try:
                os.mkdir(SUBTREE, mode=0o700, dir_fd=project)
                os.fsync(project)
            except FileExistsError:
                pass
            with _dir(SUBTREE, parent=project):
                pass
    except Exception:
        raise _deny() from None


def prepare_metadata_custody(project_directory, plan, *, allow_create=True):
    """Return public key only; unknown/partial state refuses, no key repair."""
    try:
        if (
            type(plan) is not MetadataPlan
            or type(allow_create) is not bool
            or not re.fullmatch(r'[a-f0-9]{64}', plan.fingerprint)
        ):
            raise _deny()
        with _dir(project_directory) as project, _dir(SUBTREE, parent=project) as roles:
            fcntl.flock(roles, fcntl.LOCK_EX if allow_create else fcntl.LOCK_SH)
            fresh = False
            if allow_create:
                if os.fstatvfs(roles).f_flag & os.ST_RDONLY:
                    raise _deny()
                try:
                    os.mkdir(plan.fingerprint, mode=0o700, dir_fd=roles)
                    os.fsync(roles)
                    fresh = True
                except FileExistsError:
                    pass
            with _dir(plan.fingerprint, parent=roles) as directory:
                if not fresh and set(os.listdir(directory)) != {'identity.pem'}:
                    raise _deny()
                return _create(directory) if fresh else _identity(directory)
    except Exception:
        raise _deny() from None
