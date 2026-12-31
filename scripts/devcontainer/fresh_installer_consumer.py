"""Native-side consumer for the protected fresh wizard, not an activation entrypoint.

The caller must supply independent live phase admission, authenticated host
proof validation and the exact public request announcement. The native caller
retains initialization and root retirement authority; this module issues neither.
No retry or terminal fallback is available once this consumer is selected.
"""
from __future__ import annotations

import base64
import os
import re
import subprocess
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from scripts.devcontainer import fresh_installer_native_input as native
from scripts.devcontainer import fresh_lifecycle_decision_delivery as delivery
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_preinit_decision as preinit
from scripts.devcontainer.fresh_installer_credential_sequence import CredentialSequence
from scripts.devcontainer.portable_docker import PARENT

_ROOT = Path(__file__).resolve().parents[2]
PENDING = 'fresh-credential-consumer.pending'
SESSION = 'fresh-credential-consumer.session'
CLUSTER_BINDING = 'fresh-credential-consumer.cluster.json'
_PHASES = ('initial-custody','administrator','recovery-enrollment','pre-retirement-proof','post-retirement-proof')



def _deny():
    return ValueError('Protected native installer consumer refused; preserve target and independent custody.')


def _wipe(value):
    if type(value) is bytearray:
        value[:] = b'\0' * len(value)


@dataclass(frozen=True,slots=True)
class ClusterObservation:
    binding: preinit.PreInitBinding
    cluster_id: str
    initialized: bool
    sealed: bool


