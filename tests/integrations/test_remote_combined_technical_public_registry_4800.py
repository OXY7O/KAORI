"""Public OCI referrers are discovery only; exact bytes must bind to the pin."""

import base64
import hashlib
import json
import urllib.error

import pytest

from scripts.devcontainer import worker_public_registry_bundles as subject

DIGEST = 'sha256:' + '1' * 64
PACKAGE = 'ghcr.io/oxy7o/kaori-automation-worker'
BUNDLE = 'application/vnd.dev.sigstore.bundle.v0.3+json'
INDEX = 'application/vnd.oci.image.index.v1+json'
MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
PROVENANCE = 'https://slsa.dev/provenance/v1'
SBOM = 'https://spdx.dev/Document/v2.3'


def raw(value):
    return json.dumps(value, separators=(',', ':')).encode()


def descriptor(data, media_type, **extra):
    return {'mediaType': media_type, 'size': len(data), 'digest': 'sha256:' + hashlib.sha256(data).hexdigest(), **extra}


def registry(*, predicates=(PROVENANCE, SBOM), subject_digest=DIGEST, failure=None, fallback=False):
    rows, data, calls = [], {}, []
    for predicate in predicates:
        statement = {
            'predicateType': predicate,
            'subject': [{'name': PACKAGE, 'digest': {'sha256': subject_digest[7:]}}],
        }
        bundle = raw({'dsseEnvelope': {'payload': base64.b64encode(raw(statement)).decode()}})
        layer = descriptor(bundle, BUNDLE)
        data['blobs/' + layer['digest']] = bundle
        manifest = raw(
            {
                'schemaVersion': 2,
                'mediaType': MANIFEST,
                'artifactType': BUNDLE,
                'subject': {'digest': DIGEST},
                'layers': [layer],
            }
        )
        desc = descriptor(manifest, MANIFEST, artifactType=BUNDLE)
        data['manifests/' + desc['digest']] = manifest
        rows.append(desc)
    index = raw({'schemaVersion': 2, 'mediaType': INDEX, 'manifests': rows})
    data['referrers/' + DIGEST] = index
    data['manifests/' + DIGEST.replace(':', '-')] = index

    def get(path, limit, accept=None):
        calls.append(path)
        if path.startswith('referrers/') and (failure or fallback):
            raise urllib.error.HTTPError('https://ghcr.io/', failure or 404, '', None, None)
        value = data[path]
        assert len(value) <= limit
        return value

    return get, data, calls


def test_exact_anonymous_pair_and_404_fallback():
    for fallback in (False, True):
        get, _, calls = registry(fallback=fallback)
        evidence = subject._collect(DIGEST, get)
        assert set(evidence) == {PROVENANCE, SBOM}
        assert ('manifests/' + DIGEST.replace(':', '-')) in calls if fallback else len(calls) == 5


@pytest.mark.parametrize('code', [401, 403, 429, 500])
def test_no_fallback_on_non_missing_referrers(code):
    get, _, calls = registry(failure=code)
    with pytest.raises(urllib.error.HTTPError):
        subject._collect(DIGEST, get)
    assert calls == ['referrers/' + DIGEST]


@pytest.mark.parametrize('case', ['missing', 'duplicate', 'wrong-subject', 'manifest-hash', 'blob-hash', 'oversize'])
def test_ambiguous_or_unbound_discovery_refuses(case):
    get, data, _ = registry(
        predicates=(PROVENANCE,)
        if case == 'missing'
        else (PROVENANCE, PROVENANCE, SBOM)
        if case == 'duplicate'
        else (PROVENANCE, SBOM),
        subject_digest='sha256:' + '2' * 64 if case == 'wrong-subject' else DIGEST,
    )
    if case in ('manifest-hash', 'blob-hash'):
        prefix = 'manifests/sha256:' if case == 'manifest-hash' else 'blobs/'
        key = next(k for k in data if k.startswith(prefix))
        data[key] = bytes([data[key][0] ^ 1]) + data[key][1:]
    if case == 'oversize':
        index = json.loads(data['referrers/' + DIGEST])
        index['manifests'][0]['size'] = 65537
        data['referrers/' + DIGEST] = raw(index)
    with pytest.raises(ValueError):
        subject._collect(DIGEST, get)


def test_invalid_pin_is_refused_before_any_network():
    get, _, calls = registry()
    with pytest.raises(ValueError):
        subject._collect('latest', get)
    assert not calls
