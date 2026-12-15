"""Test the exact isolated lab's Kubernetes API checks; no Kubernetes credentials."""

import copy
import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

WORKFLOW = Path('.github/workflows/kubespray-real-offline-apply-qa.yml')


def verify(tag, specimen, *, expected):
    script = WORKFLOW.read_text(encoding='utf-8')
    matches = re.findall(r"(?m)^ *python3 - .*<<'" + tag + r"'[^\n]*\n(.*?)^          " + tag + r"$", script, re.M | re.S)
    assert len(matches) == 1, tag
    code = '\n'.join(line[10:] if line.startswith(' ' * 10) else line for line in matches[0].splitlines())
    with TemporaryDirectory() as scratch:
        path = Path(scratch) / 'receipt.json'
        path.write_text(json.dumps(specimen), encoding='utf-8')
        result = subprocess.run([sys.executable, '-c', code, str(path)], capture_output=True, check=False, timeout=5)
        if expected:
            assert result.returncode == 0, result.stderr.decode()
        else:
            assert result.returncode != 0
            assert b'AssertionError' in result.stderr or b'KeyError' in result.stderr


def nodes():
    return {
        'items': [
            {
                'metadata': {
                    'name': f'lab-{i}',
                    'labels': {'node-role.kubernetes.io/control-plane': ''} if i == 1 else {},
                },
                'status': {
                    'conditions': [{'type': 'Ready', 'status': 'True'}],
                    'addresses': [{'type': 'InternalIP', 'address': f'172.31.251.{10 + i}'}],
                    'nodeInfo': {'kubeletVersion': 'v1.36.4'},
                },
            }
            for i in (1, 2, 3)
        ]
    }


def dns():
    return {
        'metadata': {'generation': 7},
        'spec': {'replicas': 2},
        'status': {'observedGeneration': 7, 'updatedReplicas': 2, 'readyReplicas': 2, 'availableReplicas': 2},
    }


def main():
    verify('NODE_CHECK', nodes(), expected=True)
    for case in ('missing', 'extra', 'duplicate', 'not_ready', 'wrong_ip', 'wrong_role', 'wrong_version'):
        specimen = nodes()
        rows = specimen['items']
        if case == 'missing':
            rows.pop()
        elif case == 'extra':
            rows.append(copy.deepcopy(rows[0]))
            rows[-1]['metadata']['name'] = 'lab-4'
        elif case == 'duplicate':
            rows[-1]['metadata']['name'] = 'lab-1'
        elif case == 'not_ready':
            rows[-1]['status']['conditions'][0]['status'] = 'False'
        elif case == 'wrong_ip':
            rows[-1]['status']['addresses'][0]['address'] = '172.31.251.99'
        elif case == 'wrong_role':
            rows[-1]['metadata']['labels']['node-role.kubernetes.io/control-plane'] = ''
        else:
            rows[-1]['status']['nodeInfo']['kubeletVersion'] = 'v1.36.3'
        verify('NODE_CHECK', specimen, expected=False)
    verify('DNS_CHECK', dns(), expected=True)
    for key in ('observedGeneration', 'updatedReplicas', 'readyReplicas', 'availableReplicas'):
        specimen = dns()
        specimen['status'][key] -= 1
        verify('DNS_CHECK', specimen, expected=False)
    print('exact-api-receipt-contract-qualified positive=2 negative=11')


if __name__ == '__main__':
    main()
