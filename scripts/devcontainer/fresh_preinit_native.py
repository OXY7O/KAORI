"""Native read-only qualification for a virgin provider, before any init call.

Not an installer entrypoint. A selected caller must hold all three locks and
use the signed pre-init decision contract. The independent inspector only
reads public status, identities, empty row/object counts and lock evidence.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import socket
import stat
import subprocess
from hashlib import sha256

from scripts.devcontainer import fresh_lifecycle_stage_native as stage
from scripts.devcontainer import fresh_native_custody_exchange as exchange
from scripts.devcontainer import fresh_native_custody_retirement as finish
from scripts.devcontainer import fresh_preinit_decision as decision
from scripts.devcontainer.portable_docker import PARENT, source_path
from scripts.devcontainer.portable_worker_custody_setup import _read_private


def _deny():
    return ValueError('Virgin native provider readback unqualified; preserve target')


def service_binding(value, project, service):
    try:
        if (
            not re.fullmatch(r'[a-f0-9]{64}',value['Id'])
            or not re.fullmatch(r'sha256:[a-f0-9]{64}',value['Image'])
            or value['State']['Running'] is not True
            or value['Labels'].get('com.docker.compose.project')!=project
            or value['Labels'].get('com.docker.compose.service')!=service
        ):
            raise _deny()
        if service=='db':
            mounts=[row for row in value['Mounts'] if row.get('Destination')=='/var/lib/postgresql/data']
            if (
                len(mounts)!=1 or mounts[0].get('Type')!='volume'
                or mounts[0].get('Name')!=project+'_kaori_postgres_data' or mounts[0].get('RW') is not True
            ):
                raise _deny()
        elif service!='secret-store':
            raise _deny()
        return value['Id'],value['Image']
    except Exception:
        raise _deny() from None


def _service(project,service):
    cid=stage._cid(project,service)
    raw=stage._run('docker','inspect','--type','container','--format',
                   '{{.Id}}|{{.Image}}|{{.State.Running}}|{{json .Config.Labels}}|{{json .Mounts}}',cid)
    actual,image,running,labels,mounts=raw.split('|',4)
    if actual!=cid:
        raise _deny()
    return service_binding({'Id':actual,'Image':image,'State':{'Running':running=='true'},
                            'Labels':json.loads(labels),'Mounts':json.loads(mounts)},project,service)


def qualify_network(network,provider_networks,database_networks,redis_networks,project,provider,database,redis):
    try:
        netid=network['Id']
        name=project+'_default'
        if (
            not re.fullmatch(r'[a-f0-9]{64}',netid)
            or network['Labels'].get('com.docker.compose.project')!=project
            or set(network['Containers'])!={provider,database,redis}
            or len({provider,database,redis})!=3
        ):
            raise _deny()
        for networks,alias in ((provider_networks,'secret-store'),(database_networks,'db'),(redis_networks,'redis')):
            if (set(networks)!={name} or networks[name]['NetworkID']!=netid
                    or set(networks[name]['Aliases']) & {'db','redis','secret-store'} != {alias}):
                raise _deny()
    except Exception:
        raise _deny() from None


def _network(project,provider,database,redis):
    netraw=stage._run('docker','network','inspect','--format',
                      '{{.Id}}|{{json .Labels}}|{{json .Containers}}',project+'_default')
    netid,labels,containers=netraw.split('|',2)
    provider_net=json.loads(stage._run('docker','inspect','--format','{{json .NetworkSettings.Networks}}',provider))
    database_net=json.loads(stage._run('docker','inspect','--format','{{json .NetworkSettings.Networks}}',database))
    redis_net=json.loads(stage._run('docker','inspect','--format','{{json .NetworkSettings.Networks}}',redis))
    extras=json.loads(stage._run('docker','inspect','--format','{{json .HostConfig.ExtraHosts}}',provider))
    if extras not in (None,[]):
        raise _deny()
    qualify_network({'Id':netid,'Labels':json.loads(labels),'Containers':json.loads(containers)},
                    provider_net,database_net,redis_net,project,provider,database,redis)


URL_PREDICATE = r"""
BEGIN { count=0; bad=0; prefix="BAO_PG_CONNECTION_URL=postgresql://kaori_secret_store:"; suffix="@db:5432/kaori_secret_store?sslmode=verify-full&sslrootcert=/openbao/config/tls/postgres-ca.pem" }
index($0,prefix)==1 {
  count++
  secret=substr($0,length(prefix)+1,length($0)-length(prefix)-length(suffix))
  if (length(secret)!=64 || secret ~ /[^0-9a-f]/ || substr($0,length($0)-length(suffix)+1)!=suffix) bad=1
  next
}
/^(BAO_PG_|VAULT_PG_|BAO_LOCAL_CONFIG=|VAULT_LOCAL_CONFIG=|BAO_CONFIG|VAULT_CONFIG)/ { bad=1 }
END { if (count!=1 || bad) exit 1; print "QUALIFIED" }
"""


def _provider_config(project,provider,image,ca):
    """Read only public config identity and a sanitized in-process URL predicate."""
    mountpoint=stage._run('docker','volume','inspect','--format','{{.Mountpoint}}',
                          'kaori-dev-native-portable-state-v1')
    expected=source_path(mountpoint,project+'/config')
    raw=stage._run('docker','inspect','--format','{{json .Mounts}}|{{json .Config.Cmd}}|{{json .Config.Entrypoint}}',provider)
    mounts,command,entrypoint=map(json.loads,raw.split('|',2))
    config=[row for row in mounts if row.get('Destination')=='/openbao/config']
    image_entry=json.loads(stage._run('docker','image','inspect','--format','{{json .Config.Entrypoint}}',image))
    if (
        len(config)!=1 or config[0].get('Type')!='bind' or config[0].get('RW') is not False
        or source_path(config[0]['Source'],'.')!=expected
        or command!=['server'] or entrypoint!=image_entry
    ):
        raise _deny()
    if set(stage._run('docker','exec',provider,'ls','-A','/openbao/config').splitlines())!={'openbao.hcl','tls'}:
        raise _deny()
    hcl=sha256((stage.ROOT/'deploy/server/secret-store/openbao.hcl.example').read_bytes()).hexdigest()
    for path,digest in (('/openbao/config/openbao.hcl',hcl),('/openbao/config/tls/postgres-ca.pem',ca)):
        if stage._run('docker','exec',provider,'sha256sum',path).split()!=[digest,path]:
            raise _deny()
    # The secret-bearing URL is evaluated inside the existing provider
    # container, never returned to this process or included in command args.
    predicate = "set +x; tr '\\000' '\\n' </proc/1/environ | awk '" + URL_PREDICATE + "'"
    if stage._run('docker','exec',provider,'sh','-ec',predicate)!='QUALIFIED':
        raise _deny()


def _lock_wizard(project,*,independent):
    path=PARENT/(project+'.wizard.lock')
    stage._file(path,0)
    if independent:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            if os.fstat(fd).st_ino!=path.lstat().st_ino:
                raise _deny()
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return
            raise _deny()
        finally:
            os.close(fd)
    else:
        actual,expected=os.fstat(7),path.lstat()
        if (
            os.readlink('/proc/self/fd/7')!=str(path)
            or (actual.st_dev,actual.st_ino)!=(expected.st_dev,expected.st_ino)
        ):
            raise _deny()
        fcntl.flock(7,fcntl.LOCK_EX|fcntl.LOCK_NB)


def _locks(state,project,*,independent):
    _lock_wizard(project,independent=independent)
    (stage._busy_locks if independent else finish._locks)(state)


def _provider_status(cid):
    result=subprocess.run(
        ['docker','exec',cid,'env',*sum((['-u',name] for name in (
            'BAO_TOKEN','VAULT_TOKEN','BAO_SKIP_VERIFY','VAULT_SKIP_VERIFY','BAO_CAPATH','VAULT_CAPATH',
            'BAO_TLS_SERVER_NAME','VAULT_TLS_SERVER_NAME','VAULT_ADDR','VAULT_CACERT','BAO_NAMESPACE','VAULT_NAMESPACE',
            'BAO_CLIENT_CERT','BAO_CLIENT_KEY','VAULT_CLIENT_CERT','VAULT_CLIENT_KEY',
            'HTTPS_PROXY','HTTP_PROXY','ALL_PROXY','https_proxy','http_proxy','all_proxy',
         )),[]),'NO_PROXY=secret-store','no_proxy=secret-store',
         'BAO_ADDR=https://secret-store:8200','BAO_CACERT=/openbao/config/tls/ca.crt',
         'bao','status','-format=json'],
        cwd=stage.ROOT,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=False,timeout=20,
    )
    if len(result.stdout)>4096:
        raise _deny()
    return json.loads(result.stdout),result.returncode


def _public_ca(state,cid):
    path=state/'public-ca.crt'
    info=path.lstat()
    if (
        not stat.S_ISREG(info.st_mode) or info.st_uid!=1000 or info.st_nlink!=1
        or stat.S_IMODE(info.st_mode)!=0o644 or not 0<info.st_size<=8192
    ):
        raise _deny()
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        observed=os.fstat(stream.fileno())
        raw=stream.read(8193)
    if (info.st_dev,info.st_ino,info.st_size)!=(observed.st_dev,observed.st_ino,len(raw)):
        raise _deny()
    digest=sha256(raw).hexdigest()
    native=stage._run('docker','exec',cid,'sha256sum','/openbao/config/tls/ca.crt')
    if native.split()!=[digest,'/openbao/config/tls/ca.crt']:
        raise _deny()
    return digest


def _pinned_provider(image):
    config=(stage.ROOT/'scripts/devcontainer/fresh-common.sh').read_text(encoding='utf-8')
    pins=re.findall(r"^image='(docker.io/openbao/openbao@sha256:[a-f0-9]{64})'$",config,re.MULTILINE)
    digests=json.loads(stage._run('docker','image','inspect','--format','{{json .RepoDigests}}',image))
    if (
        len(pins)!=1 or type(digests) is not list
        or not any(value.removeprefix('docker.io/')==pins[0].removeprefix('docker.io/') for value in digests)
    ):
        raise _deny()


def _target_identity(project, *, independent=False):
    """Exact public identity and native lock readback shared across init phases."""
    try:
        if (
            os.geteuid()!=1000 or not re.fullmatch(r'kaori-dev-fresh-vscode-[a-f0-9]{16}',project)
            or (not independent and os.environ.get('KAORI_PORTABLE_PROJECT')!=project)
        ):
            raise _deny()
        state=finish._state(project)
        _locks(state,project,independent=independent)
        if _read_private(state/'install-mode',32)!=b'native\n':
            raise _deny()
        source=stage._run('git','rev-parse','HEAD')
        if stage._run('git','status','--porcelain','--untracked-files=all'):
            raise _deny()
        identity=_read_private(PARENT/'.portable-bindings'/project,65).decode('ascii').removesuffix('\n')
        operator='kaori-portable-operator-'+project.rsplit('-',1)[1]
        cid,image,running=stage._run('docker','inspect','--type','container','--format',
                                    '{{.Id}}|{{.Image}}|{{.State.Running}}',operator).split('|')
        if (
            cid[:12]!=socket.gethostname() or running!='true'
            or stage._run('docker','image','inspect','--format',
                          '{{index .Config.Labels "org.opencontainers.image.revision"}}',image)!=source
        ):
            raise _deny()
        services=stage._run('docker','ps','--filter','label=com.docker.compose.project='+project,
                            '--format','{{.Label "com.docker.compose.service"}}').splitlines()
        if len(services)!=3 or set(services)!={'db','redis','secret-store'}:
            raise _deny()
        provider,provider_image=_service(project,'secret-store')
        database,database_image=_service(project,'db')
        _pinned_provider(provider_image)
        redis=stage._cid(project,'redis')
        _network(project,provider,database,redis)
        ca=_public_ca(state,provider)
        _provider_config(project,provider,provider_image,ca)
        binding=decision.PreInitBinding(project,identity,source,cid,image,provider,provider_image,database,database_image,ca)
        if not decision._valid(binding):
            raise _deny()
        selection,nonce,pin,mount=exchange._read_selection(binding)
        if os.path.lexists(exchange.EXCHANGE/exchange.REFUSED):
            raise _deny()
        _locks(state,project,independent=independent)
        return binding,nonce,pin,selection,mount,state
    except Exception:
        raise _deny() from None


def current(project, *, independent=False, consumed_claim=None, dispatch_claim=None):
    """Observe the exact virgin native target; no provider initialization."""
    try:
        identity=_target_identity(project,independent=independent)
        binding,nonce,pin,selection,mount,state=identity
        provider,database,source=binding.provider_container,binding.database_container,binding.source
        status,rc=_provider_status(provider)
        decision.virgin_status(status,rc,{'db','redis','secret-store'})
        query=['docker','exec',database,'psql','-X','-w','-U','postgres','-At','-v','ON_ERROR_STOP=1']
        provider_count=stage._run(*query,'-d','kaori_secret_store','-c','SELECT count(*) FROM public.openbao_kv_store')
        app_count=stage._run(*query,'-d','kaori','-c',
                             "SELECT count(*) FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n "
                             "ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f','S')")
        decision.virgin_markers(state,source,provider_count=provider_count,app_count=app_count,
                                consumed_claim=consumed_claim,dispatch_claim=dispatch_claim)
        if _target_identity(project,independent=independent)!=identity:
            raise _deny()
        return binding,nonce,pin,selection,mount
    except Exception:
        raise _deny() from None


def observe_unsealed(expected,*,consumed_claim,dispatch_claim):
    """Read actual cluster identity only after exact guarded dispatch/unseal."""
    from scripts.devcontainer.fresh_native_bootstrap_admission import unsealed_observation

    try:
        if not decision._valid(expected):
            raise _deny()
        identity=_target_identity(expected.project)
        binding,_,_,_,_,state=identity
        if (
            binding!=expected or type(consumed_claim) is not bytes or type(dispatch_claim) is not bytes
            or _read_private(state/decision.CLAIM,4096)!=consumed_claim
            or _read_private(state/decision.DISPATCH,4096)!=dispatch_claim
            or _read_private(state/'prepared-source',128)!=(binding.source+'\n').encode('ascii')
            or any(os.path.lexists(state/name) for name in ('installed-source','cluster-id','native-schema-ready'))
        ):
            raise _deny()
        stage._file(state/'native-preinit',0)
        status,rc=_provider_status(binding.provider_container)
        value=unsealed_observation(binding,status,rc)
        if _target_identity(expected.project)!=identity:
            raise _deny()
        confirmed,code=_provider_status(binding.provider_container)
        if unsealed_observation(binding,confirmed,code)!=value:
            raise _deny()
        return value
    except Exception:
        raise _deny() from None
