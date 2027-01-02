"""Publish the redacted owner review in one stable, root-owned public mailbox.

Only the protected portable owner uses this exact narrow local mount after
the current native prepare phase. The browser sees a read-only view. Atomic
replacement affects presentation only, never the immutable package journal
or the active selection. No signer, key, grant or execution is exposed.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
import subprocess
from hashlib import sha256

from scripts.devcontainer import combined_native_review_offer as offer
from scripts.devcontainer import combined_native_setup_host_job as host
from scripts.devcontainer import combined_native_setup_host_mounts as mounts
from scripts.devcontainer.combined_native_setup_launch import validate_native_setup_request
from scripts.devcontainer.fresh_native_custody_exchange import _time
from scripts.devcontainer.portable_docker import VOLUME, private_subpath


def _deny():
    return ValueError('Protected native owner review mailbox incomplete; preserve attempt')


def _identity(path, *, uid, mode):
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != uid
        or info.st_gid != uid
        or stat.S_IMODE(info.st_mode) != mode
    ):
        raise _deny()
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))


def _read(directory, name):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            return None
        with os.fdopen(child, 'rb') as file:
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != 0
                or info.st_gid != 0
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o444
                or not 0 < info.st_size <= offer.LIMIT
            ):
                raise _deny()
            raw = file.read(offer.LIMIT + 1)
            if len(raw) != info.st_size:
                raise _deny()
            return raw
    finally:
        os.close(fd)


# Only the exact stable public display file is replaced under the held
# lifecycle locks. A previous interrupted temporary file is never repaired.
_WRITE = """
import hashlib,json,os,stat,sys
from pathlib import Path
target,volume,subpath,previous,digest,nonce,name=sys.argv[1:]
assert name in ('review.json','status.json','key-review.json','key-review-staged.json','legacy-custody-selection.json','dns-policy-input.json','dns-policy-input-staged.json','full-artifact-review.json','full-artifact-review-staged.json')
rows=[r for line in Path('/proc/self/mountinfo').read_text(encoding='ascii').splitlines()
      if len(r:=line.split())>8 and (r[4]==target or r[4].startswith(target+'/'))]
