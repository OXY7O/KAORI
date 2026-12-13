"""Same-digest native stable receipt transformation contracts (#5117)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RELEASE_STATE = ROOT / 'deploy/server/release-state.sh'
IMAGE = 'ghcr.io/oxy7o/kaori@sha256:' + 'a' * 64
SHA = 'b' * 40
DATE = '2026-12-12T13:48:29.123456789Z'
RC = 'v0.3.0-rc.27'
STABLE = '0.3.0'


def receipt_text(version: str = '0.3.0-rc.27') -> str:
    return f'KAORI_IMAGE={IMAGE}\nAPP_VERSION={version}\nAPP_BUILD_SHA={SHA}\nAPP_BUILD_DATE={DATE}\n'


def render(receipt: Path, identity: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            'bash',
            '-c',
            'set -Eeuo pipefail; source "$1"; shift; render_native_stable_release_receipt "$@"',
            'bash',
            str(RELEASE_STATE),
            str(receipt),
            *identity,
        ],
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )


def test_same_digest_stable_receipt_is_rendered_without_mutating_source(tmp_path: Path) -> None:
    receipt = tmp_path / 'candidate-release.env'
    receipt.write_text(receipt_text(), encoding='utf-8')
    result = render(receipt, [IMAGE, SHA, RC, STABLE, DATE])
    assert result.returncode == 0, result.stderr
    assert result.stdout == receipt_text(STABLE)
    assert receipt.read_text(encoding='utf-8') == receipt_text()
    assert list(tmp_path.iterdir()) == [receipt]


@pytest.mark.parametrize(
    ('index', 'value'),
    [
        (0, 'ghcr.io/oxy7o/kaori@sha256:' + 'c' * 64),
        (0, 'docker.io/oxy7o/kaori@sha256:' + 'a' * 64),
        (1, 'd' * 40),
        (2, 'v0.3.0-rc.26'),
        (2, 'v0.3.0'),
        (3, '0.4.0'),
        (3, '0.03.0'),
        (3, '0.3.0-rc.27'),
        (4, '2026-12-13T00:00:00Z'),
        (4, DATE + '\\nAPP_VERSION=0.3.0'),
    ],
)
def test_foreign_or_malformed_identity_emits_no_receipt(tmp_path: Path, index: int, value: str) -> None:
    receipt = tmp_path / 'candidate-release.env'
    receipt.write_text(receipt_text(), encoding='utf-8')
    identity = [IMAGE, SHA, RC, STABLE, DATE]
    identity[index] = value
    result = render(receipt, identity)
    assert result.returncode != 0
    assert not result.stdout
    assert receipt.read_text(encoding='utf-8') == receipt_text()


@pytest.mark.parametrize('fault', ['duplicate', 'extra', 'missing', 'stable', 'symlink', 'absent'])
def test_noncanonical_candidate_receipt_is_rejected(tmp_path: Path, fault: str) -> None:
    receipt = tmp_path / 'candidate-release.env'
    content = receipt_text()
    if fault == 'duplicate':
        content += 'APP_VERSION=0.3.0-rc.27\n'
    elif fault == 'extra':
        content += 'EXTRA=value\n'
    elif fault == 'missing':
        content = content.split('APP_BUILD_DATE=')[0]
    elif fault == 'stable':
        content = receipt_text(STABLE)
    if fault == 'symlink':
        original = tmp_path / 'original'
        original.write_text(content, encoding='utf-8')
        receipt.symlink_to(original)
    elif fault != 'absent':
        receipt.write_text(content, encoding='utf-8')
    result = render(receipt, [IMAGE, SHA, RC, STABLE, DATE])
    assert result.returncode != 0
    assert not result.stdout
    if fault != 'absent':
        assert receipt.read_text(encoding='utf-8') == content


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'wrong-project',
        'wrong-stable',
        'wrong-rc',
        'wrong-source',
        'wrong-image',
        'wrong-main',
        'wrong-profile',
        'wrong-cluster',
        'wrong-checkpoint',
        'wrong-run',
        'wrong-attempt',
        'foreign-evidence',
        'dev-policy',
        'extra-line',
        'symlink',
        'public-mode',
        'hardlink',
        'missing',
    ],
)
def test_production_intent_matches_private_exact_admission(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
policy="$2"
fault="$3"
project=kaori-app-cloud
sha=$(printf 'a%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'b%.0s' {1..64})
version=v0.3.0-rc.27
stable=0.3.0
main=$(printf 'c%.0s' {1..40})
profile=$(printf 'd%.0s' {1..64})
cluster=12345678-1234-1234-1234-123456789abc
checkpoint=$(printf 'e%.0s' {1..64})
run=1234
attempt=1
evidence=https://github.com/OXY7O/KAORI/issues/6295#issuecomment-1234
original=$(native_cloud_stable_intent_identity "$stable" "$main" "$checkpoint" "$run" "$attempt")
[[ "$original" = "production $project $sha $image $version $stable $main $profile $cluster $checkpoint $run $attempt" ]]
(umask 077; printf '%s %s\n' "$original" "$evidence" > "$policy")
case "$fault" in
  valid) ;;
  wrong-project) project=kaori-app-uat-test ;;
  wrong-stable) stable=0.4.0 ;;
  wrong-rc) version=v0.3.0-rc.26 ;;
  wrong-source) sha=$(printf 'f%.0s' {1..40}) ;;
  wrong-image) image=ghcr.io/oxy7o/kaori@sha256:$(printf 'f%.0s' {1..64}) ;;
  wrong-main) main=$(printf 'f%.0s' {1..40}) ;;
  wrong-profile) profile=$(printf 'f%.0s' {1..64}) ;;
  wrong-cluster) cluster=12345678-1234-1234-1234-123456789abd ;;
  wrong-checkpoint) checkpoint=$(printf 'f%.0s' {1..64}) ;;
  wrong-run) run=1235 ;;
  wrong-attempt) attempt=2 ;;
  foreign-evidence) evidence=https://github.com/OXY7O/KAORI/issues/1#issuecomment-1234 ;;
  dev-policy) printf '%s %s %s %s\n' "$profile" "$profile" "$cluster" "$evidence" > "$policy" ;;
  extra-line) printf '\n' >> "$policy" ;;
  symlink) mv "$policy" "$policy.real"; ln -s "$policy.real" "$policy" ;;
  public-mode) chmod 644 "$policy" ;;
  hardlink) ln "$policy" "$policy.link" ;;
  missing) rm "$policy" ;;
  *) exit 99 ;;
esac
expected=$(native_cloud_stable_intent_identity "$stable" "$main" "$checkpoint" "$run" "$attempt") || exit 1
verify_native_cloud_stable_admission_file "$policy" "$expected" "$evidence" || exit 1
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-intent',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path / 'admission'),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


def test_pending_stable_transition_blocks_existing_entrypoints() -> None:
    server = ROOT / 'deploy/server'
    lifecycle = (server / 'native-lifecycle.sh').read_text(encoding='utf-8')
    dispatcher = (server / 'native-cloud-delivery.sh').read_text(encoding='utf-8')
    upgrade = (server / 'native-upgrade.sh').read_text(encoding='utf-8')
    marker = 'native-stable-transition-pending'
    assert lifecycle.index('flock -n 8') < lifecycle.index(marker)
    assert lifecycle.index(marker) < lifecycle.index('require_qualified()')
    assert dispatcher.count(marker) == 2
    transition = upgrade.split('begin_native_cloud_stable_transition() {', 1)[1].split('\n}\n', 1)[0]
    assert transition.index('flock -n 8') < transition.index('require_qualified')
    assert transition.index('verify_native_cloud_stable_admission_file') < transition.index('record ')
    assert 'native-cloud-stable-admission' in transition
    assert 'native-cloud-upgrade-admission' not in transition
    assert 'rm --' not in transition
    assert 'begin_native_cloud_stable_transition' not in lifecycle + dispatcher


@pytest.mark.parametrize(
    'fault', ['valid', 'rc-profile', 'config-drift', 'stable-digest', 'stable-date', 'stable-mode']
)
def test_stable_qualification_rebinds_only_receipt(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
source "$2"
root="$3"
fault="$4"
umask 077
project=kaori-app-cloud
sha=$(printf 'b%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'a%.0s' {1..64})
cluster=12345678-1234-1234-1234-123456789abc
APP_BUILD_DATE=2026-12-12T13:48:29Z
KAORI_DEPLOY_ENV_FILE="$root/deploy.env"
KAORI_APP_ENV_FILE="$root/app.env"
KAORI_NATIVE_STARTUP_ENV_FILE="$root/native-startup.env"
KAORI_RELEASE_ENV_FILE="$root/candidate-release.env"
for file in "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE"; do
  echo fixture > "$file"
done
printf 'KAORI_IMAGE=%s\nAPP_VERSION=0.3.0-rc.27\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' \
  "$image" "$sha" "$APP_BUILD_DATE" > "$KAORI_RELEASE_ENV_FILE"
old_profile=$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" \
  "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)
cp "$KAORI_RELEASE_ENV_FILE" "$root/rc.env"
printf '%s %s %s %s %s\n' "$project" "$sha" "$image" "$old_profile" "$cluster" > "$root/rc-qualified"
render_native_stable_release_receipt "$root/rc.env" "$image" "$sha" v0.3.0-rc.27 0.3.0 "$APP_BUILD_DATE" > "$KAORI_RELEASE_ENV_FILE"
case "$fault" in
  valid) ;;
  rc-profile) sed -i "s/$old_profile/$(printf 'f%.0s' {1..64})/" "$root/rc-qualified" ;;
  config-drift) echo changed >> "$KAORI_APP_ENV_FILE" ;;
  stable-digest) sed -i "s/$(printf 'a%.0s' {1..64})/$(printf 'f%.0s' {1..64})/" "$KAORI_RELEASE_ENV_FILE" ;;
  stable-date) sed -i 's/2026-12-12/2026-12-13/' "$KAORI_RELEASE_ENV_FILE" ;;
  stable-mode) chmod 644 "$KAORI_RELEASE_ENV_FILE" ;;
  *) exit 99 ;;
esac
expected=$(sha256sum "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE" \
  "$KAORI_RELEASE_ENV_FILE" | sha256sum | cut -d ' ' -f1)
result=$(render_native_cloud_stable_qualification "$root/rc.env" "$root/rc-qualified" v0.3.0-rc.27 0.3.0) || exit 1
[[ "$result" = "$project $sha $image $expected $cluster" ]]
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-qualification',
            str(RELEASE_STATE),
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


@pytest.mark.parametrize('fault', ['valid', 'payload', 'extra', 'symlink', 'manifest', 'mode', 'hardlink'])
def test_stable_archive_integrity_rejects_noncanonical_inventory(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
directory="$2/archive"
fault="$3"
umask 077
mkdir -m 700 "$directory"
printf '%s\n' payload > "$directory/source-binding"
printf '%s\n' checkpoint > "$directory/checkpoint-format"
(cd "$directory"; sha256sum source-binding checkpoint-format > SHA256SUMS)
digest=$(sha256sum "$directory/SHA256SUMS" | cut -d ' ' -f1)
case "$fault" in
  valid) ;;
  payload) echo changed >> "$directory/source-binding" ;;
  extra) echo extra > "$directory/extra" ;;
  symlink) mv "$directory/source-binding" "$2/real"; ln -s "$2/real" "$directory/source-binding" ;;
  manifest) printf '%s\n' '../outside' > "$directory/SHA256SUMS" ;;
  mode) chmod 644 "$directory/checkpoint-format" ;;
  hardlink) ln "$directory/source-binding" "$2/link" ;;
  *) exit 99 ;;
esac
verify_native_cloud_stable_archive "$directory" "$digest" source-binding checkpoint-format || exit 1
"""
    result = subprocess.run(
        ['bash', '-c', script, 'archive', str(ROOT / 'deploy/server/native-upgrade.sh'), str(tmp_path), fault],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


def test_stable_recovery_lineage_is_distinct_and_lock_path_is_exact() -> None:
    source = (ROOT / 'deploy/server/native-upgrade.sh').read_text(encoding='utf-8')
    begin = source.split('begin_native_cloud_stable_transition() {', 1)[1].split('\n}\n', 1)[0]
    lineage = source.split('verify_native_cloud_stable_recovery_lineage() {', 1)[1].split('\n}\n', 1)[0]
    assert '/proc/$$/fd/8' in begin
    assert '"$prior_proof" != "$fresh_proof"' in lineage
    assert 'native-cloud-upgrade-history-$prior_proof' in lineage
    assert 'verify_native_cloud_stable_archive "$physical" "$parent_hash"' in lineage
    assert 'verify_native_cloud_stable_archive "$derived" "$fresh_proof"' in lineage
    assert '"$physical/source-binding"' in lineage
    assert 'record ' not in lineage
    assert 'rm --' not in lineage


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'old-proof',
        'old-qualification',
        'source-binding',
        'parent',
        'cluster',
        'config',
        'provider-image',
        'payload',
        'missing-proof',
        'extra-payload',
    ],
)
def test_stable_lineage_requires_distinct_accepted_rc_checkpoint(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
root="$2"
fault="$3"
umask 077
project=kaori-app-cloud
sha=$(printf 'b%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'a%.0s' {1..64})
cluster=12345678-1234-1234-1234-123456789abc
profile=$(printf 'c%.0s' {1..64})
prior=$(printf 'd%.0s' {1..64})
rc_binding="$project $sha $image $profile $cluster"
KAORI_STATE_DIR="$root/state"
KAORI_BACKUP_DIR="$root/backups"
KAORI_APP_ENV_FILE="$root/app.env"
KAORI_POSTGRES_IMAGE=postgres-fixture
KAORI_SECRET_STORE_IMAGE=provider-fixture
KAORI_REDIS_IMAGE=redis-fixture
echo fixture > "$KAORI_APP_ENV_FILE"
history="$KAORI_STATE_DIR/native-cloud-upgrade-history-$prior"
records="$root/records"
physical="$KAORI_BACKUP_DIR/physical-candidate.fixture"
derived="$KAORI_BACKUP_DIR/physical-recovery.fixture"
mkdir -p -m 700 "$history" "$records" "$physical" "$derived"
printf '%s\n' "$rc_binding" > "$history/completed"
cp "$history/completed" "$history/new-qualification"
printf '%s %s\n' "$(printf 'e%.0s' {1..64})" "$prior" > "$history/native-physical-recovery-lineage"
physical_manifest=(checkpoint-format source-binding infrastructure-images startup-versions proxy-fingerprints
  postgres-cluster.tar archive-recovery-catalog.json instance.tar)
checkpoint_manifest_v1=(kaori.dump openbao.dump instance.tar source-project source-sha app-image
  provider-image postgres-image redis-image cluster-id startup-versions app-config.sha256 checkpoint-format)
derived_manifest=("${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json physical-parent.sha256)
for file in "${physical_manifest[@]}"; do echo fixture > "$physical/$file"; done
for file in "${derived_manifest[@]}"; do echo fixture > "$derived/$file"; done
printf '%s\n' native-server-physical-candidate-v1 > "$physical/checkpoint-format"
printf '%s %s\n' "$rc_binding" 12345 > "$physical/source-binding"
printf '%s\n' "$KAORI_POSTGRES_IMAGE" "$KAORI_SECRET_STORE_IMAGE" "$KAORI_REDIS_IMAGE" > "$physical/infrastructure-images"
[[ "$fault" != source-binding ]] || echo foreign > "$physical/source-binding"
(cd "$physical"; sha256sum "${physical_manifest[@]}" > SHA256SUMS)
parent=$(sha256sum "$physical/SHA256SUMS" | cut -d ' ' -f1)
printf '%s\n' native-server-physical-derived-v1 > "$derived/checkpoint-format"
printf '%s\n' "$parent" > "$derived/physical-parent.sha256"
printf '%s\n' "$project" > "$derived/source-project"
printf '%s\n' "$sha" > "$derived/source-sha"
printf '%s\n' "$image" > "$derived/app-image"
printf '%s\n' "$cluster" > "$derived/cluster-id"
printf '%s\n' "$KAORI_POSTGRES_IMAGE" > "$derived/postgres-image"
printf '%s\n' "$KAORI_SECRET_STORE_IMAGE" > "$derived/provider-image"
printf '%s\n' "$KAORI_REDIS_IMAGE" > "$derived/redis-image"
sha256sum "$KAORI_APP_ENV_FILE" | cut -d ' ' -f1 > "$derived/app-config.sha256"
case "$fault" in
  parent) echo foreign > "$derived/physical-parent.sha256" ;;
  cluster) echo foreign > "$derived/cluster-id" ;;
  config) echo foreign > "$derived/app-config.sha256" ;;
  provider-image) echo foreign > "$derived/provider-image" ;;
