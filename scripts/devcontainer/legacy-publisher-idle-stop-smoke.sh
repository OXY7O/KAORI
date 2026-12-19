#!/usr/bin/env bash
# Exercise idle restart of the old immutable publisher. Only a fixture is signalled.
set -euo pipefail
umask 077
[[ "$(id -u)" != 0 ]]
image=${KAORI_QA_LEGACY_PUBLISHER_IMAGE:?Supply the verified cached publisher image ID}
source_sha=${KAORI_QA_INSTALLED_SOURCE:?Supply the reviewed installed Git source}
[[ "$image" =~ ^sha256:[a-f0-9]{64}$ && "$source_sha" =~ ^[a-f0-9]{40}$ ]]
expected=$(git show "$source_sha:scripts/inventory_native_publish.py" | sha256sum | cut -d' ' -f1)
work=$(mktemp -d /tmp/kaori-publisher-idle-qa.XXXXXXXX)
container="kaori-publisher-idle-qa-$(cat /proc/sys/kernel/random/uuid)"
cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  [[ "$work" == /tmp/kaori-publisher-idle-qa.* ]] && rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
mkdir -m 0750 "$work/socket"
cat > "$work/listener.py" <<'PY'
from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from scripts import inventory_native_publish as publisher

assert os.getpid() == 1
assert hashlib.sha256(Path(publisher.__file__).read_bytes()).hexdigest() == sys.argv[1]
publisher.handoff.SOCKET_PATH = Path("/qa/socket/publisher.sock")
scope = SimpleNamespace(writer_uid=os.geteuid())
publisher.handoff.publisher_scope = lambda: scope
publisher.create_publisher_app = lambda: SimpleNamespace(app_context=nullcontext)
publisher.db = SimpleNamespace(
    engine=SimpleNamespace(connect=lambda: nullcontext(SimpleNamespace(
        connection=SimpleNamespace(cursor=lambda: nullcontext(object()))
    )))
)
publisher.runtime_guard = lambda _: None
publisher.publisher_transport = lambda _: object()
publisher.handoff.serve_one = lambda *_a, **_kw: (_ for _ in ()).throw(
    RuntimeError("The idle rehearsal must not accept a publication")
)
sys.argv = [sys.argv[0]]
publisher.main()
PY
marker="$work/socket/216d21d0-756a-4bf9-aa55-f5b75d2697cd.attempted"
printf 'attempted\n' > "$marker"
before=$(sha256sum "$marker")
docker run -d --pull never --network none --read-only --name "$container" --restart no \
  --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  -e APP_ENV=production -e INTEGRATION_OPENBAO_CA_BUNDLE=/qa/synthetic-ca \
  -e PYTHONDONTWRITEBYTECODE=1 -e PYTHONPATH=/workspace/kaori -w /workspace/kaori \
  -v "$work/listener.py:/qa/listener.py:ro" -v "$work/socket:/qa/socket" \
  --entrypoint python "$image" -B /qa/listener.py "$expected" >/dev/null
for cycle in 1 2; do
  for _ in {1..80}; do
    [[ "$(docker inspect --format '{{.State.Running}}' "$container")" = true ]]
    [[ -S "$work/socket/publisher.sock" ]] && break
    sleep .25
  done
  [[ -S "$work/socket/publisher.sock" ]]
  # No client was attached. SIGINT is NOT a drain mechanism for in-flight work.
  docker kill --signal=SIGINT "$container" >/dev/null
  [[ "$(timeout 12 docker wait "$container")" = 130 ]]
  [[ ! -e "$work/socket/publisher.sock" && "$(sha256sum "$marker")" = "$before" ]]
  if [[ "$cycle" = 1 ]]; then docker start "$container" >/dev/null; fi
done
echo 'PASS: cached legacy image stopped idle, cleaned its own socket, restarted the same container and preserved its attempt marker'
