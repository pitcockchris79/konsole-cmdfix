# cmdfix: Bash integration (`eval "$(cmdfix init bash)"`)

: "${CMDFIX_BIN:=cmdfix}"
: "${CMDFIX_ENABLED:=1}"
: "${CMDFIX_SHOW_REASON:=1}"

_CMDFIX_LAST_FAILED_CMD=""
_CMDFIX_LAST_FAILED_EXIT=0
_CMDFIX_TMP_FILE="${XDG_RUNTIME_DIR:-/tmp}/cmdfix-bash-$$.json"
_CMDFIX_BG_PID=""

_cmdfix_bash_should_run() {
  local raw="$1"
  local code="$2"
  (( CMDFIX_ENABLED )) || return 1
  [[ -n "$raw" ]] || return 1
  (( code != 0 && code != 130 && code != 141 && code != 148 )) || return 1
  local first="${raw%% *}"
  case "$first" in
    vim|nvim|vi|nano|less|more|man|top|htop|ssh|tmux|screen|fix|cmdfix|cmdfix-toggle) return 1 ;;
    grep|rg|diff|test|\[) (( code == 1 )) && return 1 ;;
  esac
  return 0
}

_cmdfix_bash_prompt_cmd() {
  local last_exit=$?
  local last_cmd
  last_cmd="$(HISTTIMEFORMAT= history 1 | sed -E 's/^[[:space:]]*[0-9]+[[:space:]]*//')"

  if [[ -n "$_CMDFIX_BG_PID" ]]; then
    kill "$_CMDFIX_BG_PID" 2>/dev/null || true
    _CMDFIX_BG_PID=""
  fi
  rm -f "$_CMDFIX_TMP_FILE"

  if _cmdfix_bash_should_run "$last_cmd" "$last_exit"; then
    _CMDFIX_LAST_FAILED_CMD="$last_cmd"
    _CMDFIX_LAST_FAILED_EXIT="$last_exit"
    (
      out="$("$CMDFIX_BIN" --cmd "$last_cmd" --exit "$last_exit" --cwd "$PWD" --json 2>/dev/null)"
      if [[ -n "$out" ]]; then
        printf '%s' "$out" > "$_CMDFIX_TMP_FILE"
        cmd="$(printf '%s' "$out" | python3 -c 'import json,sys; d=json.loads(sys.stdin.read()); print(d.get("command",""))' 2>/dev/null)"
        if [[ -n "$cmd" ]]; then
          printf '\n\033[2m  cmdfix: %s   [Ctrl+G to load]\033[0m\n' "$cmd" >&2
        fi
      fi
    ) &
    _CMDFIX_BG_PID=$!
    disown "$_CMDFIX_BG_PID" 2>/dev/null || true
  fi
}

_cmdfix_bash_accept() {
  local fixed=""
  if [[ -f "$_CMDFIX_TMP_FILE" ]]; then
    fixed="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("command",""))' "$_CMDFIX_TMP_FILE" 2>/dev/null)"
  fi
  if [[ -z "$fixed" && -n "$_CMDFIX_LAST_FAILED_CMD" ]]; then
    fixed="$("$CMDFIX_BIN" --cmd "$_CMDFIX_LAST_FAILED_CMD" --exit "${_CMDFIX_LAST_FAILED_EXIT:-1}" --cwd "$PWD" 2>/dev/null)"
  fi
  if [[ -n "$fixed" ]]; then
    READLINE_LINE="$fixed"
    READLINE_POINT=${#READLINE_LINE}
  fi
}

fix() {
  local fixed=""
  if (( $# == 0 )); then
    local last_cmd="${_CMDFIX_LAST_FAILED_CMD:-$(HISTTIMEFORMAT= history 2 | head -n 1 | sed -E 's/^[[:space:]]*[0-9]+[[:space:]]*//')}"
    [[ -n "$last_cmd" ]] || { echo "cmdfix: no previous command" >&2; return 1; }
    fixed="$("$CMDFIX_BIN" --cmd "$last_cmd" --exit "${_CMDFIX_LAST_FAILED_EXIT:-1}" --cwd "$PWD")"
  else
    fixed="$("$CMDFIX_BIN" --ask "$*" --cwd "$PWD")"
  fi
  if [[ -n "$fixed" ]]; then
    printf 'cmdfix: %s\n' "$fixed"
    history -s "$fixed"
  else
    echo "cmdfix: no suggestion found" >&2
    return 1
  fi
}

cmdfix-toggle() {
  if (( CMDFIX_ENABLED )); then
    CMDFIX_ENABLED=0
    echo "cmdfix: auto-suggest paused for this tab"
  else
    CMDFIX_ENABLED=1
    echo "cmdfix: auto-suggest enabled"
  fi
}

if [[ "$PROMPT_COMMAND" != *"_cmdfix_bash_prompt_cmd"* ]]; then
  PROMPT_COMMAND="_cmdfix_bash_prompt_cmd${PROMPT_COMMAND:+; $PROMPT_COMMAND}"
fi
bind -x '"\C-g": _cmdfix_bash_accept' 2>/dev/null || true
