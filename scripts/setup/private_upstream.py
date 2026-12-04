"""Read-only private Web upstream handoff, not public reachability evidence."""
import ipaddress
import json
import os
import re
import subprocess
import sys

PORT = 5000


def observe(target: str) -> dict:
    if not re.fullmatch(r'kaori-app-uat-[a-z0-9]+(?:-[a-z0-9]+)*', target) or len(target) > 48:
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
            ['docker', '--host', 'unix:///var/run/docker.sock', 'inspect', '--type', 'container',
             '--format', template, target + '-web-1'],
            env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, timeout=5,
        )
        running, project, service, network = (json.loads(line) for line in raw.splitlines())
        if running is True and project == target and service == 'web' and isinstance(network, dict):
            ip = ipaddress.IPv4Address(network.get('IPAddress', ''))
            if not (ip.is_unspecified or ip.is_loopback or ip.is_multicast or ip.is_link_local):
                result['ip'] = str(ip)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        pass
    return result


def main() -> None:
    args = sys.argv[1:]
    if len(args) not in (1, 2, 3) or (len(args) == 2 and args[1] != '--json') or (len(args) == 3 and args[1] != '--hostname'):
        raise SystemExit('Usage: private_upstream.py TARGET [--json | --hostname HOST]')
    upstream = observe(args[0])
    if len(args) == 2:
        print(json.dumps(upstream))
        return
    hostname = args[2] if len(args) == 3 else ''
    if (hostname and not hostname.endswith('.invalid') and len(hostname) <= 253
            and '.' in hostname and not re.fullmatch(r'[0-9.]+', hostname)
            and all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part) for part in hostname.split('.'))):
        print(f'Open KAORI: https://{hostname}/')
        print('  Configured address; DNS, HTTPS ingress and first login are not verified.')
    else:
        print('Application access: HTTPS ingress not configured. No browser URL is available.')
    print('Reverse proxy upstream (not a browser address)')
    print('  IP address: ' + (upstream['ip'] or 'Unavailable; inspect the application network.'))
    print(f"  Port: {upstream['port']}")
    if os.environ.get('KAORI_TECHNICAL_OUTPUT') == '1':
        print('  Network: ' + upstream['network'])
    print('  Use web:5000 on the same network; container IP may change.')
    print('  Configure DNS, reverse proxy and trusted HTTPS before first login. Localhost:5000 is not published.')


if __name__ == '__main__':
    main()