esac
(cd "$derived"; sha256sum "${derived_manifest[@]}" > SHA256SUMS)
fresh=$(sha256sum "$derived/SHA256SUMS" | cut -d ' ' -f1)
printf '%s %s\n' "$rc_binding" 12345 > "$records/native-physical-checkpoint-pending"
printf '%s %s\n' "$physical" "$parent" > "$records/native-physical-checkpoint-captured"
printf '%s %s\n' "$parent" 12345 > "$records/native-physical-restore-proof-verified"
cp "$records/native-physical-restore-proof-verified" "$records/native-physical-restore-proof-attempted"
printf '%s\n' "$derived" > "$records/native-physical-recovery-pointer"
printf '%s %s\n' "$parent" "$fresh" > "$records/native-physical-recovery-lineage"
case "$fault" in
  old-proof) fresh="$prior" ;;
  old-qualification) echo foreign > "$history/completed" ;;
  payload) echo changed >> "$physical/postgres-cluster.tar" ;;
  missing-proof) rm "$records/native-physical-restore-proof-verified" ;;
  extra-payload) echo extra > "$derived/extra" ;;
esac
verify_native_cloud_stable_recovery_lineage "$records" "$prior" "$fresh" "$rc_binding" || exit 1
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-lineage',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


def test_stable_commit_preserves_history_and_releases_fence_last() -> None:
    source = (ROOT / 'deploy/server/native-upgrade.sh').read_text(encoding='utf-8')
    commit = source.split('commit_native_cloud_stable_qualification() {', 1)[1].split('\n}\n', 1)[0]
    begin = source.split('begin_native_cloud_stable_transition() {', 1)[1].split('\n}\n', 1)[0]
    persist = source.split('persist_native_cloud_stable_qualification() {', 1)[1].split('\n}\n', 1)[0]
    assert 'native-cloud-upgrade-history-$3/completed' in begin
    assert begin.index('native-cloud-upgrade-history-$3/completed') < begin.index('record ')
    for gate in (
        'native-cloud-stable-admission',
        'native-cloud-stable-recovery-admission',
        'native-cloud-stable-edge-admission',
        'verify_native_cloud_stable_recovery_lineage',
        'render_native_cloud_stable_qualification',
        'verify_native_application_release_env',
        'verify_all',
    ):
        assert commit.index(gate) < commit.index('persist_native_cloud_stable_qualification')
    assert persist.index('record "$history/new-qualification"') < persist.index('mv -T -- "$receipt" "$qualified"')
    assert persist.index('mv -T -- "$receipt" "$qualified"') < persist.index('record "$history/completed"')
    assert persist.index('record "$history/completed"') < persist.index('mv -T -- "$pending_stable"')
    assert 'rm -- "$pending_stable"' not in persist
    assert 'native-cloud-upgrade-history-' not in commit
    assert ' migrate' not in commit
    assert 'commit_native_cloud_stable_qualification' not in (ROOT / 'deploy/server/native-lifecycle.sh').read_text(
        encoding='utf-8'
    )


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'existing-history',
        'changed-marker',
        'intent-record',
        'recovery-record',
        'edge-record',
        'qualification-record',
        'qualification-move',
        'marker-remove',
        'completion-record',
        'fence-move',
    ],
)
def test_stable_persistence_never_releases_fence_on_partial_commit(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
KAORI_STATE_DIR="$2/state"
history="$2/history"
fault="$3"
umask 077
mkdir -m 700 "$KAORI_STATE_DIR" "$history"
qualified="$KAORI_STATE_DIR/native-qualified"
pending_stable="$KAORI_STATE_DIR/native-stable-transition-pending"
echo original > "$qualified"
echo original > "$history/previous-qualification"
echo 'intent evidence' > "$pending_stable"
markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
  native-physical-restore-proof-attempted native-physical-restore-proof-verified
  native-physical-recovery-pointer native-physical-recovery-lineage)
