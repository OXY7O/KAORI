#!/usr/bin/env bash
# Local-only OpenBao qualification. No installed instance or external networking.
set -euo pipefail
umask 077
root=$(git rev-parse --show-toplevel)
cd "$root"
runner=${KAORI_QA_WORKSPACE_IMAGE:?Set the existing local KAORI workspace test image}
docker image inspect "$runner" >/dev/null
docker image inspect openbao/openbao:2.7.3 >/dev/null
d=$(mktemp -d /tmp/kaori-ssh-enrollment-XXXXXXXX)
name="${d##*/}"
network="$name-net"
container="$name-bao"
cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  if [[ "$d" == /tmp/kaori-ssh-enrollment-* && -d "$d" ]]; then
    rm -f -- "$d"/tls.key "$d"/tls.crt "$d"/bao.hcl
    rmdir -- "$d"
  fi
}
trap cleanup EXIT
cat > "$d/bao.hcl" <<'EOF'
disable_mlock = true
api_addr = "https://secret-store:8200"
storage "inmem" {}
listener "tcp" {
  address = "0.0.0.0:8200"
  tls_cert_file = "/qa/tls.crt"
  tls_key_file = "/qa/tls.key"
}
audit "file" "kaori-operator" {
  description = "Restricted internal OpenBao audit evidence"
  options {
    file_path = "/openbao/audit/audit.jsonl"
  }
}
EOF
openssl req -new -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=secret-store -addext subjectAltName=DNS:secret-store -keyout "$d/tls.key" -out "$d/tls.crt" >/dev/null 2>&1
chmod 644 "$d/tls.crt"
docker network create --internal "$network" >/dev/null
docker run -d --pull never --network "$network" --network-alias secret-store --name "$container" --user "$(id -u):$(id -g)" --cap-drop=ALL --tmpfs "/openbao/audit:rw,noexec,nosuid,nodev,uid=$(id -u),gid=$(id -g),mode=0700" -v "$d/bao.hcl:/qa/bao.hcl:ro" -v "$d/tls.crt:/qa/tls.crt:ro" -v "$d/tls.key:/qa/tls.key:ro" --entrypoint bao openbao/openbao:2.7.3 server -config=/qa/bao.hcl >/dev/null
sleep 0.5
if [[ $(docker inspect --format '{{.State.Running}}' "$container") != true ]]; then
  docker logs "$container" 2>&1
  exit 1
fi
if ! docker run --rm --pull never --user 1000:1000 --network "$network" --read-only --cap-drop=ALL --security-opt=no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,nodev -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/src -v "$root:/src:ro" -v "$d/tls.crt:/qa-ca.pem:ro" --entrypoint python "$runner" /src/scripts/native_ssh_enrollment_smoke.py; then
  docker inspect --format 'Disposable server: {{.State.Status}} / exit {{.State.ExitCode}}' "$container"
  exit 1
fi
