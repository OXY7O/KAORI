"""Read-only private Web upstream handoff, not public reachability evidence."""

import ipaddress
import json
import os
import re
import ssl
import stat
import subprocess
import sys
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

PORT = 5000


def observe(target: str) -> dict:
    if (
        target != 'kaori-app-cloud'
        and not re.fullmatch(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*', target)
    ) or len(target) > 48:
        raise ValueError('Invalid isolated application target.')
    result = {'ip': '', 'port': PORT, 'network': target}
    template = (
        '{{json .State.Running}}\n'
        '{{json (index .Config.Labels "com.docker.compose.project")}}\n'
        '{{json (index .Config.Labels "com.docker.compose.service")}}\n'
        '{{json (index .NetworkSettings.Networks "' + target + '")}}'
    )
    env = dict(os.environ)
    for key in ('DOCKER_CONTEXT', 'DOCKER_HOST', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH'):
        env.pop(key, None)
    try:
        raw = subprocess.check_output(
            [
                'docker',
                '--host',
                'unix:///var/run/docker.sock',
                'inspect',
                '--type',
                'container',
                '--format',
                template,
                target + '-web-1',
            ],
            env=env,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
        running, project, service, network = (json.loads(line) for line in raw.splitlines())
        if running is True and project == target and service == 'web' and isinstance(network, dict):
            ip = ipaddress.IPv4Address(network.get('IPAddress', ''))
            if not (ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local):
                result['ip'] = str(ip)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        pass
    return result


def local_access(target: str, port: str) -> dict:
    if (
        not re.fullmatch(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*', target)
        or len(target) > 48
        or not re.fullmatch(r'[1-9][0-9]{3,4}', port)
        or not 1024 <= int(port) <= 65535
    ):
        raise ValueError('Invalid local access identity.')
    ca = Path('/opt/kaori/targets') / target / 'local-ca.crt'
    result = {'ready': False, 'ca_path': '', 'fingerprint': ''}
    connection = None
    try:
        info = ca.lstat()
        if (
            ca.resolve() != ca
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or info.st_nlink != 1
            or not 0 < info.st_size <= 16384
            or any(parent.stat().st_uid != 0 or parent.stat().st_mode & 0o022 for parent in ca.parents)
        ):
            return result
        pem = ca.read_text(encoding='ascii')
        result.update(ca_path=str(ca), fingerprint=sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest())
        context = ssl.create_default_context(cafile=str(ca))
        connection = HTTPSConnection('127.0.0.1', int(port), context=context, timeout=3)
        connection.request('GET', '/health/ready', headers={'Host': f'localhost:{port}'})
        response = connection.getresponse()
        if response.status == 200:
            data = json.loads(response.read(4096))
            result['ready'] = (
                isinstance(data, dict)
                and data.get('status') == 'ready'
                and data.get('database') == 'ok'
                and data.get('redis') == 'ok'
            )
    except (OSError, ValueError, HTTPException):
        pass
    finally:
        if connection is not None:
            connection.close()
    return result


def main() -> None:
    args = sys.argv[1:]
    if len(args) == 3 and args[1] in ('--local-port', '--local-json'):
        result = local_access(args[0], args[2])
        if args[1] == '--local-json':
            print(json.dumps(result))
        elif result['ready']:
            print(f'Open KAORI: https://localhost:{args[2]}/')
            print('  Local HTTPS readiness verified. Trust this instance CA in your browser/OS before first login.')
            print(f'  Public CA: {result["ca_path"]}')
            print(f'  SHA-256: {result["fingerprint"]}')
        else:
            print('Local application access not verified. Preserve the instance and inspect the loopback port and TLS.')
        return
    if (
        len(args) not in (1, 2, 3)
        or (len(args) == 2 and args[1] != '--json')
        or (len(args) == 3 and args[1] != '--hostname')
    ):
        raise SystemExit(
            'Usage: private_upstream.py TARGET [--json | --hostname HOST | --local-port PORT | --local-json PORT]'
        )
    upstream = observe(args[0])
    if len(args) == 2:
        print(json.dumps(upstream))
        return
    hostname = args[2] if len(args) == 3 else ''
    if (
        hostname
        and not hostname.endswith('.invalid')
        and len(hostname) <= 253
        and '.' in hostname
        and not re.fullmatch(r'[0-9.]+', hostname)
        and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in hostname.split('.'))
    ):
        print(f'Open KAORI: https://{hostname}/')
        print('  Configured address; DNS, HTTPS ingress and first login are not verified.')
    else:
        print('Application access: HTTPS ingress not configured. No browser URL is available.')
    print('Reverse proxy upstream (not a browser address)')
    print('  IP address: ' + (upstream['ip'] or 'Unavailable; inspect the application network.'))
    print(f'  Port: {upstream["port"]}')
    if os.environ.get('KAORI_TECHNICAL_OUTPUT') == '1':
        print('  Network: ' + upstream['network'])
    print('  Use web:5000 on the same network; container IP may change.')
    print('  Configure DNS, reverse proxy and trusted HTTPS before first login. Localhost:5000 is not published.')


if __name__ == '__main__':
    main()
