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
    if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] != '--json'):
        raise SystemExit('Usage: private_upstream.py TARGET [--json]')
    upstream = observe(sys.argv[1])
    if len(sys.argv) == 3:
        print(json.dumps(upstream))
        return
    print('Private application upstream (Docker network only)')
    print('  IP address: ' + (upstream['ip'] or 'Unavailable; inspect the application network.'))
    print(f"  Port: {upstream['port']}")
    if os.environ.get('KAORI_TECHNICAL_OUTPUT') == '1':
        print('  Network: ' + upstream['network'])
    print('  IP may change; use the web service name for a proxy on the same network.')
    print('  DNS, external ingress and public TLS are managed by your infrastructure administrator.')
    print('  Browser access and first login require separate verification.')


if __name__ == '__main__':
    main()
