"""Pinned action for a full-native clock capture only.

Installed by the already source-qualified worker into a private action path.
The independent owner returns only a boundary acknowledgement, never a time,
key, command, or credential. The existing pinned module remains unchanged.
"""

import json
import os
import re
import socket

from ansible.errors import AnsibleActionFail
from ansible.plugins.action import ActionBase


def _exchange(alias, phase):
    path = os.environ.get('KAORI_COMBINED_CLOCK_SOCKET')
    if not path or not re.fullmatch(r'kaori-[1-9][0-9]{0,18}', alias) or phase not in ('begin', 'end'):
        raise AnsibleActionFail('Independent clock capture unavailable')
    frame = json.dumps({'alias': alias, 'phase': phase}, sort_keys=True, separators=(',', ':')).encode('ascii') + b'\n'
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(4)
            peer.connect(path)
            peer.sendall(frame)
            with peer.makefile('rb') as reader:
                if reader.readline(4) != b'ok\n':
                    raise ValueError
    except Exception:
        raise AnsibleActionFail('Independent clock capture unavailable') from None


class ActionModule(ActionBase):
    TRANSFERS_FILES = False

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        if (
            self._task.action != 'kaori_technical_observations'
            or self._task.async_val != 0
            or not isinstance(task_vars, dict)
        ):
            raise AnsibleActionFail('Independent clock capture unavailable')
        alias = task_vars.get('inventory_hostname')
        if not isinstance(alias, str):
            raise AnsibleActionFail('Independent clock capture unavailable')
        _exchange(alias, 'begin')
        observed = self._execute_module(
            module_name='kaori_technical_observations',
            module_args=self._task.args,
            task_vars=task_vars,
            wrap_async=False,
        )
        if (
            not isinstance(observed, dict)
            or observed.get('failed')
            or observed.get('unreachable')
            or observed.get('skipped')
        ):
            raise AnsibleActionFail('Independent clock observation unavailable')
        _exchange(alias, 'end')
        result.update(observed)
        return result
