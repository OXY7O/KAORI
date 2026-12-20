#!/usr/bin/env bash
# Exact-image Docker Compose rehearsal. No live target, secrets, ports or writes.
set -euo pipefail
umask 077
[[ "$(id -u)" != 0 ]]
old_source=${KAORI_QA_INSTALLED_SOURCE:?}
candidate_source=${KAORI_QA_TRANSITION_SOURCE:?}
old_image=${KAORI_QA_LEGACY_PUBLISHER_IMAGE:?}
candidate_image=${KAORI_QA_WORKSPACE_IMAGE:?}
[[ "$old_source" =~ ^[a-f0-9]{40}$ && "$candidate_source" =~ ^[a-f0-9]{40}$ &&
   "$old_image" =~ ^sha256:[a-f0-9]{64}$ && "$candidate_image" =~ ^sha256:[a-f0-9]{64}$ &&
   "$old_image" != "$candidate_image" && "$old_source" != "$candidate_source" ]]
git merge-base --is-ancestor "$old_source" "$candidate_source"
[[ "$(docker image inspect -f '{{.Id}}' "$old_image")" = "$old_image" &&
   "$(docker image inspect -f '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$candidate_image")" = "$candidate_image $candidate_source" ]]
work=$(mktemp -d /tmp/kaori-image-switch-qa.XXXXXXXX)
suffix=${work##*.}
project="kaori-img-switch-qa-${suffix,,}"
export FIXTURE_UID="$(id -u)" FIXTURE_GID="$(id -g)"
export FIXTURE_IMAGE="$old_image" FIXTURE_WORKSPACE_HASH=unset FIXTURE_PUBLISHER_HASH=unset
compose=(docker compose --project-name "$project" --project-directory "$work" -f "$work/compose.yml")
cleanup() {
  "${compose[@]}" down >/dev/null 2>&1 || true
  [[ "$work" == /tmp/kaori-image-switch-qa.* ]] && rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
mkdir -m 0750 "$work/socket"
cat > "$work/compose.yml" <<'YAML'
x-sandbox: &sandbox
  image: ${FIXTURE_IMAGE:?}
  pull_policy: never
  user: "${FIXTURE_UID:?}:${FIXTURE_GID:?}"
  network_mode: none
  read_only: true
  working_dir: /workspace/kaori
  restart: "no"
  cap_drop: [ALL]
  security_opt: [no-new-privileges:true]
  tmpfs: ["/tmp:rw,noexec,nosuid,nodev,size=32m"]
  environment:
    APP_ENV: production
    PYTHONPATH: /workspace/kaori
    PYTHONDONTWRITEBYTECODE: "1"
    INTEGRATION_OPENBAO_CA_BUNDLE: /qa/synthetic-ca
services:
  workspace:
    <<: *sandbox
    entrypoint: [python, -B, /qa/fixture.py, workspace, "${FIXTURE_WORKSPACE_HASH:?}"]
    volumes: ["./fixture.py:/qa/fixture.py:ro", "./socket:/qa/socket:ro"]
  native-inventory-publisher:
    <<: *sandbox
    entrypoint: [python, -B, /qa/fixture.py, publisher, "${FIXTURE_PUBLISHER_HASH:?}"]
    volumes: ["./fixture.py:/qa/fixture.py:ro", "./socket:/qa/socket"]
YAML
cat > "$work/fixture.py" <<'PY'
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import signal
import sys
from types import SimpleNamespace

role, expected = sys.argv[1:]
assert os.getpid() == 1
source = {"workspace": "app/infrastructure_automation/host_routes.py",
          "publisher": "scripts/inventory_native_publish.py"}[role]
assert hashlib.sha256(Path(source).read_bytes()).hexdigest() == expected
if role == "workspace":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print("EXACT_WORKSPACE_SOURCE=PASS", flush=True)
    while True:
        signal.pause()

from scripts import inventory_native_publish as publisher

publisher.handoff.SOCKET_PATH = Path("/qa/socket/publisher.sock")
scope = SimpleNamespace(writer_uid=os.geteuid())
publisher.handoff.publisher_scope = lambda: scope
publisher.create_publisher_app = lambda: SimpleNamespace(app_context=nullcontext)
publisher.db = SimpleNamespace(
    engine=SimpleNamespace(connect=lambda: nullcontext(SimpleNamespace(
        connection=SimpleNamespace(cursor=lambda: nullcontext(object()))))))
publisher.runtime_guard = lambda _: None
publisher.publisher_transport = lambda _: object()


def reject_dispatch(*_args, **_kwargs):
    print("UNEXPECTED_FIXTURE_DISPATCH", file=sys.stderr, flush=True)
    raise SystemExit(90)


publisher.handoff.serve_one = reject_dispatch
sys.argv = [sys.argv[0]]
publisher.main()
PY
marker="$work/socket/79918818-5a87-48d1-8a55-b41d6ba330a2.attempted"
printf '%s\n' 'synthetic attempt; never republish' > "$marker"
attempt_before=$(stat -c '%d:%i:%a:%s:%Y' "$marker")
content_before=$(sha256sum "$marker")

use_image() {
  FIXTURE_IMAGE="$1"
  FIXTURE_WORKSPACE_HASH=$(git show "$2:app/infrastructure_automation/host_routes.py" | sha256sum | cut -d ' ' -f 1)
  FIXTURE_PUBLISHER_HASH=$(git show "$2:scripts/inventory_native_publish.py" | sha256sum | cut -d ' ' -f 1)
}
id() { "${compose[@]}" ps -aq "$1"; }
assert_running() {
  local cid="$1" service="$2"
  [[ "$cid" =~ ^[a-f0-9]{12,64}$ ]]
  [[ "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{.Image}} {{.HostConfig.NetworkMode}}' "$cid")" =       "$project $service running $FIXTURE_IMAGE none" ]]
}
wait_workspace() {
  local cid="$1"
  for _ in {1..80}; do
    assert_running "$cid" workspace
    if docker logs "$cid" 2>&1 | grep -Fxq EXACT_WORKSPACE_SOURCE=PASS; then return; fi
    sleep .25
  done
  return 1
}
wait_publisher() {
  local cid="$1"
  for _ in {1..80}; do
    assert_running "$cid" native-inventory-publisher
    if [[ -S "$work/socket/publisher.sock" ]]; then return; fi
    sleep .25
  done
  return 1
}
unchanged_attempt() {
  [[ "$(stat -c '%d:%i:%a:%s:%Y' "$marker")" = "$attempt_before" &&
     "$(sha256sum "$marker")" = "$content_before" ]]
}
stop_publisher() {
  local cid="$1" sig="$2" expected="$3"
  assert_running "$cid" native-inventory-publisher
  docker kill --signal="$sig" "$cid" >/dev/null
  [[ "$(timeout 12 docker wait "$cid")" = "$expected" && ! -e "$work/socket/publisher.sock" ]]
  unchanged_attempt
}

use_image "$old_image" "$old_source"
"${compose[@]}" up -d --no-build --pull never >/dev/null
old_workspace=$(id workspace)
old_publisher=$(id native-inventory-publisher)
wait_workspace "$old_workspace"
wait_publisher "$old_publisher"
stop_publisher "$old_publisher" SIGINT 130
"${compose[@]}" stop -t 10 workspace >/dev/null

use_image "$candidate_image" "$candidate_source"
"${compose[@]}" up -d --no-build --pull never --no-deps --force-recreate workspace >/dev/null
new_workspace=$(id workspace)
[[ "$new_workspace" != "$old_workspace" ]]
wait_workspace "$new_workspace"
[[ "$(id native-inventory-publisher)" = "$old_publisher" && ! -S "$work/socket/publisher.sock" ]]
"${compose[@]}" up -d --no-build --pull never --no-deps --force-recreate native-inventory-publisher >/dev/null
new_publisher=$(id native-inventory-publisher)
[[ "$new_publisher" != "$old_publisher" ]]
wait_publisher "$new_publisher"
unchanged_attempt
echo 'PASS: workspace and idle publisher recreated on the exact candidate; attempt unchanged and no Publish'

stop_publisher "$new_publisher" SIGTERM 0
"${compose[@]}" stop -t 10 workspace >/dev/null
use_image "$old_image" "$old_source"
"${compose[@]}" up -d --no-build --pull never --no-deps --force-recreate workspace >/dev/null
wait_workspace "$(id workspace)"
[[ "$(id native-inventory-publisher)" = "$new_publisher" &&
   "$(docker inspect -f '{{.State.Status}}' "$new_publisher")" = exited &&
   ! -e "$work/socket/publisher.sock" ]]
unchanged_attempt
echo 'PASS: original workspace image recreated; publisher remained stopped and attempt unchanged'
