"""Explicitly disposable OpenBao encrypted-init wire qualification.

Default operation is read-only image/prerequisite verification. Execution
creates only random-name, label-bound internal-network containers and
tmpfs storage in a disposable lab. It is not the stock installer and
does not confer native authority or prove external escrow durability.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from scripts.devcontainer import fresh_encrypted_custody as custody
from scripts.devcontainer import fresh_native_bootstrap_admission as admission
from scripts.devcontainer import fresh_native_provider_executor as executor
from tests.integrations.fresh_encrypted_custody_fixture_5636 import gpg

BAO="docker.io/openbao/openbao@sha256:ba4b133eb9586630024e71a617e66f37f29cc3534cdd46a6233e098ceded8dc9"
PG="sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084"
LABEL="org.kaori.fixture.provider-wire"
CA="/openbao/config/tls/ca.crt"


def _deny():
    return RuntimeError("Disposable provider fixture refused; no live target authorized")


def run(argv,*,data=None,timeout=30,allowed=(0,)):
    result=subprocess.run(argv,input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        check=False,timeout=timeout,shell=False)
    if result.returncode not in allowed:
        raise _deny()
    return result.stdout,result.returncode


def image_ready():
    for pin,expected in ((BAO,BAO.rsplit("@",1)[1]),(PG,PG)):
        raw,_=run(["docker","image","inspect",pin,"--format","{{.Id}} {{.Os}}/{{.Architecture}}"])
        if raw.decode().strip()!=expected+" linux/amd64":
            raise _deny()
    if any(shutil.which(binary) is None for binary in ("openssl","gpg","docker")):
        raise _deny()
    return True


def protected_write(path,value):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"wb") as destination:
        destination.write(value)
        destination.flush()
        os.fsync(destination.fileno())


def certificate(folder,name):
    key=folder/(name+".key")
    req=folder/(name+".csr")
    crt=folder/(name+".crt")
    run(["openssl","req","-new","-newkey","rsa:2048","-nodes","-subj","/CN="+name,
        "-keyout",str(key),"-out",str(req)])
    ext=folder/(name+".ext")
    protected_write(ext,("subjectAltName=DNS:"+name+"\nextendedKeyUsage=serverAuth\n").encode())
    run(["openssl","x509","-req","-in",str(req),"-CA",str(folder/"ca.crt"),"-CAkey",str(folder/"ca.key"),
        "-CAcreateserial","-days","1","-extfile",str(ext),"-out",str(crt)])


def inspect_resource(kind,identifier,nonce):
    raw,_=run(["docker",kind,"inspect",identifier])
    data=json.loads(raw)
    if type(data) is not list or len(data)!=1:
        raise _deny()
    value=data[0]
    labels=value.get("Labels") if kind=="network" else value.get("Config",{}).get("Labels")
    if type(labels) is not dict or labels.get(LABEL)!=nonce or value.get("Id")!=identifier:
        raise _deny()
    return value


def check_container(identifier,nonce,pin,network):
    value=inspect_resource("container",identifier,nonce)
    if (
        value.get("Image")!=pin or value.get("HostConfig",{}).get("NetworkMode")!=network
        or value.get("HostConfig",{}).get("PortBindings") not in ({},None)
        or value.get("HostConfig",{}).get("Privileged") is not False
        or value.get("State",{}).get("Running") is not True
    ):
        raise _deny()
    return value


def fixture_ids(kind,nonce):
    if kind not in ("container","network") or re.fullmatch(r"[a-f0-9]{32}",nonce) is None:
        raise _deny()
    command=["docker",kind,"ls","--no-trunc","--filter","label="+LABEL+"="+nonce,"--format","{{.ID}}"]
    if kind=="container":
        command.insert(3,"--all")
    raw,_=run(command)
    ids=raw.decode().splitlines()
    if len(ids)!=len(set(ids)) or any(re.fullmatch(r"[a-f0-9]{64}",identifier) is None for identifier in ids):
        raise _deny()
    return ids


def fixture_network(nonce):
    ids=fixture_ids("network",nonce)
    if len(ids)!=1:
        raise _deny()
    value=inspect_resource("network",ids[0],nonce)
    if value.get("Name")!="kaori-wire-fixture-"+nonce or value.get("Internal") is not True:
        raise _deny()
    return value


def qualify_supervised_resources(folder,nonce,provider,database,operator,operator_image,*,virgin=True):
    name="kaori-wire-fixture-"+nonce
    if folder.resolve(strict=True)!=folder or folder.parent!=Path("/dev/shm"):
        raise _deny()
    network=fixture_network(nonce)
    if set(network.get("Containers",{}))!={provider,database,operator}:
        raise _deny()
    for identifier,pin,suffix,source,dest,tmpfs in (
        (provider,BAO.rsplit("@",1)[1],"-bao",folder/"bao-input","/openbao/config/tls",set()),
        (database,PG,"-pg",folder/"pg-input","/run/fixture-pg",{"/var/lib/postgresql/data","/tmp/fixture-pg"}),
        (operator,operator_image,"-operator",None,None,set()),
    ):
        value=check_container(identifier,nonce,pin,name)
        host=value.get("HostConfig",{})
        mounts=value.get("Mounts",[])
        binds=[mount for mount in mounts if mount.get("Type")=="bind"]
        if (value.get("Name")!="/"+name+suffix
                or set((host.get("Tmpfs") or {}).keys())!=tmpfs
                or any(mount.get("Type") not in ("bind","tmpfs") for mount in mounts)
                or any(mount.get("Type")=="tmpfs" and mount.get("Destination") not in tmpfs for mount in mounts)
                or len(binds)!=(1 if source is not None else 0)
                or host.get("PidMode") not in ("",None)
                or host.get("IpcMode")=="host"):
            raise _deny()
        if source is not None:
            mount=binds[0]
            if source.resolve(strict=True)!=source or (mount.get("Source"),mount.get("Destination"),mount.get("RW"))!=(str(source),dest,False):
                raise _deny()
    if virgin:
        observed,rc=status(provider)
        if (rc!=2 or observed.get("initialized") is not False or observed.get("sealed") is not True
                or observed.get("storage_type")!="postgresql"):
            raise _deny()
    return True


def cleanup_fixture(nonce):
    """Discover only exact nonce/name-bound fixtures, including ambiguous creation."""
    name="kaori-wire-fixture-"+nonce
    containers=fixture_ids("container",nonce)
    networks=fixture_ids("network",nonce)
    allowed={name+"-pg",name+"-bao",name+"-operator"}
    seen=set()
    for identifier in containers:
        value=inspect_resource("container",identifier,nonce)
        current=value.get("Name","").removeprefix("/")
        if current not in allowed or current in seen:
            raise _deny()
        seen.add(current)
    for identifier in networks:
        value=inspect_resource("network",identifier,nonce)
        if value.get("Name")!=name or value.get("Internal") is not True or len(networks)!=1:
            raise _deny()
    for identifier in containers:
        run(["docker","container","rm","--force",identifier])
    for identifier in networks:
        run(["docker","network","rm",identifier])
    if fixture_ids("container",nonce) or fixture_ids("network",nonce):
        raise _deny()


def status(container):
    raw,rc=run(["docker","exec",container,"env","BAO_ADDR=https://secret-store:8200","BAO_CACERT="+CA,
        "BAO_MAX_RETRIES=0","bao","status","-format=json"],allowed=(0,2))
    return json.loads(raw),rc


def wait_ready(callback,deadline):
    while time.monotonic()<deadline:
        try:
            return callback()
        except (RuntimeError,ValueError,subprocess.TimeoutExpired):
            time.sleep(0.25)
    raise _deny()


def fixture(*,supervised=False,unseal=False):
    if unseal and not supervised:
        raise _deny()
    image_ready()
    nonce=secrets.token_hex(16)
    name="kaori-wire-fixture-"+nonce
    # Test-only keys/configuration live in a new tmpfs tree, not KAORI state.
    with tempfile.TemporaryDirectory(prefix=name+"-",dir="/dev/shm") as temporary:
        folder=Path(temporary)
        tls=folder/"tls"
        tls.mkdir(mode=0o700)
        holders=folder/"holders"
        holders.mkdir(mode=0o700)
        public=folder/"public"
        public.mkdir(mode=0o700)
        try:
            run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                "-subj","/CN=Disposable KAORI Wire Fixture","-keyout",str(tls/"ca.key"),"-out",str(tls/"ca.crt")])
            certificate(tls,"postgresql")
            certificate(tls,"secret-store")
            password=secrets.token_hex(24)
            pg_input=folder/"pg-input"
            pg_input.mkdir(mode=0o700)
            for source,destination in ((tls/"postgresql.key","server.key"),(tls/"postgresql.crt","server.crt")):
                protected_write(pg_input/destination,source.read_bytes())
            protected_write(pg_input/"password",password.encode())
            bao_input=folder/"bao-input"
            bao_input.mkdir(mode=0o700)
            for source,destination in ((tls/"secret-store.key","server.key"),(tls/"secret-store.crt","server.crt"),(tls/"ca.crt","ca.crt")):
                protected_write(bao_input/destination,source.read_bytes())
            recipient_dir=bao_input/"installer-custody"
            recipient_dir.mkdir(mode=0o700)
            fingerprints=[]
            homes=[]
            for index,path in enumerate(admission.RECIPIENT_PATHS,1):
                home=holders/str(index)
                home.mkdir(mode=0o700)
                homes.append(home)
                label="Disposable wire fixture "+str(index)
                gpg(home,"--pinentry-mode","loopback","--passphrase","","--quick-generate-key",label,"rsa2048","encr","0")
                lines=gpg(home,"--with-colons","--list-keys",label).decode("ascii").splitlines()
                fingerprint=next(line.split(":")[9] for line in lines if line.startswith("fpr:"))
                fingerprints.append(fingerprint)
                protected_write(recipient_dir/Path(path).name,gpg(home,"--export",fingerprint))
            config=(
                'ui = false\ndisable_mlock = true\n'
                'listener "tcp" {\n  address = "0.0.0.0:8200"\n'
                '  tls_cert_file = "'+CA.replace("ca.crt","server.crt")+'"\n'
                '  tls_key_file = "'+CA.replace("ca.crt","server.key")+'"\n}\n'
                'storage "postgresql" {\n  connection_url = "postgresql://fixture:'+password+
                '@postgresql:5432/fixture?sslmode=verify-full&sslrootcert='+CA+'"\n}\n'
                'api_addr = "https://secret-store:8200"\n'
            )
            protected_write(bao_input/"fixture.hcl",config.encode())
            network=run(["docker","network","create","--internal","--label",LABEL+"="+nonce,name])[0].decode().strip()
            if not re.fullmatch(r"[a-f0-9]{64}",network) or inspect_resource("network",network,nonce).get("Internal") is not True:
                raise _deny()
            common=["docker","run","-d","--pull","never","--label",LABEL+"="+nonce,"--network",name,
                "--restart","no","--security-opt","no-new-privileges:true"]
            pg=run([*common,"--name",name+"-pg","--network-alias","postgresql","--tmpfs","/var/lib/postgresql/data:rw,nosuid,nodev",
                "--tmpfs","/tmp/fixture-pg:rw,nosuid,nodev","--mount",f"type=bind,source={pg_input},target=/run/fixture-pg,readonly",
                "-e","POSTGRES_USER=fixture","-e","POSTGRES_DB=fixture","-e","POSTGRES_PASSWORD_FILE=/run/fixture-pg/password",
                "--entrypoint","sh",PG,"-ec",
                "cp /run/fixture-pg/server.* /tmp/fixture-pg/; chown postgres:postgres /tmp/fixture-pg/server.*; chmod 600 /tmp/fixture-pg/server.key; exec docker-entrypoint.sh postgres -c ssl=on -c ssl_cert_file=/tmp/fixture-pg/server.crt -c ssl_key_file=/tmp/fixture-pg/server.key"])[0].decode().strip()
            def pg_ready():
                check_container(pg,nonce,PG,name)
                run(["docker","exec",pg,"pg_isready","-U","fixture","-d","fixture"])
                return True
            wait_ready(pg_ready,time.monotonic()+60)
            bao=run([*common,"--name",name+"-bao","--network-alias","secret-store","--cap-drop","ALL",
                "--user",f"{os.getuid()}:{os.getgid()}","--mount",f"type=bind,source={bao_input},target=/openbao/config/tls,readonly",
                "--entrypoint","bao",BAO,"server","-config=/openbao/config/tls/fixture.hcl"])[0].decode().strip()
            def virgin():
                check_container(bao,nonce,BAO.rsplit("@",1)[1],name)
                observed,rc=status(bao)
                if rc!=2 or observed.get("initialized") is not False or observed.get("sealed") is not True or observed.get("storage_type")!="postgresql":
                    raise _deny()
                return True
            wait_ready(virgin,time.monotonic()+60)
            if supervised:
                from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised_lab
                operator=run([*common,"--name",name+"-operator","--network-alias","operator-witness","--read-only","--cap-drop","ALL",
                    "--entrypoint","sleep",supervised_lab.OPERATOR_IMAGE,"600" if unseal else "240"])[0].decode().strip()
                supervised_lab.run_lab(folder=folder,nonce=nonce,provider=bao,provider_image=BAO.rsplit("@",1)[1],
                    database=pg,database_image=PG,operator=operator,operator_image=supervised_lab.OPERATOR_IMAGE,
                    fingerprints=fingerprints,recipient_dir=recipient_dir,ca=tls/"ca.crt",unseal_homes=homes if unseal else None)
                return
            # Fixture-only provider wire inspection. No production capture
            # durability or external native authority is asserted.
            raw,_=run(["docker","exec",bao,"env","BAO_ADDR=https://secret-store:8200","BAO_CACERT="+CA,
                "BAO_MAX_RETRIES=0","bao","operator","init","-key-shares=5","-key-threshold=3","-format=json",
                "-pgp-keys="+",".join(admission.RECIPIENT_PATHS[:5]),"-root-token-pgp-key="+admission.RECIPIENT_PATHS[5]],timeout=90)
            # Parser only consumes the bound six recipient fingerprints.
            target=custody.CustodyTarget(None,public,tuple(fingerprints),custody.observe_directory(public))  # fixture parser only
            packets=executor.parse_encrypted_init_output(raw,target)
            print("DISPOSABLE_PROVIDER_ENCRYPTED_OUTPUT=PASS; six qualified ciphertext packets; no plaintext displayed")
            quorum_nonce=None
            for ordinal,slot in enumerate((2,4,5),1):
                material=bytearray(gpg(homes[slot-1],"--decrypt",raw=packets[slot-1]))
                try:
                    if re.fullmatch(rb"[0-9a-f]{66}",material) is None:
                        print("DISPOSABLE_PROVIDER_SHARE_REPRESENTATION=UNQUALIFIED")
                        raise _deny()
                    frame=executor.native_unseal_frame(material)
                    if ordinal==1:
                        print("DISPOSABLE_PROVIDER_SHARE_REPRESENTATION=PASS; lower-hex-66 normalized in protected memory")
                    try:
                        run(["docker","exec","-i",bao,"env","BAO_ADDR=https://secret-store:8200","BAO_CACERT="+CA,
                            "BAO_MAX_RETRIES=0","bao","write","-format=json","sys/unseal","-"],data=frame)
                    finally:
                        frame[:]=b"\0"*len(frame)
                finally:
                    material[:]=b"\0"*len(material)
                observed,rc=status(bao)
                if (observed.get("initialized") is not True or observed.get("t")!=3 or observed.get("n")!=5
                        or observed.get("type")!="shamir" or observed.get("storage_type")!="postgresql"):
                    raise _deny()
                from uuid import UUID
                if ordinal<3:
                    candidate=observed.get("nonce")
                    if (rc!=2 or observed.get("progress")!=ordinal or observed.get("sealed") is not True
                            or str(UUID(candidate))!=candidate or (quorum_nonce is not None and quorum_nonce!=candidate)):
                        raise _deny()
                    quorum_nonce=candidate
                elif (rc!=0 or observed.get("sealed") is not False or observed.get("progress")!=0
                      or observed.get("nonce")!="" or str(UUID(observed.get("cluster_id")))!=observed.get("cluster_id")):
                    raise _deny()
            print("DISPOSABLE_PROVIDER_WIRE_UNSEAL=PASS; three original share slots; no live KAORI installation")
        finally:
            try:
                for home in holders.iterdir():
                    subprocess.run(["/usr/bin/gpgconf","--homedir",str(home),"--kill","all"],
                        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=10,check=False)
            finally:
                cleanup_fixture(nonce)


def main():
    parser=argparse.ArgumentParser()
    modes=parser.add_mutually_exclusive_group()
    modes.add_argument("--execute-disposable-provider",action="store_true")
    modes.add_argument("--prepare-supervised-provider",action="store_true")
    modes.add_argument("--execute-supervised-provider",action="store_true")
    modes.add_argument("--execute-supervised-unseal",action="store_true")
    args=parser.parse_args()
    if args.execute_disposable_provider:
        fixture()
    elif args.execute_supervised_unseal:
        from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised_lab
        supervised_lab.prepare_only()
        fixture(supervised=True,unseal=True)
    elif args.execute_supervised_provider:
        from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised_lab
        supervised_lab.prepare_only()
        fixture(supervised=True)
    elif args.prepare_supervised_provider:
        from tests.integrations import fresh_supervised_provider_fixture_5636 as supervised_lab
        supervised_lab.prepare_only()
        print("DISPOSABLE_SUPERVISED_PREPARE=PASS; pinned images, host cryptography and canonical daemon; no resources created")
    else:
        image_ready()
        print("DISPOSABLE_PROVIDER_PREPARE=PASS; pinned local images and tools; no resources created")


if __name__=="__main__":
    try:
        main()
    except Exception:
        raise SystemExit("DISPOSABLE_PROVIDER_FIXTURE=HOLD; no live target authorized") from None