for marker in "${markers[@]}"; do
  echo "$marker" > "$KAORI_STATE_DIR/$marker"
  cp "$KAORI_STATE_DIR/$marker" "$history/$marker"
done
case "$fault" in
  existing-history) echo prior > "$history/completed" ;;
  changed-marker) echo foreign > "$KAORI_STATE_DIR/native-physical-checkpoint-captured" ;;
esac
fail() { echo "$*" >&2; exit 1; }
record() {
  case "$fault:${1##*/}" in
    intent-record:production-intent|recovery-record:recovery-admission|edge-record:edge-admission|\
    qualification-record:new-qualification|completion-record:completed) fail injected ;;
  esac
  (set -o noclobber; printf '%s\n' "$2" > "$1") || fail 'fixture record collision'
}
mv() {
  case "$fault:${!#}" in
    "qualification-move:$qualified"|"fence-move:$history/native-stable-transition-pending") return 1 ;;
  esac
  command mv "$@"
}
rm() {
  if [[ "$fault" = marker-remove && "${!#}" = "$KAORI_STATE_DIR/native-physical-checkpoint-captured" ]]; then
    return 1
  fi
  command rm "$@"
}
persist_native_cloud_stable_qualification "$history" stable intent evidence recovery edge
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-persistence',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    state = tmp_path / 'state'
    history = tmp_path / 'history'
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr
    assert (history / 'previous-qualification').read_text(encoding='utf-8') == 'original\n'
    assert (state / 'native-stable-transition-pending').exists() == (fault != 'valid')
    if fault == 'valid':
        assert (state / 'native-qualified').read_text(encoding='utf-8') == 'stable\n'
        assert (history / 'completed').read_text(encoding='utf-8') == 'stable\n'
        assert (history / 'native-stable-transition-pending').read_text(encoding='utf-8') == 'intent evidence\n'
        assert not list(state.glob('native-physical-*'))
    elif fault in ('existing-history', 'changed-marker', 'intent-record', 'recovery-record', 'edge-record'):
        assert (state / 'native-qualified').read_text(encoding='utf-8') == 'original\n'


