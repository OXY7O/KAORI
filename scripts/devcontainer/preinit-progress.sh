#!/usr/bin/env bash
# Names-only preparation progress. Never persist command output or secret prompts.
preinit_progress() {
  local phase="$1" result="$2" temporary
  case "$phase" in
    reservation|redis-material|postgres-volume|environment|environment-contract|pki|image-ownership|compose-config|application-image-build|database-redis-start|storage-verification|provider-start|provider-status|complete) ;;
    *) return 1 ;;
  esac
  case "$result" in running|failed|passed) ;; *) return 1 ;; esac
  [[ -d "$state" && ! -L "$state" &&
     "$(stat -c %u:%a "$state")" = "$(id -u):700" ]] || return 1
  [[ ! -L "$state/preinit-progress" ]] || return 1
  temporary=$(mktemp "$state/.preinit-progress.XXXXXXXX") || return 1
  printf '%s %s\n' "$phase" "$result" > "$temporary" || return 1
  mv -T -- "$temporary" "$state/preinit-progress"
}

preinit_report() {
  local receipt="$state/preinit-progress" phase result extra
  [[ -f "$receipt" && ! -L "$receipt" &&
     "$(stat -c %u:%a:%h "$receipt")" = "$(id -u):600:1" ]] || return 0
  read -r phase result extra < "$receipt" || return 0
  [[ -z "$extra" ]] || return 0
  case "$phase" in
    reservation|redis-material|postgres-volume|environment|environment-contract|pki|image-ownership|compose-config|application-image-build|database-redis-start|storage-verification|provider-start|provider-status|complete) ;;
    *) return 0 ;;
  esac
  case "$result" in running|failed|passed) ;; *) return 0 ;; esac
  printf 'KAORI_PREINIT_PHASE=%s KAORI_PREINIT_RESULT=%s\n' "$phase" "$result" >&2
}
