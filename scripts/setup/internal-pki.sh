#!/usr/bin/env bash
# Shared, short-lived private PKI for native fresh installation.
set +x
set +a
set -Eeuo pipefail
umask 077
[[ $# -eq 6 || ( $# -eq 7 && "$7" = --managed-issuer ) ]] || exit 2
project="$1" ca_dir="$2" pg_dir="$3" pg_dns="$4" bao_dir="$5" proxy_dir="$6"
proxy_scopes=(registration checkpoint)
if [[ $# -eq 7 ]]; then
  [[ "$project" =~ ^kaori-dev-fresh-vscode-[a-f0-9]{16}$ && "$pg_dns" = db ]] || exit 2
  proxy_scopes+=(issuer-owner issuer-checker issuer-possession)
fi
[[ ( "$project" =~ ^kaori-dev-fresh-[a-z0-9][a-z0-9-]{0,23}$ ||
     "$project" =~ ^kaori-app-uat-[a-z0-9]+(-[a-z0-9]+)*$ ||
     "$project" = kaori-app-cloud ) && ${#project} -le 48 ]] || exit 2
# The first-party Cloud path is the exact bundled target only.
if [[ "$project" = kaori-app-cloud ]]; then
  [[ "$pg_dir" != - && "$pg_dns" = postgres ]] || exit 2
fi
[[ ( "$pg_dir" = - && "$pg_dns" = - ) ||
   ( "$pg_dir" != - && ( "$pg_dns" = db || "$pg_dns" = postgres ) ) ]] || exit 2
# All outputs must be new. The callers own parent-directory isolation.
mkdir -m 0700 -- "$ca_dir" "$bao_dir" "$proxy_dir"
if [[ "$pg_dir" != - ]]; then mkdir -m 0700 -- "$pg_dir"; fi
ca_subject="$project local UAT CA"
if [[ "$project" = kaori-app-cloud ]]; then ca_subject="$project internal CA"; fi
openssl req -x509 -newkey rsa:3072 -nodes -sha256 -days 30 \
  -subj "/CN=$ca_subject" \
  -addext 'basicConstraints=critical,CA:TRUE' \
  -addext 'keyUsage=critical,keyCertSign,cRLSign' \
  -keyout "$ca_dir/ca.key" -out "$ca_dir/ca.crt" >/dev/null 2>&1
chmod 0600 "$ca_dir/ca.key"
issue_server() {
  local dns="$1" dir="$2"
  openssl req -new -newkey rsa:3072 -nodes -subj "/CN=$dns" \
    -keyout "$dir/server.key" -out "$ca_dir/$dns.csr" >/dev/null 2>&1
  printf 'subjectAltName=DNS:%s\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' \
    "$dns" > "$ca_dir/$dns.ext"
  openssl x509 -req -sha256 -days 14 -in "$ca_dir/$dns.csr" \
    -CA "$ca_dir/ca.crt" -CAkey "$ca_dir/ca.key" -CAcreateserial \
    -extfile "$ca_dir/$dns.ext" -out "$dir/server.crt" >/dev/null 2>&1
  openssl verify -purpose sslserver -verify_hostname "$dns" -CAfile "$ca_dir/ca.crt" "$dir/server.crt" >/dev/null
  cp "$ca_dir/ca.crt" "$dir/ca.crt"
  chmod 0600 "$dir/server.key"
}
if [[ "$pg_dir" != - ]]; then issue_server "$pg_dns" "$pg_dir"; fi
issue_server secret-store "$bao_dir"
for scope in "${proxy_scopes[@]}"; do
  dir="$proxy_dir/$scope"
  mkdir -m 0700 -- "$dir"
  openssl req -new -newkey rsa:3072 -nodes -subj "/CN=$project-$scope" \
    -keyout "$dir/client.key" -out "$ca_dir/$scope.csr" >/dev/null 2>&1
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=clientAuth\n' > "$ca_dir/$scope.ext"
  openssl x509 -req -sha256 -days 14 -in "$ca_dir/$scope.csr" \
    -CA "$ca_dir/ca.crt" -CAkey "$ca_dir/ca.key" -CAcreateserial \
    -extfile "$ca_dir/$scope.ext" -out "$dir/client.crt" >/dev/null 2>&1
  openssl verify -purpose sslclient -CAfile "$ca_dir/ca.crt" "$dir/client.crt" >/dev/null
  cp "$ca_dir/ca.crt" "$dir/ca.crt"
  chmod 0600 "$dir/client.key"
  chmod 0644 "$dir/client.crt" "$dir/ca.crt"
done
