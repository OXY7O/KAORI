"""Fixed read-only owner role inspection via the existing local Docker socket.

No daemon mutation, discovery of ambient roles, credentials, or endpoint
input. The owner verifies the CLI context is the canonical local socket and
cross-qualifies the exact generation before using this faster readback.
Every hot-path check still reads all four role identities and their rows.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import stat
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlencode, urlsplit

_LABEL = 'kaori.combined.launch-nonce'
_SOCKET = '/var/run/docker.sock'
_MAX = 1024 * 1024


def _deny():
    return ValueError('Exact local owner role readback refused')


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _list_path(nonce):
    if not _digest(nonce):
        raise _deny()
    return '/containers/json?' + urlencode(
        {'all': '1', 'filters': json.dumps({'label': [_LABEL + '=' + nonce]}, separators=(',', ':'))}
    )


def _allowed_endpoint(endpoint):
    if type(endpoint) is not str:
        return False
    if re.fullmatch(r'/containers/[a-f0-9]{64}/json', endpoint):
        return True
    try:
        query = parse_qs(urlsplit(endpoint).query, strict_parsing=True)
        value = json.loads(query['filters'][0])['label'][0]
        return value.startswith(_LABEL + '=') and endpoint == _list_path(value.removeprefix(_LABEL + '='))
    except Exception:
        return False


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=2)
        self.path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.settimeout(self.timeout)
            sock.connect(self.path)
            self.sock = sock
        except Exception:
            sock.close()
            raise


def _get_json(path, version, endpoint):
    return _request_json(path, version, endpoint, allowed=_allowed_endpoint)


def _request_json(path, version, endpoint, *, allowed):
    if type(version) is not str or re.fullmatch(r'1\.[0-9]{2}', version) is None or not allowed(endpoint):
        raise _deny()
    connection = _UnixConnection(path)
    try:
        connection.request('GET', '/v' + version + endpoint, headers={'Accept': 'application/json'})
        response = connection.getresponse()
        if response.status != 200:
            raise _deny()
        raw = response.read(_MAX + 1)
        if not 0 < len(raw) <= _MAX:
            raise _deny()
        return json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError, RecursionError, UnicodeError):
        raise _deny() from None
    finally:
        connection.close()


def _snapshot(get, nonce, expected):
    if (
        not _digest(nonce)
        or type(expected) is not tuple
        or len(expected) != 4
        or not all(_digest(i) for i in expected)
        or len(set(expected)) != len(expected)
    ):
        raise _deny()
    try:
        listed = get(_list_path(nonce))
        if type(listed) is not list or len(listed) != len(expected):
            raise _deny()
        if any(type(row) is not dict or row['Labels'].get(_LABEL) != nonce for row in listed):
            raise _deny()
        if {row['Id'] for row in listed} != set(expected):
            raise _deny()
        # All four full-ID reads are independent. Narrow the observation
        # interval without dropping any role or reusing a prior snapshot.
        paths = tuple('/containers/' + identifier + '/json' for identifier in expected)
        rows = {}
        with ThreadPoolExecutor(max_workers=len(expected)) as pool:
            for identifier, row in zip(expected, pool.map(get, paths), strict=True):
                if type(row) is not dict or row['Id'] != identifier or row['Config']['Labels'].get(_LABEL) != nonce:
                    raise _deny()
                rows[identifier] = row
        return rows
    except (KeyError, TypeError, AttributeError, ValueError):
        raise _deny() from None


class _CanonicalSocketReadback:
    def __init__(self, docker):
        try:
            if (
                os.getenv('DOCKER_HOST') not in (None, '', 'unix://' + _SOCKET)
                or os.getenv('DOCKER_TLS_VERIFY') not in (None, '')
                or os.getenv('DOCKER_CERT_PATH') not in (None, '')
                or not stat.S_ISSOCK(os.stat(_SOCKET).st_mode)
            ):
                raise _deny()
            context = docker('context', 'show')
            if re.fullmatch(r'[a-zA-Z0-9_.-]{1,80}', context) is None:
                raise _deny()
            rows = json.loads(docker('context', 'inspect', context))
            if (
                type(rows) is not list
                or len(rows) != 1
                or rows[0]['Name'] != context
                or rows[0]['Endpoints']['docker']['Host'] != 'unix://' + _SOCKET
            ):
                raise _deny()
            version = docker('version', '--format', '{{.Server.APIVersion}}')
            if re.fullmatch(r'1\.[0-9]{2}', version) is None:
                raise _deny()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise _deny() from None
        self.version = version
        self.socket_identity = self._socket_identity()

    @staticmethod
    def _socket_identity():
        try:
            info = os.stat(_SOCKET)
            if not stat.S_ISSOCK(info.st_mode):
                raise _deny()
            return info.st_dev, info.st_ino
        except OSError:
            raise _deny() from None


class NativeRoleReadback(_CanonicalSocketReadback):
    def __init__(self, docker, nonce):
        if not _digest(nonce):
            raise _deny()
        super().__init__(docker)
        self.nonce = nonce

    def snapshot(self, expected):
        if self._socket_identity() != self.socket_identity:
            raise _deny()
        rows = _snapshot(lambda endpoint: _get_json(_SOCKET, self.version, endpoint), self.nonce, expected)
        if self._socket_identity() != self.socket_identity:
            raise _deny()
        return rows


class NativeWorkspaceReadback(_CanonicalSocketReadback):
    """Exactly one prequalified local workspace, not a daemon client.

    Cross-check the fixed local CLI endpoint and existing exact workspace,
    image and network identity. Every call performs a fresh bounded GET;
    only the immutable selectors are retained, never the responses.
    """

    _ENV = ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY', 'DOCKER_CERT_PATH', 'DOCKER_CONFIG')

    def __init__(self, docker, project, workspace, image):
        from scripts.devcontainer.portable_docker import PROJECT

        if (
            type(project) is not str
            or PROJECT.fullmatch(project) is None
            or not _digest(workspace)
            or type(image) is not str
            or re.fullmatch(r'sha256:[a-f0-9]{64}', image) is None
        ):
            raise _deny()
        super().__init__(docker)
        self.project, self.workspace, self.image = project, workspace, image
        self._env = tuple(os.getenv(name) for name in self._ENV)
        self._labels = {'com.docker.compose.project': project, 'com.docker.compose.service': 'workspace'}
        self.network_name = project + '_default'
        try:
            rows = json.loads(docker('network', 'inspect', self.network_name))
            if type(rows) is not list or len(rows) != 1 or not _digest(rows[0]['Id']):
                raise _deny()
            self.network_id = rows[0]['Id']
            if not self._qualified_network(rows[0]):
                raise _deny()
        except (KeyError, TypeError, ValueError, AttributeError):
            raise _deny() from None
        self._membership_endpoint = '/containers/json?' + urlencode(
            {
                'all': '0',
                'filters': json.dumps(
                    {'label': [key + '=' + value for key, value in self._labels.items()]}, separators=(',', ':')
                ),
            }
        )
        self._workspace_endpoint = '/containers/' + workspace + '/json'
        self._network_endpoint = '/networks/' + self.network_id
        self._allowed = frozenset((self._membership_endpoint, self._workspace_endpoint, self._network_endpoint))
        if self.workspace_id() != workspace or self.workspace_image() != image or not self.network_current():
            raise _deny()

    def _current_endpoint(self):
        return (
            self._socket_identity() == self.socket_identity
            and tuple(os.getenv(name) for name in self._ENV) == self._env
        )

    def _read(self, endpoint):
        if type(endpoint) is not str or endpoint not in self._allowed or not self._current_endpoint():
            raise _deny()
        value = _request_json(_SOCKET, self.version, endpoint, allowed=self._allowed.__contains__)
        if not self._current_endpoint():
            raise _deny()
        return value

    def _matches_labels(self, row):
        return all(row.get(key) == value for key, value in self._labels.items())

    def _qualified_network(self, row):
        return (
            type(row) is dict
            and row['Id'] == self.network_id
            and row['Name'] == self.network_name
            and row['Labels'].get('com.docker.compose.project') == self.project
            and row['Driver'] == 'bridge'
            and row['Scope'] == 'local'
        )

    def workspace_id(self):
        try:
            rows = self._read(self._membership_endpoint)
            if (
                type(rows) is not list
                or len(rows) != 1
                or rows[0]['Id'] != self.workspace
                or rows[0]['State'] != 'running'
                or not self._matches_labels(rows[0]['Labels'])
            ):
                raise _deny()
            return self.workspace
        except (KeyError, TypeError, ValueError, AttributeError):
            raise _deny() from None

    def workspace_image(self):
        try:
            row = self._read(self._workspace_endpoint)
            if (
                type(row) is not dict
                or row['Id'] != self.workspace
                or row['Image'] != self.image
                or row['State']['Running'] is not True
                or not self._matches_labels(row['Config']['Labels'])
                or row['NetworkSettings']['Networks'][self.network_name]['NetworkID'] != self.network_id
            ):
                raise _deny()
            return self.image
        except (KeyError, TypeError, ValueError, AttributeError):
            raise _deny() from None

    def network_current(self):
        try:
            if not self._qualified_network(self._read(self._network_endpoint)):
                raise _deny()
            return True
        except (KeyError, TypeError, ValueError, AttributeError):
            raise _deny() from None