@pytest.mark.parametrize('fault', ['valid', 'changed-rc', 'foreign-version', 'move-failure', 'symlink'])
def test_stable_receipt_installation_is_exact_and_atomic(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
source "$2"
KAORI_STATE_DIR="$3"
fault="$4"
umask 077
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'a%.0s' {1..64})
sha=$(printf 'b%.0s' {1..40})
APP_BUILD_DATE=2026-12-12T13:48:29Z
KAORI_RELEASE_ENV_FILE="$KAORI_STATE_DIR/candidate-release.env"
original="$KAORI_STATE_DIR/original"
stable=0.3.0
printf 'KAORI_IMAGE=%s\nAPP_VERSION=0.3.0-rc.27\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' \
  "$image" "$sha" "$APP_BUILD_DATE" > "$original"
cp "$original" "$KAORI_RELEASE_ENV_FILE"
case "$fault" in
  changed-rc) echo foreign >> "$KAORI_RELEASE_ENV_FILE" ;;
  foreign-version) stable=0.4.0 ;;
  symlink) mv "$original" "$original.real"; ln -s "$original.real" "$original" ;;
esac
fail() { echo "$*" >&2; exit 1; }
mv() {
  [[ "$fault" != move-failure ]] || return 1
  command mv "$@"
}
install_native_cloud_stable_receipt "$original" "$stable" v0.3.0-rc.27
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-install',
            str(RELEASE_STATE),
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr
    receipt = (tmp_path / 'candidate-release.env').read_text(encoding='utf-8')
    assert ('APP_VERSION=0.3.0\n' in receipt) == (fault == 'valid')
    assert (tmp_path / 'original').read_text(encoding='utf-8').count('APP_VERSION=0.3.0-rc.27\n') == 1


def test_stable_capture_and_activation_are_separate_undispatched_phases() -> None:
    server = ROOT / 'deploy/server'
    source = (server / 'native-upgrade.sh').read_text(encoding='utf-8')
    capture = source.split('prepare_native_cloud_stable_capture() {', 1)[1].split('\n}\n', 1)[0]
    activate = source.split('activate_native_cloud_stable_candidate() {', 1)[1].split('\n}\n', 1)[0]
    commit = source.split('commit_native_cloud_stable_qualification() {', 1)[1].split('\n}\n', 1)[0]
    assert capture.index('begin_native_cloud_stable_transition') < capture.index('capture_native_physical_checkpoint')
    replay = capture.index('verify_native_physical_restore_candidate')
    assert replay < capture.index('verify_native_cloud_stable_recovery_lineage')
    assert 'install_native_cloud_stable_receipt' not in capture
    install = activate.index('install_native_cloud_stable_receipt')
    assert activate.index('native-cloud-stable-recovery-admission') < install
    assert activate.index('activation-attempted') < activate.index('install_native_cloud_stable_receipt')
    assert activate.index('install_native_cloud_stable_receipt') < activate.index('recreate_native_cloud_application')
    assert activate.index('recreate_native_cloud_application') < activate.index('activation-verified')
    assert ' migrate' not in activate
    assert 'activation-verified' in commit
    assert 'infrastructure-identity' in commit
    for name in ('native-lifecycle.sh', 'native-cloud-delivery.sh'):
        entrypoint = (server / name).read_text(encoding='utf-8')
        assert 'prepare_native_cloud_stable_capture' not in entrypoint
        assert 'activate_native_cloud_stable_candidate' not in entrypoint