assert len(rows)==1 and rows[0][4]==target and rows[0][3].endswith('/volumes/'+volume+'/_data/'+subpath)
assert 'rw' in rows[0][5].split(',') and 'ro' not in rows[0][5].split(',')
raw=sys.stdin.buffer.read(4097)
assert 0<len(raw)<=4096 and hashlib.sha256(raw).hexdigest()==digest
body=json.loads(raw)
assert json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode('ascii')==raw
schemas={'review.json':('kaori.automation.native_source_owner_review_offer.v1',),'status.json':('kaori.automation.combined_native_setup_status.v1',),'key-review.json':('kaori.automation.native_five_key_review_offer.v1','kaori.automation.native_five_key_review_offer.v2','kaori.automation.native_five_key_review_offer.v3'),'key-review-staged.json':('kaori.automation.native_five_key_review_offer.v1','kaori.automation.native_five_key_review_offer.v2','kaori.automation.native_five_key_review_offer.v3'),'legacy-custody-selection.json':('kaori.automation.existing_development_custody_selection.v1',),'dns-policy-input.json':('kaori.automation.native_dns_policy_input_offer.v1',),'dns-policy-input-staged.json':('kaori.automation.native_dns_policy_input_offer.v1',),'full-artifact-review.json':('kaori.automation.native_full_artifact_offer.v1',),'full-artifact-review-staged.json':('kaori.automation.native_full_artifact_offer.v1',)}
assert body['schema'] in schemas[name]
if name in ('key-review.json','key-review-staged.json','legacy-custody-selection.json'): assert body['provider_registration_authorized'] is False
assert all(body[k] is False for k in ('execution_authorized','mutation_authorized','full_preflight_verified'))
fd=os.open(target,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
    i=os.fstat(fd)
    assert os.geteuid()==0 and i.st_uid==i.st_gid==0 and stat.S_IMODE(i.st_mode)==0o755
    names=os.listdir(fd)
    assert set(names)<={'review.json','status.json','key-review.json','key-review-staged.json','legacy-custody-selection.json','dns-policy-input.json','dns-policy-input-staged.json','full-artifact-review.json','full-artifact-review-staged.json'}
    def current():
        try: child=os.open(name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW,dir_fd=fd)
        except FileNotFoundError: return '-'
        with os.fdopen(child,'rb') as f:
            info=os.fstat(f.fileno())
            assert stat.S_ISREG(info.st_mode) and info.st_uid==info.st_gid==0 and info.st_nlink==1
            assert stat.S_IMODE(info.st_mode)==0o444 and 0<info.st_size<=4096
            old=f.read(4097)
            assert len(old)==info.st_size
            return hashlib.sha256(old).hexdigest()
    assert current()==previous
    if previous!=digest:
        temp=name.split('.')[0]+'-'+nonce+'.pending'
        child=os.open(temp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444,dir_fd=fd)
        with os.fdopen(child,'wb') as file:
            file.write(raw); file.flush(); os.fsync(file.fileno())
        assert current()==previous
        os.replace(temp,name,src_dir_fd=fd,dst_dir_fd=fd)
        os.fsync(fd)
    assert current()==digest
finally:
    os.close(fd)
print('NATIVE_OWNER_REVIEW_MAILBOX=PASS')
"""


def _write_public(directory, scope, raw, name):
    if name not in (
        'review.json',
        'status.json',
        'key-review.json',
        'key-review-staged.json',
        'legacy-custody-selection.json',
        'dns-policy-input.json',
        'dns-policy-input-staged.json',
        'full-artifact-review.json',
        'full-artifact-review-staged.json',
    ):
        raise _deny()
    identity = _identity(directory, uid=0, mode=0o755)
    previous = _read(directory, name)
    digest = sha256(raw).hexdigest()
    subpath = private_subpath(scope['project'], offer.RELATIVE)
    mount = f'type=volume,source={VOLUME},volume-subpath={subpath},volume-nocopy,target={offer.WRITER}'
    command = [
        'docker',
        *mounts._job(root=True),
        '--interactive',
        '--mount',
        mount,
        scope['image'],
        '-B',
        '-c',
        _WRITE,
        offer.WRITER,
        VOLUME,
        subpath,
        '-' if previous is None else sha256(previous).hexdigest(),
        digest,
        secrets.token_hex(16),
        name,
    ]
    response = subprocess.run(command, input=raw, capture_output=True, check=False, timeout=45)
    if (
        response.returncode != 0
        or response.stdout.strip() != b'NATIVE_OWNER_REVIEW_MAILBOX=PASS'
        or (_identity(directory, uid=0, mode=0o755) != identity or _read(directory, name) != raw)
    ):
        raise _deny()
    return digest


def publish_current_review(request, result, *, checkout, ports, read_deployment, clock):
    """Recheck current public native preparation and deployment; publish one display offer."""
    try:
        validate_native_setup_request(request)
        if request['phase'] != 'prepare-package' or not callable(read_deployment):
            raise _deny()
        scope = request['scope']
        state = host._require_host_context(scope, checkout)
        base = state / 'combined-independent-witness'
        base_identity = _identity(base, uid=1000, mode=0o700)

        def current():
            host._locks(state)
            if (
                ports.read_scope() != scope
                or ports.read_catalog_fingerprint() != request['catalog_fingerprint']
                or ports.read_catalog_approval() != request['catalog_fingerprint']
                or not _time(request['issued_at']) <= clock() < _time(request['expires_at'])
                or _identity(base, uid=1000, mode=0o700) != base_identity
            ):
                raise _deny()
            return offer.qualify_deployment_context(read_deployment(), scope=scope, now=clock())

        deployment = current()
        raw = offer.build_review_offer(request, result, deployment, now=clock())
        directory = state / offer.RELATIVE
        if not os.path.lexists(directory):
            fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) != base_identity[:2] or current() != deployment:
                    raise _deny()
                os.mkdir(directory.name, mode=0o755, dir_fd=fd)
                child = os.open(directory.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    os.fchmod(child, 0o755)
                    os.fsync(child)
                finally:
                    os.close(child)
                os.fsync(fd)
            finally:
                os.close(fd)
            before = _identity(directory, uid=1000, mode=0o755)
            mounts._run(
                mounts.directory_claim_command(scope, 'owner-review-public', device=before[0], inode=before[1]),
                'NATIVE_PUBLIC_DIRECTORY=PASS',
            )
            if _identity(directory, uid=0, mode=0o755)[:2] != before[:2]:
                raise _deny()
        identity = _identity(directory, uid=0, mode=0o755)
        if current() != deployment or offer.build_review_offer(request, result, deployment, now=clock()) != raw:
            raise _deny()
        digest = _write_public(directory, scope, raw, offer.FILE)
        if (
            _identity(directory, uid=0, mode=0o755) != identity
            or _read(directory, offer.FILE) != raw
            or current() != deployment
            or host._require_host_context(scope, checkout) != state
        ):
            raise _deny()
        return digest
    except Exception:
        raise _deny() from None


def publish_current_setup_status(request, result, *, checkout, ports, clock):
    """Mirror only the independently selected immutable current status for UI refresh.

    The original active selection and immutable status remain authoritative for
    setup verification. The stable mailbox is only a redacted display copy,
    so source renewal does not require recreating the editor or signing out.
    """
    from scripts.devcontainer.portable_native_setup_display import native_setup_display_fragment

    try:
        validate_native_setup_request(request)
        if request['phase'] != 'publish-package':
            raise _deny()
        host.qualify_native_setup_result(dict(request, phase='read-installed-package', package_wire=None), result)
        scope = request['scope']
        state = host._require_host_context(scope, checkout)
        directory = state / offer.RELATIVE
        if not os.path.lexists(directory):
            return None  # Older protected caller has no UI mailbox installed.
        identity = _identity(directory, uid=0, mode=0o755)

        def current():
            host._locks(state)
            if (
                ports.read_scope() != scope
                or ports.read_catalog_fingerprint() != request['catalog_fingerprint']
                or ports.read_catalog_approval() != request['catalog_fingerprint']
                or ports.read_intent_approval() != request['intent_fingerprint']
                or ports.read_package_fingerprint() != request['package_fingerprint']
                or not _time(request['issued_at']) <= clock() < _time(request['expires_at'])
                or _identity(directory, uid=0, mode=0o755) != identity
            ):
                raise _deny()
            fragment = native_setup_display_fragment(
                state,
                project=scope['project'],
                cluster=scope['cluster'],
                source=scope['source'],
                image=scope['image'],
                now=clock(),
            )
            relative = 'combined-independent-witness/setup-status/' + request['intent_fingerprint']
            expected = {
                'type': 'volume',
                'source': 'kaori_portable_state',
                'target': '/run/kaori/combined-native-setup-status',
                'read_only': True,
                'volume': {'nocopy': True, 'subpath': private_subpath(scope['project'], relative)},
            }
            if fragment is None or fragment['services']['workspace']['volumes'] != [expected]:
                raise _deny()
            raw = _read(state / relative, 'status.json')
            data = json.loads(raw)
            if (
                data['scope'] != scope
                or data['intent_fingerprint'] != request['intent_fingerprint']
                or data['package_fingerprint'] != request['package_fingerprint']
                or (len(data['registered']), len(data['unavailable']))
                != (result['registered_count'], result['unavailable_count'])
                or any(data[k] is not False for k in offer.FLAGS)
            ):
                raise _deny()
            return raw

        raw = current()
        digest = _write_public(directory, scope, raw, 'status.json')
        if current() != raw or host._require_host_context(scope, checkout) != state:
            raise _deny()
        return digest
    except Exception:
        raise _deny() from None


def prepare_five_key_review_mailbox(*, scope, checkout, read_scope, clock, expires_at):
    """Prepare only the canonical public mailbox directory for editor mount.

    A subsequent ordinary editor refresh attaches its existing read-only
    projection. No key offer, approval, native credential or service action.
    """
    try:
        scope = dict(scope)
        state = host._require_host_context(scope, checkout)
        state_identity = _identity(state, uid=1000, mode=0o700)
        base = state / 'combined-independent-witness'
        directory = state / offer.RELATIVE

        def current_state():
            host._locks(state)
            if (
                read_scope() != scope
                or clock() >= expires_at
                or _identity(state, uid=1000, mode=0o700) != state_identity
                or host._require_host_context(scope, checkout) != state
            ):
                raise _deny()

        # Existing recovered installations may not have a combined witness
        # namespace yet. Prepare only its private empty parent under both
        # lifecycle locks; never adopt a symlink or repair an existing path.
        current_state()
        if not os.path.lexists(base):
            fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino, info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != state_identity:
                    raise _deny()
                current_state()
                os.mkdir(base.name, mode=0o700, dir_fd=fd)
                child = os.open(base.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    info = os.fstat(child)
                    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 1000 or info.st_gid != 1000:
                        raise _deny()
                    os.fchmod(child, 0o700)
                    os.fsync(child)
                finally:
                    os.close(child)
                os.fsync(fd)
            finally:
                os.close(fd)
        base_identity = _identity(base, uid=1000, mode=0o700)

        def current():
            current_state()
            if _identity(base, uid=1000, mode=0o700) != base_identity:
                raise _deny()

        current()
        if not os.path.lexists(directory):
            fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(fd)
                if (info.st_dev, info.st_ino) != base_identity[:2]:
                    raise _deny()
                current()
                os.mkdir(directory.name, mode=0o755, dir_fd=fd)
                child = os.open(directory.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    os.fchmod(child, 0o755)
                    os.fsync(child)
                finally:
                    os.close(child)
                os.fsync(fd)
            finally:
                os.close(fd)
            before = _identity(directory, uid=1000, mode=0o755)
            current()
            mounts._run(
                mounts.directory_claim_command(scope, 'owner-review-public', device=before[0], inode=before[1]),
                'NATIVE_PUBLIC_DIRECTORY=PASS',
            )
            if _identity(directory, uid=0, mode=0o755)[:2] != before[:2]:
                raise _deny()
        identity = _identity(directory, uid=0, mode=0o755)
        current()
        if _identity(directory, uid=0, mode=0o755) != identity:
            raise _deny()
        return {'state': 'mailbox_prepared', 'execution_authorized': False, 'mutation_authorized': False}
    except Exception:
        raise _deny() from None


def publish_five_key_review(
    intent_wire, *, checkout, read_current_context, clock, legacy_selection_wire=None, legacy_binding=None
):
    """Stock operator publishes exact redacted pre-key intent; no App/crypto imports."""
    from scripts.devcontainer import native_five_key_offer as key_offer

    try:
        if type(intent_wire) is not bytes or not 0 < len(intent_wire) <= 16384:
            raise _deny()
        data = json.loads(intent_wire)
        scope = data['scope']
        state = host._require_host_context(scope, checkout)
        base = state / 'combined-independent-witness'
        base_identity = _identity(base, uid=1000, mode=0o700)
        directory = state / offer.RELATIVE
        identity = _identity(directory, uid=0, mode=0o755)

        def current():
            host._locks(state)
            # One independently requalified intent + deployment at this
            # boundary. Adjacent getters must not repeat the entire native
            # read; the before/after-write checks below remain independent.
            observed_intent, observed_deployment = read_current_context()
            if (
                observed_intent != intent_wire
                or _identity(base, uid=1000, mode=0o700) != base_identity
                or _identity(directory, uid=0, mode=0o755) != identity
                or not key_offer.decision_open(data, now=clock())
            ):
                raise _deny()
            return offer.qualify_deployment_context(observed_deployment, scope=scope, now=clock())

        deployment = current()
        if (legacy_selection_wire is None) != (legacy_binding is None):
            raise _deny()
        raw = key_offer.build_key_offer_from_intent_wire(
            intent_wire, deployment, now=clock(), legacy_binding=legacy_binding
        )
        # Building the redacted canonical bytes above is pure. The full
        # native read immediately preceding it already qualifies this boundary.
        # Recheck local identity and time before staging; independently read
        # the whole cohort again after the staging write and before commit.
        host._locks(state)
        if (
            _identity(base, uid=1000, mode=0o700) != base_identity
            or _identity(directory, uid=0, mode=0o755) != identity
            or not key_offer.decision_open(data, now=clock())
            or key_offer.build_key_offer_from_intent_wire(
                intent_wire, deployment, now=clock(), legacy_binding=legacy_binding
            )
            != raw
        ):
            raise _deny()
        # A tentative publication is not the browser's current offer.
        # Requalify the source and staged bytes before the atomic display commit.
        # The canonical file remains the only App-readable offer authority.
        staged = 'key-review-staged.json'
        if legacy_selection_wire is not None:
            from scripts.devcontainer import native_existing_custody_selection as legacy

            legacy.qualify_wire(legacy_selection_wire, raw, now=clock())
        digest = _write_public(directory, scope, raw, staged)
        if _read(directory, staged) != raw or host._require_host_context(scope, checkout) != state:
            raise _deny()
        if legacy_selection_wire is not None:
            # Both staged files are tentative. Check local custody/time before
            # writing the companion selection; a single full native rederive
            # after both writes must cover the final canonical commit.
            host._locks(state)
            if (
                _identity(base, uid=1000, mode=0o700) != base_identity
                or _identity(directory, uid=0, mode=0o755) != identity
                or not key_offer.decision_open(data, now=clock())
                or _write_public(directory, scope, legacy_selection_wire, legacy.FILE)
                != sha256(legacy_selection_wire).hexdigest()
                or _read(directory, legacy.FILE) != legacy_selection_wire
            ):
                raise _deny()
        if (
            current() != deployment
            or _read(directory, staged) != raw
            or (legacy_selection_wire is not None and _read(directory, legacy.FILE) != legacy_selection_wire)
            or host._require_host_context(scope, checkout) != state
        ):
            raise _deny()
        if (
            not key_offer.decision_open(data, now=clock())
            or _write_public(directory, scope, raw, key_offer.FILE) != digest
            or _read(directory, key_offer.FILE) != raw
            or (legacy_selection_wire is not None and _read(directory, legacy.FILE) != legacy_selection_wire)
        ):
            raise _deny()
        return digest
    except Exception:
        raise _deny() from None


def publish_dns_policy_input_offer(raw, *, checkout, read_current_offer, clock):
    """Publish the exact independently requalified public DNS offer under the lifecycle locks."""
    from scripts.devcontainer import native_dns_policy_input_offer as dns

    try:
        data = dns.parse_input_offer(raw, now=clock())
        scope = data['scope']
        state = host._require_host_context(scope, checkout)
        base = state / 'combined-independent-witness'
        directory = state / offer.RELATIVE
        identities = (_identity(base, uid=1000, mode=0o700), _identity(directory, uid=0, mode=0o755))

        def current():
            host._locks(state)
            if (
                read_current_offer() != raw
                or dns.parse_input_offer(raw, now=clock()) != data
                or identities != (_identity(base, uid=1000, mode=0o700), _identity(directory, uid=0, mode=0o755))
                or host._require_host_context(scope, checkout) != state
            ):
                raise _deny()

        current()
        staged = 'dns-policy-input-staged.json'
        digest = sha256(raw).hexdigest()
        if _write_public(directory, scope, raw, staged) != digest or _read(directory, staged) != raw:
            raise _deny()
        current()
        if _write_public(directory, scope, raw, dns.FILE) != digest or _read(directory, dns.FILE) != raw:
            raise _deny()
        current()
        return digest
    except Exception:
        raise _deny() from None


def publish_full_artifact_offer(raw, *, checkout, read_current_offer, clock):
    """Only an exact independently requalified public artifact offer, no admission."""
    from scripts.devcontainer import native_full_artifact_admission as artifact

    try:
        data = artifact.parse_offer(raw, now=clock())
        scope = data['scope']
        state = host._require_host_context(scope, checkout)
        base = state / 'combined-independent-witness'
        directory = state / offer.RELATIVE
        identities = (_identity(base, uid=1000, mode=0o700), _identity(directory, uid=0, mode=0o755))

        def current():
            host._locks(state)
            status = _read(directory, 'status.json')
            if (
                read_current_offer() != raw
                or artifact.parse_offer(raw, now=clock()) != data
                or artifact.qualify_setup(status, now=clock())['scope'] != scope
                or sha256(status).hexdigest() != data['setup_fingerprint']
                or identities != (_identity(base, uid=1000, mode=0o700), _identity(directory, uid=0, mode=0o755))
                or host._require_host_context(scope, checkout) != state
            ):
                raise _deny()

        current()
        digest = sha256(raw).hexdigest()
        staged = 'full-artifact-review-staged.json'
        if _write_public(directory, scope, raw, staged) != digest or _read(directory, staged) != raw:
            raise _deny()
        current()
        if _write_public(directory, scope, raw, artifact.FILE) != digest or _read(directory, artifact.FILE) != raw:
            raise _deny()
        current()
        return digest
    except Exception:
        raise _deny() from None
