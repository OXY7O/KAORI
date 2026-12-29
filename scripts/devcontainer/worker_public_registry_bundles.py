"""Discover exact public OCI attestation bundles without a user login.

Discovery is not qualification. The caller must independently verify both
bundles, the manifest/config and the Cosign signature with the pinned verifier.
Only the fixed public KAORI worker package and digest references are permitted.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from hashlib import sha256

_PACKAGE = 'oxy7o/kaori-automation-worker'
_BUNDLE = 'application/vnd.dev.sigstore.bundle.v0.3+json'
_INDEX = 'application/vnd.oci.image.index.v1+json'
_MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
_PREDICATES = {'https://slsa.dev/provenance/v1', 'https://spdx.dev/Document/v2.3'}
_MAX_BUNDLE = 16 * 1024 * 1024
_MAX_INDEX = 2 * 1024 * 1024


def _require(value):
    if not value:
        raise ValueError('Public registry bundle discovery refused')


def _digest(value):
    return type(value) is str and re.fullmatch(r'sha256:[a-f0-9]{64}', value) is not None


def _object(raw, maximum):
    _require(type(raw) is bytes and 0 < len(raw) <= maximum)

    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result)
            result[key] = value
        return result

    result = json.loads(raw, object_pairs_hook=pairs)
    _require(type(result) is dict)
    return result


def _descriptor(value, mime, maximum):
    _require(type(value) is dict and value.get('mediaType') == mime)
    digest, size = value.get('digest'), value.get('size')
    _require(_digest(digest) and type(size) is int and 0 < size <= maximum)
    return digest, size


def _bound_object(get, path, ident, size, accept=None):
    raw = get(path + ident, size, accept)
    _require(type(raw) is bytes and len(raw) == size and 'sha256:' + sha256(raw).hexdigest() == ident)
    return _object(raw, size)


def _collect(digest, get):
    _require(_digest(digest))
    try:
        raw = get('referrers/' + digest, _MAX_INDEX, _INDEX)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        raw = get('manifests/' + digest.replace(':', '-'), _MAX_INDEX, _INDEX)
    index = _object(raw, _MAX_INDEX)
    _require(index.get('schemaVersion') == 2 and index.get('mediaType') == _INDEX)
    rows = index.get('manifests')
    _require(type(rows) is list and 1 <= len(rows) <= 32)
    result, seen = {}, set()
    for desc in rows:
        _require(type(desc) is dict)
        if desc.get('artifactType') != _BUNDLE:
            continue
        ident, size = _descriptor(desc, _MANIFEST, 65536)
        _require(ident not in seen)
        seen.add(ident)
        manifest = _bound_object(get, 'manifests/', ident, size, _MANIFEST)
        source, layers = manifest.get('subject'), manifest.get('layers')
        _require(
            manifest.get('schemaVersion') == 2
            and manifest.get('mediaType') == _MANIFEST
            and manifest.get('artifactType') == _BUNDLE
            and type(source) is dict
            and source.get('digest') == digest
            and type(layers) is list
            and len(layers) == 1
        )
        ident, size = _descriptor(layers[0], _BUNDLE, _MAX_BUNDLE)
        bundle = _bound_object(get, 'blobs/', ident, size)
        envelope = bundle.get('dsseEnvelope')
        _require(type(envelope) is dict and type(envelope.get('payload')) is str)
        statement = _object(base64.b64decode(envelope['payload'], validate=True), _MAX_BUNDLE)
        predicate = statement.get('predicateType')
        _require(type(predicate) is str)
        if predicate not in _PREDICATES:
            continue
        _require(
            predicate not in result
            and statement.get('subject') == [{'name': 'ghcr.io/' + _PACKAGE, 'digest': {'sha256': digest[7:]}}]
        )
        result[predicate] = bundle
    _require(set(result) == _PREDICATES)
    return result


def collect_public_bundles(digest):
    """Read anonymous public referrers. Never consult local auth configuration."""
    from scripts.devcontainer.worker_evidence_producer import _PublicRedirect

    _require(_digest(digest))
    opener = urllib.request.build_opener(_PublicRedirect())
    token_url = 'https://ghcr.io/token?' + urllib.parse.urlencode(
        {'service': 'ghcr.io', 'scope': 'repository:' + _PACKAGE + ':pull'}
    )
    with opener.open(token_url, timeout=25) as response:
        token = _object(response.read(16385), 16384).get('token')
    _require(type(token) is str and 0 < len(token) < 16384 and token.isascii() and token.isprintable())

    def get(path, limit, accept=None):
        headers = {'Authorization': 'Bearer ' + token}
        if accept:
            headers['Accept'] = accept
        request = urllib.request.Request('https://ghcr.io/v2/' + _PACKAGE + '/' + path, headers=headers)
        with opener.open(request, timeout=30) as response:
            raw = response.read(limit + 1)
        _require(0 < len(raw) <= limit)
        return raw

    return _collect(digest, get)