@pytest.mark.parametrize(
    ('fault', 'expected'),
    [
        ('captured', 'capture-ready'),
        ('activated', 'commit-ready'),
        ('committed', 'committed'),
        ('partial-activation', ''),
        ('partial-commit', ''),
        ('changed-intent', ''),
        ('changed-marker', ''),
        ('changed-rc', ''),
        ('unarchived-fence', ''),
        ('missing-completed', ''),
        ('live-physical', ''),
        ('symlink-fence', ''),
        ('changed-qualification', ''),
    ],
)
def test_stable_phase_handoff_rejects_partial_states(tmp_path: Path, fault: str, expected: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
KAORI_STATE_DIR="$2"
fault="$3"
umask 077
fresh=$(printf 'a%.0s' {1..64})
history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh"
mkdir -m 700 "$history"
qualified="$KAORI_STATE_DIR/native-qualified"
KAORI_RELEASE_ENV_FILE="$KAORI_STATE_DIR/candidate-release.env"
pending="$KAORI_STATE_DIR/native-stable-transition-pending"
echo 'intent evidence' > "$pending"
cp "$pending" "$history/capture-intent"
echo rc > "$qualified"
cp "$qualified" "$history/previous-qualification"
echo rc-receipt > "$KAORI_RELEASE_ENV_FILE"
cp "$KAORI_RELEASE_ENV_FILE" "$history/previous-release.env"
echo infrastructure > "$history/infrastructure-identity"
markers=(native-physical-checkpoint-pending native-physical-checkpoint-captured
  native-physical-restore-proof-attempted native-physical-restore-proof-verified
  native-physical-recovery-pointer native-physical-recovery-lineage)
for marker in "${markers[@]}"; do
  echo "$marker" > "$KAORI_STATE_DIR/$marker"
  cp "$KAORI_STATE_DIR/$marker" "$history/$marker"
done
case "$fault" in
  activated|committed|partial-activation|partial-commit|unarchived-fence|missing-completed|live-physical)
    echo attempted > "$history/activation-attempted"
    echo stable-receipt > "$KAORI_RELEASE_ENV_FILE"
    [[ "$fault" = partial-activation ]] || echo stable > "$history/activation-verified" ;;
esac
case "$fault" in
  committed|unarchived-fence|missing-completed|live-physical)
    echo stable > "$qualified"
    cp "$qualified" "$history/new-qualification"
    cp "$qualified" "$history/completed"
    cp "$pending" "$history/production-intent"
    echo recovery > "$history/recovery-admission"
    echo edge > "$history/edge-admission"
    mv "$pending" "$history/native-stable-transition-pending"
    for marker in "${markers[@]}"; do rm "$KAORI_STATE_DIR/$marker"; done ;;
esac
case "$fault" in
  partial-commit) echo stable > "$history/new-qualification" ;;
  changed-intent) echo other > "$pending" ;;
  changed-marker) echo other > "$KAORI_STATE_DIR/native-physical-checkpoint-captured" ;;
  changed-rc) echo other > "$KAORI_RELEASE_ENV_FILE" ;;
  unarchived-fence) rm "$history/native-stable-transition-pending" ;;
  missing-completed) rm "$history/completed" ;;
  live-physical) echo marker > "$KAORI_STATE_DIR/native-physical-checkpoint-pending" ;;
  symlink-fence) mv "$pending" "$2/real"; ln -s "$2/real" "$pending" ;;
  changed-qualification) echo other > "$qualified" ;;
esac
native_cloud_stable_phase "$history" 'intent evidence' "$fresh"
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-phase',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if expected else 1), result.stderr
    assert result.stdout.strip() == expected


def test_stable_phase_classification_is_read_only_and_precedes_mutation() -> None:
    source = (ROOT / 'deploy/server/native-upgrade.sh').read_text(encoding='utf-8')
    phase = source.split('native_cloud_stable_phase() (', 1)[1].split('\n)\n', 1)[0]
    observer = source.split('verify_native_cloud_stable_committed_state() (', 1)[1].split('\n)\n', 1)[0]
    activate = source.split('activate_native_cloud_stable_candidate() {', 1)[1].split('\n}\n', 1)[0]
    commit = source.split('commit_native_cloud_stable_qualification() {', 1)[1].split('\n}\n', 1)[0]
    for helper in (phase, observer):
        for mutation in ('record "', 'mv --', 'mv -T', 'rm --', 'docker ', 'recreate_native'):
            assert mutation not in helper
    assert 'native_cloud_stable_phase' in observer
    assert 'verify_native_cloud_stable_recovery_lineage' in observer
    assert '"$count" = 1' in observer
    assert activate.index('native_cloud_stable_phase') < activate.index('install_native_cloud_stable_receipt')
    assert commit.index('native_cloud_stable_phase') < commit.index('persist_native_cloud_stable_qualification')


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'wrong-run',
        'wrong-evidence',
        'wrong-recovery',
        'wrong-edge',
        'wrong-receipt',
        'duplicate-history',
        'incomplete-history',
        'live-fence',
        'lineage',
    ],
)
def test_committed_stable_observer_rejects_ambiguous_or_drifted_receipts(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
source "$2"
KAORI_STATE_DIR="$3"
fault="$4"
umask 077
project=kaori-app-cloud
sha=$(printf 'a%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'b%.0s' {1..64})
cluster=12345678-1234-1234-1234-123456789abc
main=$(printf 'c%.0s' {1..40})
prior=$(printf 'd%.0s' {1..64})
fresh=$(printf 'e%.0s' {1..64})
APP_BUILD_DATE=2026-12-12T13:48:29Z
KAORI_DEPLOY_ENV_FILE="$KAORI_STATE_DIR/deploy.env"
KAORI_APP_ENV_FILE="$KAORI_STATE_DIR/app.env"
KAORI_NATIVE_STARTUP_ENV_FILE="$KAORI_STATE_DIR/native-startup.env"
KAORI_RELEASE_ENV_FILE="$KAORI_STATE_DIR/candidate-release.env"
qualified="$KAORI_STATE_DIR/native-qualified"
history="$KAORI_STATE_DIR/native-cloud-stable-history-$fresh"
mkdir -m 700 "$history"
for file in "$KAORI_DEPLOY_ENV_FILE" "$KAORI_APP_ENV_FILE" "$KAORI_NATIVE_STARTUP_ENV_FILE"; do echo fixture > "$file"; done
printf 'KAORI_IMAGE=%s\nAPP_VERSION=0.3.0-rc.27\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=%s\n' \
  "$image" "$sha" "$APP_BUILD_DATE" > "$history/previous-release.env"
profile=$(native_cloud_profile_for_receipt "$history/previous-release.env")
printf '%s %s %s %s %s\n' "$project" "$sha" "$image" "$profile" "$cluster" > "$history/previous-qualification"
version=v0.3.0-rc.27
run=1234
attempt=1
evidence=https://github.com/OXY7O/KAORI/issues/5117#issuecomment-111
recovery=https://github.com/OXY7O/KAORI/issues/6295#issuecomment-222
edge=https://github.com/OXY7O/KAORI/issues/5117#issuecomment-333
intent=$(native_cloud_stable_intent_identity 0.3.0 "$main" "$prior" "$run" "$attempt")
printf '%s %s\n' "$intent" "$evidence" > "$history/capture-intent"
cp "$history/capture-intent" "$history/production-intent"
cp "$history/capture-intent" "$history/native-stable-transition-pending"
printf '%s %s %s\n' "$intent" "$fresh" "$recovery" > "$history/recovery-admission"
printf '%s %s %s\n' "$intent" "$fresh" "$edge" > "$history/edge-admission"
cp "$history/recovery-admission" "$history/activation-attempted"
echo infrastructure > "$history/infrastructure-identity"
for marker in native-physical-checkpoint-pending native-physical-checkpoint-captured \
  native-physical-restore-proof-attempted native-physical-restore-proof-verified \
  native-physical-recovery-pointer native-physical-recovery-lineage; do
  echo "$marker" > "$history/$marker"
done
render_native_stable_release_receipt "$history/previous-release.env" "$image" "$sha" "$version" 0.3.0 "$APP_BUILD_DATE" \
  > "$KAORI_RELEASE_ENV_FILE"
version=v0.3.0
render_native_cloud_stable_qualification "$history/previous-release.env" "$history/previous-qualification" v0.3.0-rc.27 0.3.0 \
  > "$qualified"
for marker in completed new-qualification activation-verified; do cp "$qualified" "$history/$marker"; done
# Full archive integrity is exercised by the separate physical lineage fixtures.
verify_native_cloud_stable_prior_history() { [[ "$1" = "$prior" && "$2" = "$project $sha $image $profile $cluster" ]]; }
verify_native_cloud_stable_recovery_lineage() {
  [[ "$fault" != lineage && "$1" = "$history" && "$2" = "$prior" && "$3" = "$fresh" &&
     "$4" = "$project $sha $image $profile $cluster" ]]
}
case "$fault" in
  wrong-run) run=1235 ;;
  wrong-evidence) evidence=https://github.com/OXY7O/KAORI/issues/5117#issuecomment-444 ;;
  wrong-recovery) echo foreign > "$history/recovery-admission" ;;
  wrong-edge) echo foreign > "$history/edge-admission" ;;
  wrong-receipt) echo foreign >> "$KAORI_RELEASE_ENV_FILE" ;;
  duplicate-history) cp -r "$history" "$KAORI_STATE_DIR/native-cloud-stable-history-duplicate" ;;
  incomplete-history) mkdir -m 700 "$KAORI_STATE_DIR/native-cloud-stable-history-incomplete" ;;
  live-fence) echo pending > "$KAORI_STATE_DIR/native-stable-transition-pending" ;;
