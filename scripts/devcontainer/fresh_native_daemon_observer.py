"""Independent local Docker execution observation, never native mutation.

Select only the original exact provider and command attempt. Docker CLI
exit is not evidence of daemon cessation; require exact create/start/die
cohort, exec inspection and separate provider identity readback.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from urllib.parse import urlencode

from scripts.devcontainer import fresh_native_capture_owner as owner
from scripts.devcontainer import fresh_native_custody_public as public
from scripts.devcontainer import fresh_native_provider_executor as executor
from scripts.devcontainer.worker_combined_technical_docker_readback import _request_json, _UnixConnection

SOCKET='/var/run/docker.sock'
MAX_EVENTS=1024*1024


def _deny():
    return ValueError('Independent native daemon observation unqualified; preserve target')


@dataclass(frozen=True,slots=True)
class DaemonIdentity:
    socket_device: int
    socket_inode: int
    socket_uid: int
    socket_gid: int
    api_version: str
    daemon_id_sha256: str


@dataclass(frozen=True,slots=True)
class ExecEvidence:
    attempt_sha256: str
    command_sha256: str
    owner_dispatch_sha256: str
    daemon_sha256: str
    provider_container: str
    provider_image: str
    exec_id: str
    created_ns: int
    started_ns: int
    stopped_ns: int
    returncode: int


def _digest(value):
    return type(value) is str and re.fullmatch(r'[a-f0-9]{64}',value) is not None


def socket_identity():
    value=os.lstat(SOCKET)
    if not stat.S_ISSOCK(value.st_mode) or value.st_uid!=0:
        raise _deny()
    return value.st_dev,value.st_ino,value.st_uid,value.st_gid


def observe_local_daemon(docker):
    """Read-only pinned local CLI observation; no ambient context/config."""
    before=socket_identity()
    config=os.lstat('/dev/null')
    if not stat.S_ISCHR(config.st_mode) or config.st_uid!=0 or (os.major(config.st_rdev),os.minor(config.st_rdev))!=(1,3):
        raise _deny()
    fd=owner.open_pinned_docker(docker)
    try:
        def read(args):
            result=subprocess.run(['docker',*args],executable=f'/proc/self/fd/{fd}',pass_fds=(fd,),
                env={'PATH':'/usr/bin:/bin','LC_ALL':'C','DOCKER_HOST':'unix://'+SOCKET,'DOCKER_CONFIG':'/dev/null'},
                stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,shell=False,check=False)
            if result.returncode!=0 or not 0<len(result.stdout)<=256:
                raise _deny()
            return result.stdout.decode('ascii').strip()
        version=read(['version','--format','{{.Server.APIVersion}}'])
        daemon=read(['info','--format','{{.ID}}'])
        if not re.fullmatch(r'1\.[0-9]{2}',version) or not re.fullmatch(r'[a-zA-Z0-9:-]{8,128}',daemon) or socket_identity()!=before:
            raise _deny()
        return DaemonIdentity(*before,version,sha256(daemon.encode()).hexdigest())
    finally:
        os.close(fd)


def event_endpoint(container,issued,ended):
    if not _digest(container) or not _window(issued,ended):
        raise _deny()
    return '/events?'+urlencode({'since':str(int(issued.timestamp())),'until':str(int(ended.timestamp())+1),
        'filters':json.dumps({'type':['container'],'container':[container],
            'event':['exec_create','exec_start','exec_die']},sort_keys=True,separators=(',',':'))})


def _window(issued,ended):
    return (type(issued) is datetime and type(ended) is datetime and issued.utcoffset()==timedelta(0)
        and ended.utcoffset()==timedelta(0) and issued<=ended<=issued+timedelta(seconds=180))


def _get_events(daemon,container,issued,ended):
    if not re.fullmatch(r'1\.[0-9]{2}',daemon.api_version) or socket_identity()!=(daemon.socket_device,daemon.socket_inode,daemon.socket_uid,daemon.socket_gid):
        raise _deny()
    connection=_UnixConnection(SOCKET)
    try:
        connection.request('GET','/v'+daemon.api_version+event_endpoint(container,issued,ended),headers={'Accept':'application/json'})
        response=connection.getresponse()
        if response.status!=200:
            raise _deny()
        raw=response.read(MAX_EVENTS+1)
        if len(raw)>MAX_EVENTS:
            raise _deny()
        rows=tuple(json.loads(line) for line in raw.splitlines() if line.strip())
        if socket_identity()!=(daemon.socket_device,daemon.socket_inode,daemon.socket_uid,daemon.socket_gid):
            raise _deny()
        return rows
    finally:
        connection.close()


def _get_exact(daemon,endpoint):
    expected=(daemon.socket_device,daemon.socket_inode,daemon.socket_uid,daemon.socket_gid)
    if socket_identity()!=expected:
        raise _deny()
    row=_request_json(SOCKET,daemon.api_version,endpoint,allowed=lambda value:value==endpoint and
        re.fullmatch(r'/(containers|exec)/[a-f0-9]{64}/json',value) is not None)
    if socket_identity()!=expected:
        raise _deny()
    return row


def _exact_exec_cohort(container,image,argv,events,dispatched_at,expires,ended,*,stdin,read_exec,read_provider):
    try:
        if type(events) is not tuple or len(events)>256:
            raise _deny()
        command_text=' '.join(argv)
        def nanos(value):
            delta=value-datetime(1970,1,1,tzinfo=value.tzinfo)
            return ((delta.days*86400+delta.seconds)*1_000_000+delta.microseconds)*1000
        start_bound=nanos(dispatched_at)
        start_limit=nanos(expires)
        stop_bound=nanos(ended)
        cohort={}
        for row in events:
            if type(row) is not dict or row.get('Type')!='container' or row.get('Actor',{}).get('ID')!=container:
                raise _deny()
            timestamp=row.get('timeNano')
            if type(timestamp) is not int:
                raise _deny()
            action=row.get('Action')
            if not start_bound<=timestamp<=stop_bound:
                if action in ('exec_create: '+command_text,'exec_start: '+command_text):
                    raise _deny()
                continue
            attrs=row['Actor']['Attributes']
            exec_id=attrs.get('execID')
            if not _digest(exec_id):
                raise _deny()
            if action in ('exec_create: '+command_text,'exec_start: '+command_text):
                key=action.split(':',1)[0]
                group=cohort.setdefault(exec_id,{})
                if key in group:
                    raise _deny()
                group[key]=timestamp
            elif action=='exec_die' and exec_id in cohort:
                if 'exec_die' in cohort[exec_id] or attrs.get('exitCode')!='0':
                    raise _deny()
                cohort[exec_id]['exec_die']=timestamp
        if len(cohort)!=1:
            raise _deny()
        exec_id,times=next(iter(cohort.items()))
        if set(times)!={'exec_create','exec_start','exec_die'} or not start_bound<=times['exec_create']<=times['exec_start']<start_limit or not times['exec_start']<=times['exec_die']<=stop_bound:
            raise _deny()
        inspected=read_exec(exec_id)
        config=inspected['ProcessConfig']
        if (
            inspected.get('ID')!=exec_id or inspected.get('ContainerID')!=container
            or inspected.get('Running') is not False or type(inspected.get('ExitCode')) is not int or inspected['ExitCode']!=0
            or inspected.get('OpenStdin') is not stdin or inspected.get('OpenStdout') is not True
            or config.get('entrypoint')!=argv[0] or config.get('arguments')!=argv[1:] or config.get('tty') is not False
        ):
            raise _deny()
        provider=read_provider(container)
        if provider.get('Id')!=container or provider.get('Image')!=image or provider.get('State',{}).get('Running') is not True:
            raise _deny()
        return exec_id,times
    except Exception:
        raise _deny() from None


def correlate_exec(selected,command,attempt,daemon,ended,events,*,owner_dispatch,read_exec,read_provider):
    """Pure exact cohort correlation; caller establishes independent observation."""
    try:
        binding=selected.dispatch.binding
        container=binding.provider_container
        image=binding.provider_image
        if (
            type(selected) is not executor.InitAdmission or type(daemon) is not DaemonIdentity
            or not _digest(container) or not re.fullmatch(r'sha256:[a-f0-9]{64}',image)
            or not _digest(daemon.daemon_id_sha256) or not re.fullmatch(r'1\.[0-9]{2}',daemon.api_version)
            or not _window(selected.issued,ended) or selected.expires!=selected.issued+executor.WINDOW
            or type(events) is not tuple or len(events)>256
            or command[:3]!=['docker','exec',container] or len(command)<5
            or executor.init_attempt(selected,command)!=attempt
            or type(owner_dispatch) is not owner.OwnerDispatch
            or owner_dispatch.attempt_sha256!=sha256(attempt).hexdigest()
            or owner_dispatch.command_sha256!=sha256(public.canonical(command)).hexdigest()
            or owner_dispatch.operation_marker!=executor.operation_marker(selected)
            or not _digest(owner_dispatch.owner_claim_sha256)
            or command.count('KAORI_NATIVE_INIT_OPERATION='+owner_dispatch.operation_marker)!=1
            or not selected.issued<=owner_dispatch.dispatched_at<selected.expires
        ):
            raise _deny()
        exec_id,times=_exact_exec_cohort(container,image,command[3:],events,owner_dispatch.dispatched_at,
            selected.expires,ended,stdin=False,read_exec=read_exec,read_provider=read_provider)
        return ExecEvidence(sha256(attempt).hexdigest(),sha256(public.canonical(command)).hexdigest(),
            sha256(owner.dispatch_wire(owner_dispatch)).hexdigest(),sha256(public.canonical(asdict(daemon))).hexdigest(),container,image,exec_id,
            times['exec_create'],times['exec_start'],times['exec_die'],0)
    except Exception:
        raise _deny() from None


def readback(state,selected,command,attempt,daemon,ended,*,capture_owner,qualify_owner,qualify_daemon,qualify_attempt,qualify_dispatch,read_public_digest):
    if (qualify_daemon()!=daemon or qualify_attempt()!=attempt or qualify_owner()!=capture_owner
            or executor.bound_init_plan(selected,
                read_public_digest=read_public_digest,qualify_dispatch=qualify_dispatch)!=command):
        raise _deny()
    owner_dispatch=owner.read_owner_dispatch(state,capture_owner,selected,command,attempt)
    result=correlate_exec(selected,command,attempt,daemon,ended,
        _get_events(daemon,selected.dispatch.binding.provider_container,selected.issued,ended),
        owner_dispatch=owner_dispatch,read_exec=lambda identifier:_get_exact(daemon,'/exec/'+identifier+'/json'),
        read_provider=lambda identifier:_get_exact(daemon,'/containers/'+identifier+'/json'))
    if (qualify_daemon()!=daemon or qualify_attempt()!=attempt or qualify_owner()!=capture_owner
            or owner.read_owner_dispatch(state,capture_owner,selected,command,attempt)!=owner_dispatch):
        raise _deny()
    return result


def correlate_unseal(scope,offered,before,daemon,ended,events,*,dispatch,read_exec,read_provider):
    """Exact per-slot stdin-only command, bounded by its immutable dispatch."""
    try:
        attempt=executor.unseal_attempt(scope,offered,before)
        digest=sha256(attempt).hexdigest()
        command=executor.bound_unseal_plan(scope,digest)
        raw,stamp=dispatch
        container,image=scope.binding.provider_container,scope.binding.provider_image
        if (
            not _digest(container) or not re.fullmatch(r'sha256:[a-f0-9]{64}',image)
            or type(daemon) is not DaemonIdentity or not _digest(daemon.daemon_id_sha256)
            or not re.fullmatch(r'1\.[0-9]{2}',daemon.api_version)
            or not _window(offered.issued,ended) or ended>=offered.expires
            or raw!=executor.unseal_dispatch_wire(scope,offered,before,stamp)
            or stamp>ended or command[:4]!=['docker','exec','-i',container]
        ):
            raise _deny()
        exec_id,times=_exact_exec_cohort(container,image,command[4:],events,stamp,offered.expires,ended,
            stdin=True,read_exec=read_exec,read_provider=read_provider)
        return ExecEvidence(digest,sha256(public.canonical(command)).hexdigest(),sha256(raw).hexdigest(),
            sha256(public.canonical(asdict(daemon))).hexdigest(),container,image,exec_id,
            times['exec_create'],times['exec_start'],times['exec_die'],0)
    except Exception:
        raise _deny() from None


def readback_unseal(state,scope,offered,before,daemon,ended,*,clock,qualify_scope,qualify_share,qualify_daemon):
    def current():
        now=clock()
        if (type(now) is not datetime or now.utcoffset()!=timedelta(0) or not ended<=now<offered.expires
                or qualify_scope()!=scope or qualify_share(offered.delivery.slot)!=offered or qualify_daemon()!=daemon):
            raise _deny()
        return executor.read_unseal_dispatch(state,scope,offered,before)
    dispatch=current()
    result=correlate_unseal(scope,offered,before,daemon,ended,
        _get_events(daemon,scope.binding.provider_container,offered.issued,ended),dispatch=dispatch,
        read_exec=lambda identifier:_get_exact(daemon,'/exec/'+identifier+'/json'),
        read_provider=lambda identifier:_get_exact(daemon,'/containers/'+identifier+'/json'))
    if current()!=dispatch:
        raise _deny()
    return result
