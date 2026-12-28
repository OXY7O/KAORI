"""Anonymous public OCI bundle acquisition and independent verifier qualification.

A public referrer is untrusted input: compare exact index/descriptor/subject and
content hashes, then independently verify Sigstore provenance/SBOM and Cosign
with the existing pinned tools. No gh login, host credential or Docker socket
is available in the verifier. This is a disposable source-only fixture.
"""

from __future__ import annotations

import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

PACKAGE = 'oxy7o/kaori-automation-worker'
BUNDLE = 'application/vnd.dev.sigstore.bundle.v0.3+json'
INDEX = 'application/vnd.oci.image.index.v1+json'
MANIFEST = 'application/vnd.oci.image.manifest.v1+json'
PREDICATES = {'https://slsa.dev/provenance/v1', 'https://spdx.dev/Document/v2.3'}
SELECTED = 'sha256:b79850ba3ca9516a14812f90178a13800321b96655a40e52a9a9834b255fea67'
MAX = 16 * 1024 * 1024


def require(value):
    if not value:
        raise ValueError('Disposable public bundle qualification refused')


class Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(urllib.parse.urlsplit(newurl).scheme == 'https')
        result = super().redirect_request(req, fp, code, msg, headers, newurl)
        if result is not None and urllib.parse.urlsplit(req.full_url).netloc != urllib.parse.urlsplit(newurl).netloc:
            result.remove_header('Authorization')
        return result


def collect(digest):
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', digest) is not None)
    opener = urllib.request.build_opener(Redirect())
    token_url = 'https://ghcr.io/token?' + urllib.parse.urlencode(
        {'service': 'ghcr.io', 'scope': 'repository:' + PACKAGE + ':pull'}
    )
    with opener.open(token_url, timeout=25) as response:
        token = json.loads(response.read(16385))['token']
    require(type(token) is str and 0 < len(token) < 16384)

    def get(path, limit, accept=None):
        headers = {'Authorization': 'Bearer ' + token}
        if accept:
            headers['Accept'] = accept
        req = urllib.request.Request('https://ghcr.io/v2/' + PACKAGE + '/' + path, headers=headers)
        with opener.open(req, timeout=30) as response:
            raw = response.read(limit + 1)
        require(0 < len(raw) <= limit)
        return raw

    try:
        index = json.loads(get('referrers/' + digest, 2 * 1024 * 1024, INDEX))
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        index = json.loads(get('manifests/' + digest.replace(':', '-'), 2 * 1024 * 1024, INDEX))
    require(index.get('schemaVersion') == 2 and index.get('mediaType') == INDEX)
    rows = index['manifests']
    require(type(rows) is list and 1 <= len(rows) <= 32)
    result = {}
    seen = set()
    for desc in rows:
        if desc.get('artifactType') != BUNDLE:
            continue
        ident, size = desc['digest'], desc['size']
        require(
            desc['mediaType'] == MANIFEST
            and re.fullmatch(r'sha256:[a-f0-9]{64}', ident) is not None
            and type(size) is int
            and 0 < size <= 65536
            and ident not in seen
        )
        seen.add(ident)
        raw = get('manifests/' + ident, size, MANIFEST)
        require(len(raw) == size and 'sha256:' + sha256(raw).hexdigest() == ident)
        manifest = json.loads(raw)
        require(
            manifest['schemaVersion'] == 2
            and manifest['mediaType'] == MANIFEST
            and manifest['artifactType'] == BUNDLE
            and manifest['subject']['digest'] == digest
            and len(manifest['layers']) == 1
        )
        layer = manifest['layers'][0]
        ident, size = layer['digest'], layer['size']
        require(
            layer['mediaType'] == BUNDLE
            and re.fullmatch(r'sha256:[a-f0-9]{64}', ident) is not None
            and type(size) is int
            and 0 < size <= MAX
        )
        raw = get('blobs/' + ident, size)
        require(len(raw) == size and 'sha256:' + sha256(raw).hexdigest() == ident)
        bundle = json.loads(raw)
        statement = json.loads(base64.b64decode(bundle['dsseEnvelope']['payload'], validate=True))
        predicate = statement.get('predicateType')
        if predicate not in PREDICATES:
            continue
        require(
            predicate not in result
            and statement.get('subject') == [{'name': 'ghcr.io/' + PACKAGE, 'digest': {'sha256': digest[7:]}}]
        )
        result[predicate] = bundle
    require(set(result) == PREDICATES)
    return result


def verifier():
    from concurrent.futures import ThreadPoolExecutor
    from datetime import UTC, datetime

    from scripts.devcontainer.worker_authority_observation import read_worker_release, selected_ee_release
    from scripts.devcontainer.worker_evidence_producer import _public_verification

    q = json.load(sys.stdin)
    require(set(q) == {'worker_bundles', 'ee_bundles'})
    worker, ee = read_worker_release(Path('/workspace/kaori')), selected_ee_release()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(_public_verification, worker, q['worker_bundles'])
        b = pool.submit(_public_verification, ee, q['ee_bundles'])
        for name, release, future in (('WORKER', worker, a), ('EE', ee, b)):
            value = future.result()
            require(
                value is not None
                and value.release == release
                and value.verified_at <= datetime.now(UTC) < value.expires_at
                and not value.delivery_authorized
                and not value.execution_authorized
            )
            print('ANONYMOUS_PUBLIC_' + name + '_SIGNATURE_PROVENANCE_SBOM=PASS', flush=True)