esac
before=$(find "$KAORI_STATE_DIR" -type f -print0 | sort -z | xargs -0 sha256sum)
result=0
verify_native_cloud_stable_committed_state 0.3.0 v0.3.0-rc.27 "$main" "$prior" "$fresh" "$run" "$attempt" \
  "$evidence" "$recovery" "$edge" || result=$?
after=$(find "$KAORI_STATE_DIR" -type f -print0 | sort -z | xargs -0 sha256sum)
[[ "$before" = "$after" ]] || exit 99
exit "$result"
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-observer',
            str(RELEASE_STATE),
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr
    assert ('NATIVE_STABLE_COMMITTED_STATE=PASS' in result.stdout) == (fault == 'valid')


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'foreign-project',
        'missing-service',
        'duplicate-service',
        'stopped',
        'wrong-label',
        'web-unhealthy',
        'worker-unhealthy',
        'redis-unhealthy',
        'published-port',
        'extra-container',
        'duplicate-id',
        'inspect-failure',
        'port-inspect-failure',
    ],
)
def test_stable_running_inventory_is_exact(fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
fault="$2"
project=kaori-app-cloud
external_postgres=false
KAORI_NETWORK_NAME=kaori-app-cloud
app=(web worker worker2 worker3 worker4 worker5 worker6 worker7 worker8 worker9 worker10 beat)
infrastructure=(postgres redis secret-store)
compose=(fixture_compose)
id_for() {
  local service="$1" index=0 entry
  for entry in "${infrastructure[@]}" "${app[@]}"; do
    index=$((index+1))
    if [[ "$entry" = "$service" ]]; then printf '%064x\n' "$index"; return; fi
  done
  return 1
}
fixture_compose() {
  [[ "$1 $2" = 'ps -q' ]] || return 99
  [[ "$fault:$3" != missing-service:beat ]] || return 0
  if [[ "$fault:$3" = duplicate-service:web ]]; then id_for web; id_for worker; return; fi
  if [[ "$fault:$3" = duplicate-id:beat ]]; then id_for worker; return; fi
  id_for "$3"
}
docker() {
  local command="$1" template cid service entry
  shift
  case "$command" in
    ps)
      for entry in "${infrastructure[@]}" "${app[@]}"; do id_for "$entry"; done
      if [[ "$fault" = extra-container ]]; then printf '%064x\n' 16; fi
      ;;
    inspect)
      template="$2"
      cid="$3"
      service=''
      for entry in "${infrastructure[@]}" "${app[@]}"; do
        if [[ "$cid" = "$(id_for "$entry")" ]]; then service="$entry"; break; fi
      done
      [[ "$fault:$service" != inspect-failure:web ]] || return 1
      case "$template" in
        *State.Status*) if [[ "$fault:$service" = stopped:web ]]; then echo exited; else echo running; fi ;;
        *compose.service*) if [[ "$fault:$service" = wrong-label:web ]]; then echo foreign; else echo "$service"; fi ;;
        *State.Health*)
          case "$fault:$service" in
            web-unhealthy:web|worker-unhealthy:worker|redis-unhealthy:redis) echo unhealthy ;;
            *) case "$service" in web|postgres|redis) echo healthy ;; *) echo none ;; esac ;;
          esac ;;
        *NetworkSettings.Ports*)
          [[ "$fault:$service" != port-inspect-failure:postgres ]] || return 1
          if [[ "$fault:$service" = published-port:postgres ]]; then echo '{"HostPort":"5432"}'; else echo '{}'; fi ;;
        *'.Id'*) echo "$cid" ;;
        *) return 99 ;;
      esac ;;
    *) return 99 ;;
  esac
}
[[ "$fault" != foreign-project ]] || project=other
verify_native_cloud_stable_running_inventory
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'running-inventory',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


