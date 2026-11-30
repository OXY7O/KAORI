#!/usr/bin/env bash
# Presentation only. Never capture, decorate or echo secret prompt values.
# Capability-first terminology; Violet accent for visual hierarchy.
# Always preserve explicit status words for accessibility and log readability.
cli_color=false
cli_unicode=false
if [[ -t 1 && -t 2 && "${TERM:-dumb}" != dumb && ! -v NO_COLOR ]]; then
  cli_color=true
fi
case "${LC_ALL:-${LC_CTYPE:-${LANG:-C}}}" in
  *UTF-8*|*utf8*|*utf-8*)
    if [[ -t 1 && "${TERM:-dumb}" != dumb ]]; then cli_unicode=true; fi
    ;;
esac
cli_violet=''
cli_green=''
cli_amber=''
cli_red=''
cli_reset=''
if [[ "$cli_color" = true ]]; then
  cli_violet=$'\033[1;35m'
  cli_green=$'\033[32m'
  cli_amber=$'\033[33m'
  cli_red=$'\033[31m'
  cli_reset=$'\033[0m'
fi

cli_banner() {
  printf '\n%sKAORI%s | %s\n' "$cli_violet" "$cli_reset" "$1"
  printf '%s\n' '------------------------------------------------------------'
}

cli_status() {
  local status="$1" message="$2" glyph='' color=''
  case "$status" in
    PASS) glyph='✓'; color="$cli_green" ;;
    FAIL) glyph='✗'; color="$cli_red" ;;
    ACTION) glyph='!'; color="$cli_amber" ;;
    INFO) glyph='·'; color="$cli_violet" ;;
    *) return 2 ;;
  esac
  if [[ "$cli_unicode" = true ]]; then
    printf '  %s%s [%s]%s %s\n' "$color" "$glyph" "$status" "$cli_reset" "$message"
  else
    printf '  %s[%s]%s %s\n' "$color" "$status" "$cli_reset" "$message"
  fi
}

cli_stage() {
  local index="$1" total="$2" message="$3" bar='' slot
  for ((slot=1; slot<=total; slot++)); do
    if ((slot<index)); then
      if [[ "$cli_unicode" = true ]]; then bar+='●'; else bar+='#'; fi
    elif ((slot==index)); then
      if [[ "$cli_unicode" = true ]]; then bar+='◉'; else bar+='>'; fi
    else
      if [[ "$cli_unicode" = true ]]; then bar+='○'; else bar+='-'; fi
    fi
  done
  printf '\n%s[%s] %s/%s - %s%s\n' "$cli_violet" "$bar" "$index" "$total" "$message" "$cli_reset"
}

cli_field() {
  printf '  %-15s %s\n' "$1" "$2"
}