def host(image):
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', image) is not None)
    root = Path(__file__).resolve().parents[2]
    require(str(root).startswith('/tmp/kaori-combined-app-'))
    release = json.loads((root / '.devcontainer/automation-worker-release.json').read_text())
    worker = release['reference'].split('@')[-1]
    q = {'worker_bundles': collect(worker), 'ee_bundles': collect(SELECTED)}
    print('ANONYMOUS_PUBLIC_BUNDLES_DISCOVERED=PASS; worker=2; ee=2', flush=True)
    label = 'org.kaori.qa.temporary=public-registry-verifier-' + uuid4().hex[:16]
    from tests.integrations.combined_prepared_roles_native_4800 import checked, docker

    with tempfile.TemporaryDirectory(prefix='kaori-public-registry-qa-') as folder:
        path = Path(folder)
        shutil.copyfile(Path(shutil.which('gh') or '').resolve(strict=True), path / 'gh')
        require(
            sha256((path / 'gh').read_bytes()).hexdigest()
            == '2b97bfda7384af0f6015b4dbe90e5179e85d875e0f074d83b29a38c62ac11bba'
        )
        cosign = 'sha256:9e5c2f2edc34351160407ca3416c61855bdf9403c3c5936e0f0be7fc261611b8'
        cid = docker('create', '--pull', 'never', '--network', 'none', '--label', label, cosign)
        try:
            row = json.loads(docker('inspect', '--type', 'container', cid))[0]
            require(row['Id'] == cid and row['Image'] == cosign and row['State']['Status'] == 'created')
            checked(['docker', 'cp', cid + ':/ko-app/cosign', str(path / 'cosign')])
            require(
                sha256((path / 'cosign').read_bytes()).hexdigest()
                == 'a57926e24b07f02b5baf3be81f9a5988e9e45d8a1ca8ca500cdf56d10e69f887'
            )
        finally:
            row = json.loads(docker('inspect', '--type', 'container', cid))[0]
            require(
                row['Id'] == cid
                and row['State']['Status'] == 'created'
                and row['Config']['Labels']['org.kaori.qa.temporary'] == label.split('=')[1]
            )
            require(docker('rm', cid) == cid)
        path.chmod(0o755)
        for f in path.iterdir():
            f.chmod(0o555)
        command = [
            'docker',
            'run',
            '--rm',
            '--pull',
            'never',
            '--network',
            'bridge',
            '--label',
            label,
            '--read-only',
            '--user',
            '1000:1000',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges:true',
            '--log-driver',
            'none',
            '--tmpfs',
            '/tmp:rw,nosuid,nodev,size=128m,mode=1777',
            '--mount',
            f'type=bind,source={root},target=/workspace/kaori,readonly',
            '--mount',
            f'type=bind,source={path},target=/run/kaori/evidence-tools,readonly',
            '--workdir',
            '/workspace/kaori',
            '--entrypoint',
            'python',
            '-i',
            image,
            '-B',
            '-m',
            'tests.integrations.combined_public_registry_native_4800',
            'verifier',
        ]
        result = subprocess.run(
            command, input=json.dumps(q, separators=(',', ':')).encode(), capture_output=True, timeout=200
        )
        for line in result.stdout.decode().splitlines():
            if re.fullmatch(r'ANONYMOUS_PUBLIC_[A-Z_]+=PASS', line):
                print(line, flush=True)
        if result.returncode:
            for line in result.stderr.decode().splitlines():
                if re.fullmatch(r'FIXTURE_REFUSED_AT=[A-Za-z0-9_.:,<>-]+', line):
                    print(line, flush=True)
        require(
            result.returncode == 0
            and b'ANONYMOUS_PUBLIC_WORKER_SIGNATURE_PROVENANCE_SBOM=PASS' in result.stdout
            and b'ANONYMOUS_PUBLIC_EE_SIGNATURE_PROVENANCE_SBOM=PASS' in result.stdout
        )
    require(not docker('ps', '-aq', '--filter', 'label=' + label))
    print('ANONYMOUS_PUBLIC_REGISTRY_FIXTURE_CLEANUP=PASS', flush=True)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'host' and len(sys.argv) == 3:
            host(sys.argv[2])
        elif sys.argv[1] == 'verifier':
            verifier()
        else:
            raise ValueError()
    except Exception as exc:
        import traceback

        print(
            'FIXTURE_REFUSED_AT='
            + ','.join(f'{Path(f.filename).name}:{f.lineno}:{f.name}' for f in traceback.extract_tb(exc.__traceback__)),
            file=sys.stderr,
        )
        raise SystemExit(1) from None