def test_stable_runtime_observer_requires_committed_state_and_only_inspects() -> None:
    source = (ROOT / 'deploy/server/native-upgrade.sh').read_text(encoding='utf-8')
    observer = source.split('observe_native_cloud_stable_runtime() (', 1)[1].split('\n)\n', 1)[0]
    inventory = source.split('verify_native_cloud_stable_running_inventory() {', 1)[1].split('\n}\n', 1)[0]
    assert observer.index('flock -n 8') < observer.index('verify_native_cloud_stable_committed_state')
    assert observer.index('verify_native_cloud_stable_committed_state') < observer.index('docker image inspect')
    assert 'verify_container_identity' in observer
    assert 'verify_native_application_release_env' in observer
    assert 'physical_infrastructure_identity' in observer
    assert 'observed_cluster' in observer
    for helper in (observer, inventory):
        for mutation in ('verify_all', 'record "', 'docker run', 'docker network connect', 'recreate_native', 'rm --'):
            assert mutation not in helper


def test_stable_source_and_historical_authorities_precede_mutation() -> None:
    source = (ROOT / 'deploy/server/native-upgrade.sh').read_text(encoding='utf-8')
    prior = source.split('verify_native_cloud_stable_prior_history() (', 1)[1].split('\n)\n', 1)[0]
    authority = source.split('verify_native_cloud_stable_source_identity() (', 1)[1].split('\n)\n', 1)[0]
    assert 'verify_native_cloud_stable_archive "$physical" "$parent"' in prior
    assert 'verify_native_cloud_stable_archive "$derived" "$proof"' in prior
    assert '"$count" = 1' in prior
    assert 'refs/heads/main' in authority
    assert 'merge-base --is-ancestor' in authority
    assert 'status --porcelain --untracked-files=all' in authority
    assert '"$implementation" = "$main_implementation"' in authority
    assert 'verify_native_cloud_stable_installed_dispatcher' in authority
    assert 'cmp -s /usr/local/sbin/kaori-cloud-delivery' in source
    for phase, boundary in (
        ('begin_native_cloud_stable_transition', 'record "$KAORI_STATE_DIR/native-stable-transition-pending"'),
        ('activate_native_cloud_stable_candidate', 'install_native_cloud_stable_receipt'),
        ('commit_native_cloud_stable_qualification', 'persist_native_cloud_stable_qualification'),
    ):
        body = source.split(f'{phase}() {{', 1)[1].split('\n}\n', 1)[0]
        assert body.index('verify_native_cloud_stable_source_identity') < body.index(boundary)
        assert body.index('verify_native_cloud_stable_prior_history') < body.index(boundary)


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'wrong-head',
        'attached-head',
        'symbolic-ref-error',
        'dirty',
        'status-error',
        'wrong-tag',
        'stale-main',
        'remote-error',
        'not-ancestor',
        'implementation-drift',
        'dispatcher-mismatch',
    ],
)
def test_stable_source_authority_fails_closed(fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
fault="$2"
sha=$(printf 'a%.0s' {1..40})
main=$(printf 'b%.0s' {1..40})
other=$(printf 'c%.0s' {1..40})
ROOT_DIR=/fixture
git() {
  if [[ "$1" = ls-remote ]]; then
    [[ "$fault" != remote-error ]] || return 1
    if [[ "$fault" = stale-main ]]; then printf '%s\trefs/heads/main\n' "$other"; else printf '%s\trefs/heads/main\n' "$main"; fi
    return
  fi
  [[ "$1" = -C && "$2" = "$ROOT_DIR" ]] || return 99
  shift 2
  case "$1" in
    rev-parse)
      if [[ "$2" = HEAD && "$fault" = wrong-head ]] || [[ "$2" = --verify && "$fault" = wrong-tag ]]; then
        echo "$other"
      else
        echo "$sha"
      fi ;;
    symbolic-ref)
      case "$fault" in attached-head) echo main ;; symbolic-ref-error) return 128 ;; *) return 1 ;; esac ;;
    status)
      [[ "$fault" != status-error ]] || return 1
      if [[ "$fault" = dirty ]]; then echo ' M deploy/server/native-upgrade.sh'; fi ;;
    merge-base) [[ "$fault" != not-ancestor ]] ;;
    ls-tree)
      if [[ "$fault" = implementation-drift && "$3" = "$main" ]]; then echo changed; else echo implementation; fi ;;
    *) return 99 ;;
  esac
}
verify_native_cloud_stable_installed_dispatcher() { [[ "$fault" != dispatcher-mismatch ]]; }
verify_native_cloud_stable_source_identity "$main" v0.3.0-rc.27
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-source',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