class NativeCredentialConsumer:
    def __init__(self, folder, project, source, session_nonce, cluster, *, preinit_binding, state, verify_server, qualify, announce, confirm_done, encrypted_prefix=None, qualify_prefix=None, announcement_directory=None):
        if (
            not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}', project)
            or not re.fullmatch(r'[a-f0-9]{40}', source)
            or not re.fullmatch(r'[a-f0-9]{32}', session_nonce)
            or cluster is not None
            or not preinit._valid(preinit_binding)
            or (preinit_binding.project,preinit_binding.source)!=(project,source)
            or not all(callable(callback) for callback in (verify_server, qualify, announce, confirm_done))
        ):
            raise _deny()
        self._folder = Path(folder)
        self._state = Path(state)
        expected = PARENT / project
        if (
            self._state != expected or self._state.resolve(strict=True) != expected
            or expected == self._folder.resolve(strict=True)
        ):
            raise _deny()
        self._encrypted_prefix=encrypted_prefix
        self._qualify_prefix=qualify_prefix
        self._announcement_directory=None
        self._accepted_transport=[]
        if encrypted_prefix is not None:
            from scripts.devcontainer import fresh_credential_announcement as mailbox

            if (
                type(encrypted_prefix) is not mailbox.EncryptedPrefix
                or (encrypted_prefix.project,encrypted_prefix.source,encrypted_prefix.session_nonce)!=(project,source,session_nonce)
                or not callable(qualify_prefix) or qualify_prefix()!=encrypted_prefix
                or announcement_directory is None
            ):
                raise _deny()
            mailbox.prefix_wire(encrypted_prefix)
            self._announcement_directory=Path(announcement_directory)
            if self._announcement_directory.resolve(strict=True)!=self._announcement_directory or self._announcement_directory==self._state:
                raise _deny()
        self._sequence = CredentialSequence(project, source, session_nonce)
        self._cluster = None
        self._preinit_binding = preinit_binding
        self._cluster_record = None
        self._completed = {}
        self._verify_server = verify_server
        self._qualify = qualify
        self._announce = announce
        self._failed = False
        self._confirm_done = confirm_done
        self._active_attempt = None
        # Public-only durable session claim blocks restart even between phases.
        self._session_record=public.canonical({'schema':'kaori.fresh_consumer.session.v1',
            'project':project,'source':source,'preinit_binding_sha256':sha256(public.canonical(asdict(preinit_binding))).hexdigest(),
            'session_nonce':session_nonce,**({'encrypted_prefix_sha256':sha256(mailbox.prefix_wire(encrypted_prefix)).hexdigest()} if encrypted_prefix is not None else {}),**public.FLAGS})
        with delivery._locked(self._state) as fd:
            names=os.listdir(fd)
            if PENDING in names or SESSION in names or CLUSTER_BINDING in names or any(
                name.startswith('fresh-credential-consumer-') and name.endswith('.verified') for name in names
            ):
                raise _deny()
            if encrypted_prefix is not None:
                self._check_encrypted_prefix(fd)
            elif {'fresh-native-root.accepted.json','fresh-preinit.dispatch.json'}.intersection(names):
                raise _deny()
            delivery._create(fd,SESSION,self._session_record)
            if encrypted_prefix is not None:
                receipt='fresh-credential-consumer-initial-custody.verified'
                raw=public.canonical({'schema':'kaori.fresh_consumer.encrypted_custody.v2',
                    'encrypted_prefix_sha256':sha256(mailbox.prefix_wire(encrypted_prefix)).hexdigest(),
                    'plaintext_share_delivery':False,**public.FLAGS})
                delivery._create(fd,receipt,raw)
                self._completed[receipt]=raw
                self._cluster=encrypted_prefix.cluster_id
                self._cluster_record=public.canonical({
                    'schema':'kaori.fresh_consumer.cluster_binding.v1',
                    'session_sha256':sha256(self._session_record).hexdigest(),'cluster':self._cluster,
                    'provider_container':preinit_binding.provider_container,'provider_image':preinit_binding.provider_image,
                    **public.FLAGS})
                delivery._create(fd,CLUSTER_BINDING,self._cluster_record)
                self._sequence.index=5
                self._check_records(fd,cluster=self._cluster_record)

    def _check_encrypted_prefix(self,fd):
        prefix=self._encrypted_prefix
        if prefix is None:
            return
        if 'fresh-native-root.refused.json' in os.listdir(fd):
            raise _deny()
        if any(sha256(delivery._read(fd,name)).hexdigest()!=digest for name,digest in (
            ('fresh-native-root.pending.json',prefix.root_pending_sha256),
            ('fresh-native-root.accepted.json',prefix.root_accepted_sha256),
            ('fresh-encrypted-custody.complete.json',prefix.custody_complete_sha256),
            ('fresh-native-unseal.complete.json',prefix.quorum_complete_sha256),
        )):
            raise _deny()

    @property
    def complete_all(self):
        return not self._failed and self._sequence.complete_all

    @contextmanager
    def _phase(self, phase):
        try:
            index = self._sequence.index
            if self._failed or index >= len(native.STEPS) or native.STEPS[index][0] != phase:
                raise _deny()
            if phase!='initial-custody' and (self._cluster is None or self._cluster_record is None):
                raise _deny()
            self._qualify(phase)
            attempt=self._begin(phase)
            self._active_attempt=attempt
            yield
            if self._encrypted_prefix is not None:
                self._recheck_active()
            self._finish(phase,attempt)
            self._active_attempt=None
        except BaseException:
            self._failed = True
            raise _deny() from None

    def _check_records(self, fd, *, pending=None, cluster=None):
        self._check_encrypted_prefix(fd)
        names = set(os.listdir(fd))
        if delivery._read(fd,SESSION)!=self._session_record:
            raise _deny()
        if pending is None:
            if PENDING in names:
                raise _deny()
        elif delivery._read(fd,PENDING)!=pending:
            raise _deny()
        if cluster is None:
            if CLUSTER_BINDING in names:
                raise _deny()
        elif delivery._read(fd,CLUSTER_BINDING)!=cluster:
            raise _deny()
        known={name for name in names if name.startswith('fresh-credential-consumer-') and name.endswith('.verified')}
        if known!=set(self._completed) or any(delivery._read(fd,name)!=raw for name,raw in self._completed.items()):
            raise _deny()

    def _recheck_active(self):
        if self._encrypted_prefix is not None and self._qualify_prefix()!=self._encrypted_prefix:
            raise _deny()
        if self._active_attempt is None:
            raise _deny()
        with delivery._locked(self._state) as fd:
            self._check_records(fd,pending=self._active_attempt,cluster=self._cluster_record)
        if self._encrypted_prefix is not None:
            from scripts.devcontainer import fresh_credential_announcement as mailbox
            mailbox.verify_current_deliveries(self._announcement_directory,self._encrypted_prefix,tuple(self._accepted_transport))

    def _begin(self, phase):
        record=public.canonical({'schema':'kaori.fresh_consumer.attempt.v1',
            'session_sha256':sha256(self._session_record).hexdigest(),'phase':phase,
            'first_sequence':self._sequence.index+1,
            **({'cluster_binding_sha256':sha256(self._cluster_record).hexdigest()} if self._cluster_record else {}),
            **public.FLAGS})
        with delivery._locked(self._state) as fd:
            self._check_records(fd,cluster=self._cluster_record)
            delivery._create(fd,PENDING,record)
            self._check_records(fd,pending=record,cluster=self._cluster_record)
        return record

    def _finish(self, phase, record):
        # A nonzero exit, timeout, failed readback or interruption leaves the
        # pending record intact. No subsequent launcher may replay the target.
        receipt='fresh-credential-consumer-'+phase+'.verified'
        raw=public.canonical({'schema':'kaori.fresh_consumer.completion.v1',
            'attempt_sha256':sha256(record).hexdigest(),'phase':phase,**public.FLAGS})
        with delivery._locked(self._state) as fd:
            self._check_records(fd,pending=record,cluster=self._cluster_record)
            delivery._create(fd,receipt,raw)
            self._completed[receipt]=raw
            self._check_records(fd,pending=record,cluster=self._cluster_record)
            os.unlink(PENDING,dir_fd=fd)
            os.fsync(fd)
            self._check_records(fd,cluster=self._cluster_record)
            if self._sequence.complete_all:
                if set(self._completed)!={'fresh-credential-consumer-'+name+'.verified' for name in _PHASES}:
                    raise _deny()
                os.unlink(SESSION,dir_fd=fd)
                os.fsync(fd)

    def bind_cluster(self,observe):
        """Bind only the actual initialized, unsealed provider after five acknowledgements."""
        try:
            if (
                self._failed or self._cluster is not None or self._cluster_record is not None
                or self._active_attempt is not None or self._sequence.index!=5
                or self._sequence.inflight is not None or not callable(observe)
            ):
                raise _deny()
            def read():
                self._qualify('cluster-binding')
                value=observe()
                if (
                    type(value) is not ClusterObservation or value.binding!=self._preinit_binding
                    or value.initialized is not True or value.sealed is not False
                    or str(UUID(value.cluster_id))!=value.cluster_id
                ):
                    raise _deny()
                return value
            value=read()
            record=public.canonical({
                'schema':'kaori.fresh_consumer.cluster_binding.v1',
                'session_sha256':sha256(self._session_record).hexdigest(),'cluster':value.cluster_id,
                'provider_container':value.binding.provider_container,'provider_image':value.binding.provider_image,
                **public.FLAGS,
            })
            with delivery._locked(self._state) as fd:
                self._check_records(fd)
                if set(self._completed)!={'fresh-credential-consumer-initial-custody.verified'} or read()!=value:
                    raise _deny()
                self._check_records(fd)
                delivery._create(fd,CLUSTER_BINDING,record)
                if read()!=value:
                    raise _deny()
                self._check_records(fd,cluster=record)
            self._cluster=value.cluster_id
            self._cluster_record=record
            return value.cluster_id
        except BaseException:
            self._failed=True
            raise _deny() from None

    def _request(self, phase):
        self._qualify(phase)
        self._recheck_active()
        request = self._sequence.begin(phase)
        self._announce(request)
        self._recheck_active()
        return request

    def _get(self, phase):
        request = self._request(phase)
        value = native.native_input(self._folder, request, verify_server=self._verify_server)
        try:
            self._qualify(phase)
            self._recheck_active()
            if type(value) is not bytearray or not value or b'\n' in value or b'\r' in value or b'\0' in value:
                raise _deny()
            if self._encrypted_prefix is not None:
                from scripts.devcontainer import fresh_credential_announcement as mailbox
                receipt=mailbox.wait_encrypted_delivery(self._announcement_directory,request,self._encrypted_prefix,live=self._recheck_active)
                self._accepted_transport.append((request,receipt))
                self._recheck_active()
            self._sequence.complete(request)
            return value
        except BaseException:
            _wipe(value)
            raise

    def _run(self, phase, arguments, frame):
        self._qualify(phase)
        self._recheck_active()
        command = ['bash', str(_ROOT / 'scripts/devcontainer/fresh-compose.sh'),
                   self._sequence.project, *arguments, self._cluster]
        result = subprocess.run(
            command, input=frame, pass_fds=(8, 9), shell=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180, check=False,
        )
        if result.returncode != 0 or self._active_attempt is None:
            raise _deny()
        self._recheck_active()
        attempt=sha256(self._active_attempt).hexdigest()
        # A completed shell is not evidence that a Docker-owned consumer stopped.
        # Only the future independently qualified daemon readback may release HOLD.
        if self._confirm_done(phase,attempt)!=attempt:
            raise _deny()
        self._recheck_active()

    def deliver_initial_shares(self, shares):
        phase = 'initial-custody'
        with self._phase(phase):
            if type(shares) is not tuple or len(shares) != 5:
                raise _deny()
            if any(type(share) is not bytearray for share in shares):
                raise _deny()
            digests=set()
            for share in shares:
                decoded=bytearray(base64.b64decode(share,validate=True))
                try:
                    if not 16<=len(decoded)<=33:
                        raise _deny()
                    digests.add(sha256(decoded).digest())
                finally:
                    _wipe(decoded)
            if len(digests)!=5:
                raise _deny()
            for share in shares:
                request = self._request(phase)
                if native.native_deliver(self._folder, request, share, verify_server=self._verify_server) is not True:
                    raise _deny()
                # The acknowledged share is now held by its designated custodian.
                # Retain only unconfirmed originals with the native caller on failure.
                _wipe(share)
                self._qualify(phase)
                self._recheck_active()
                self._sequence.complete(request)

    def administrator(self):
        phase = 'administrator'
        with self._phase(phase):
            value = self._get(phase)
            try:
                value.extend(b'\n')
                self._run(phase, ['native-admin-bootstrap'], value)
            finally:
                _wipe(value)

    def enroll_recovery(self, root):
        phase = 'recovery-enrollment'
        with self._phase(phase):
            if type(root) is not bytearray or re.fullmatch(rb'[!-~]{1,4096}', root) is None:
                raise _deny()
            password = self._get(phase)
            frame = bytearray()
            try:
                if re.fullmatch(rb'[!-~]{32,64}', password) is None or password == root:
                    raise _deny()
                for value in (self._sequence.project.encode(), root, password, password):
                    frame.extend(value)
                    frame.extend(b'\n')
                self._run(phase, ['local-recovery-bootstrap', 'enroll-installer-stdin'], frame)
            finally:
                _wipe(password)
                _wipe(frame)

    def prove_recovery(self, phase):
        if phase not in {'pre-retirement-proof', 'post-retirement-proof'}:
            self._failed = True
            raise _deny()
        with self._phase(phase):
            frame = bytearray()
            try:
                for value in (self._sequence.project, self._cluster):
                    frame.extend(value.encode() + b'\n')
                for _ in range(4):
                    value = self._get(phase)
                    try:
                        frame.extend(value)
                        frame.extend(b'\n')
                    finally:
                        _wipe(value)
                self._run(phase, ['local-recovery-bootstrap', 'verify-install-recovery-stdin'], frame)
            finally:
                _wipe(frame)