@pytest.mark.parametrize(
    'fault',
    [
        'valid',
        'wrong-transition',
        'wrong-old-source',
        'wrong-parent',
        'tampered-payload',
        'duplicate-history',
        'missing-proof',
    ],
)
def test_stable_prior_history_verifies_original_upgrade_archive(tmp_path: Path, fault: str) -> None:
    script = r"""
set -Eeuo pipefail
source "$1"
root="$2"
fault="$3"
umask 077
project=kaori-app-cloud
sha=$(printf 'b%.0s' {1..40})
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'a%.0s' {1..64})
old_sha=$(printf 'c%.0s' {1..40})
old_image=ghcr.io/oxy7o/kaori@sha256:$(printf 'd%.0s' {1..64})
cluster=12345678-1234-1234-1234-123456789abc
profile=$(printf 'e%.0s' {1..64})
old_profile=$(printf 'f%.0s' {1..64})
old_binding="$project $old_sha $old_image $old_profile $cluster"
rc_binding="$project $sha $image $profile $cluster"
KAORI_STATE_DIR="$root/state"
KAORI_BACKUP_DIR="$root/backups"
physical="$KAORI_BACKUP_DIR/physical-candidate.fixture"
derived="$KAORI_BACKUP_DIR/physical-recovery.fixture"
mkdir -p -m 700 "$KAORI_STATE_DIR" "$physical" "$derived"
physical_manifest=(checkpoint-format source-binding infrastructure-images startup-versions proxy-fingerprints
  postgres-cluster.tar archive-recovery-catalog.json instance.tar)
checkpoint_manifest_v1=(kaori.dump openbao.dump instance.tar source-project source-sha app-image
  provider-image postgres-image redis-image cluster-id startup-versions app-config.sha256 checkpoint-format)
derived_manifest=("${checkpoint_manifest_v1[@]}" archive-recovery-catalog.json physical-parent.sha256)
for file in "${physical_manifest[@]}"; do echo fixture > "$physical/$file"; done
for file in "${derived_manifest[@]}"; do echo fixture > "$derived/$file"; done
printf '%s\n' native-server-physical-candidate-v1 > "$physical/checkpoint-format"
printf '%s %s\n' "$old_binding" 12345 > "$physical/source-binding"
(cd "$physical"; sha256sum "${physical_manifest[@]}" > SHA256SUMS)
parent=$(sha256sum "$physical/SHA256SUMS" | cut -d ' ' -f1)
printf '%s\n' native-server-physical-derived-v1 > "$derived/checkpoint-format"
printf '%s\n' "$parent" > "$derived/physical-parent.sha256"
printf '%s\n' "$project" > "$derived/source-project"
printf '%s\n' "$old_sha" > "$derived/source-sha"
printf '%s\n' "$old_image" > "$derived/app-image"
printf '%s\n' "$cluster" > "$derived/cluster-id"
case "$fault" in
  wrong-old-source) echo foreign > "$derived/source-sha" ;;
  wrong-parent) echo foreign > "$derived/physical-parent.sha256" ;;
esac
(cd "$derived"; sha256sum "${derived_manifest[@]}" > SHA256SUMS)
proof=$(sha256sum "$derived/SHA256SUMS" | cut -d ' ' -f1)
history="$KAORI_STATE_DIR/native-cloud-upgrade-history-$proof"
mkdir -m 700 "$history"
printf '%s\n' "$old_binding" > "$history/previous-qualification"
printf 'KAORI_IMAGE=%s\nAPP_VERSION=0.3.0-rc.26\nAPP_BUILD_SHA=%s\nAPP_BUILD_DATE=2026-12-12T00:00:00Z\n' \
  "$old_image" "$old_sha" > "$history/previous-release.env"
printf '%s\n' "$rc_binding" > "$history/completed"
cp "$history/completed" "$history/new-qualification"
printf '%s %s %s %s %s\n' "$old_sha" "$old_image" "$sha" "$image" "$cluster" > "$history/transition"
printf '%s %s %s\n' "$sha" "$image" "$cluster" > "$history/native-upgrade-pending"
printf '%s %s\n' "$old_binding" 12345 > "$history/native-physical-checkpoint-pending"
printf '%s %s\n' "$physical" "$parent" > "$history/native-physical-checkpoint-captured"
printf '%s %s\n' "$parent" 12345 > "$history/native-physical-restore-proof-verified"
cp "$history/native-physical-restore-proof-verified" "$history/native-physical-restore-proof-attempted"
printf '%s\n' "$derived" > "$history/native-physical-recovery-pointer"
printf '%s %s\n' "$parent" "$proof" > "$history/native-physical-recovery-lineage"
case "$fault" in
  wrong-transition) echo foreign > "$history/transition" ;;
  tampered-payload) echo changed >> "$physical/postgres-cluster.tar" ;;
  duplicate-history) cp -r "$history" "$KAORI_STATE_DIR/native-cloud-upgrade-history-duplicate" ;;
  missing-proof) rm "$history/native-physical-restore-proof-verified" ;;
esac
verify_native_cloud_stable_prior_history "$proof" "$rc_binding"
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'prior-history',
            str(ROOT / 'deploy/server/native-upgrade.sh'),
            str(tmp_path),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if fault == 'valid' else 1), result.stderr


@pytest.mark.parametrize(
    'fault', ['missing-args', 'wrong-digest', 'wrong-version', 'wrong-target', 'same-evidence', 'bad-run']
)
def test_stable_observation_entrypoint_rejects_invalid_input_before_preflight(fault: str) -> None:
    script = r"""
set -Eeuo pipefail
entrypoint="$1"
fault="$2"
export KAORI_DEPLOY_ENV_FILE=/etc/kaori/targets/kaori-app-cloud/deploy.env
image=ghcr.io/oxy7o/kaori@sha256:$(printf 'a%.0s' {1..64})
sha=$(printf 'b%.0s' {1..40})
main=$(printf 'c%.0s' {1..40})
prior=$(printf 'd%.0s' {1..64})
fresh=$(printf 'e%.0s' {1..64})
version=v0.3.0
run=123
production=https://github.com/OXY7O/KAORI/issues/5117#issuecomment-111
recovery=https://github.com/OXY7O/KAORI/issues/5117#issuecomment-222
edge=https://github.com/OXY7O/KAORI/issues/5117#issuecomment-333
case "$fault" in
  missing-args) exec bash "$entrypoint" --native-cloud-stable-observe "$image" "$sha" "$version" ;;
  wrong-digest) image=foreign ;;
  wrong-version) version=v0.4.0 ;;
  wrong-target) export KAORI_DEPLOY_ENV_FILE=/etc/kaori/targets/kaori-app-uat-fixture/deploy.env ;;
  same-evidence) recovery="$production" ;;
  bad-run) run=0 ;;
esac
exec bash "$entrypoint" --native-cloud-stable-observe "$image" "$sha" "$version" 0.3.0 v0.3.0-rc.27 \
  "$main" "$prior" "$fresh" "$run" 1 "$production" "$recovery" "$edge"
"""
    result = subprocess.run(
        [
            'bash',
            '-c',
            script,
            'stable-cli',
            str(ROOT / 'deploy/server/deploy.sh'),
            fault,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 1
    assert 'Usage:' in result.stderr or 'exact private Cloud stable observation identity required' in result.stderr
    assert 'native server preflight' not in result.stderr


def test_stable_observation_route_is_read_only_and_not_delegated_to_dev() -> None:
    server = ROOT / 'deploy/server'
    deploy = (server / 'deploy.sh').read_text(encoding='utf-8')
    lifecycle = (server / 'native-lifecycle.sh').read_text(encoding='utf-8')
    dispatcher = (server / 'native-cloud-delivery.sh').read_text(encoding='utf-8')
    recovery = (server / 'native-recovery.sh').read_text(encoding='utf-8')
    assert '--native-cloud-stable-observe|' in deploy
    assert '--native-cloud-stable-observe' not in dispatcher
    assert 'stable_observe_args=("${@:4:10}")' in lifecycle
    route = lifecycle.rsplit('--native-cloud-stable-observe)', 1)[1].split(';;', 1)[0]
    assert 'require_qualified' in route
    assert 'observe_native_cloud_stable_runtime' in route
    assert 'verify_all' not in route
    assert 'existing lifecycle lock required for Cloud observation or upgrade' in lifecycle
    assert lifecycle.index('flock -n 8') < lifecycle.index('observe_native_cloud_stable_runtime')
    assert recovery.index("flock -n 9 || fail 'source lifecycle is active'") < recovery.index(
        'stable source transition pending; ordinary recovery cannot claim source custody'
    )
    assert recovery.index('stable source transition pending; ordinary recovery cannot claim source custody') < recovery.index(
        '# Write source fence while holding its lock'
    )
