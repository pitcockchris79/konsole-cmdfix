# cmdfix: Zsh integration (`eval "$(cmdfix init zsh)"`)

: "${CMDFIX_BIN:=cmdfix}"
: "${CMDFIX_ENABLED:=1}"
: "${CMDFIX_KEYBIND:=^G}"
: "${CMDFIX_SHOW_REASON:=1}"
: "${CMDFIX_MODEL:=}"

typeset -g _CMDFIX_LAST_CMD=""
typeset -g _CMDFIX_LAST_EXIT=0
typeset -g _CMDFIX_LAST_FAILED_CMD=""
typeset -g _CMDFIX_LAST_FAILED_EXIT=0
typeset -g _CMDFIX_SUGGESTION=""
typeset -g _CMDFIX_REASON=""
typeset -g _CMDFIX_FD=""
typeset -g _CMDFIX_PID=""
typeset -g _CMDFIX_INFLIGHT=0

typeset -ga _CMDFIX_SKIP_CMDS=(
  vim nvim vi nano pico emacs less more man info
  top htop btop glances nmon
  ssh mosh telnet tmux screen
  fzf ranger lf mc lazygit
  python python3 ipython node irb psql sqlite3 mysql
  fix cmdfix cmdfix-toggle
)

typeset -ga _CMDFIX_SKIP_EXIT1_CMDS=(
  grep egrep fgrep rg ag ack diff cmp test '[' '[['
)

_cmdfix_cancel_inflight() {
  if [[ -n "$_CMDFIX_FD" ]]; then
    zle -F "$_CMDFIX_FD" 2>/dev/null
    exec {_CMDFIX_FD}<&- 2>/dev/null
    _CMDFIX_FD=""
  fi
  if [[ -n "$_CMDFIX_PID" ]]; then
    kill "$_CMDFIX_PID" 2>/dev/null
    _CMDFIX_PID=""
  fi
  _CMDFIX_INFLIGHT=0
}

_cmdfix_extract_base_cmd() {
  local raw="$1"
  local -a words
  words=(${(z)raw})
  local w
  for w in "${words[@]}"; do
    case "$w" in
      sudo|doas|env|time|nohup|nice|ionice|timeout|command|builtin) continue ;;
      *=*) continue ;;
      -*) continue ;;
      *) echo "$w"; return 0 ;;
    esac
  done
}

_cmdfix_should_auto_run() {
  local raw="$1"
  local code="$2"

  (( CMDFIX_ENABLED )) || return 1
  [[ -n "$raw" ]] || return 1
  (( code != 0 )) || return 1
  (( code == 130 || code == 141 || code == 148 )) && return 1

  local base
  base="$(_cmdfix_extract_base_cmd "$raw")"
  [[ -n "$base" ]] || return 1

  (( ${_CMDFIX_SKIP_CMDS[(Ie)$base]} )) && return 1
  if (( code == 1 )) && (( ${_CMDFIX_SKIP_EXIT1_CMDS[(Ie)$base]} )); then
    return 1
  fi
  return 0
}

_cmdfix_on_ready() {
  local fd="$1"
  local output=""
  local line=""

  while IFS= read -r line <&$fd; do
    output+="$line"
  done

  zle -F "$fd" 2>/dev/null
  exec {fd}<&- 2>/dev/null
  _CMDFIX_FD=""
  _CMDFIX_PID=""
  _CMDFIX_INFLIGHT=0

  if [[ -z "$output" ]]; then
    zle -M ""
    zle -R
    return 0
  fi

  local parsed_cmd parsed_reason
  parsed_cmd="$(printf '%s' "$output" | python3 -c 'import json,sys
try:
    d=json.loads(sys.stdin.read())
    print(d.get("command",""))
except Exception:
    pass' 2>/dev/null)"
  parsed_reason="$(printf '%s' "$output" | python3 -c 'import json,sys
try:
    d=json.loads(sys.stdin.read())
    print(d.get("reason",""))
except Exception:
    pass' 2>/dev/null)"

  if [[ -z "$parsed_cmd" ]]; then
    zle -M ""
    zle -R
    return 0
  fi

  _CMDFIX_SUGGESTION="$parsed_cmd"
  _CMDFIX_REASON="$parsed_reason"

  local key_label="${CMDFIX_KEYBIND/\^/Ctrl+}"
  local hint="cmdfix: ${_CMDFIX_SUGGESTION}   [${key_label} to load]"
  if (( CMDFIX_SHOW_REASON )) && [[ -n "$_CMDFIX_REASON" ]]; then
    hint+=$'\n'"        (${_CMDFIX_REASON})"
  fi
  zle -M "$hint"
  zle -R
}

_cmdfix_preexec() {
  _cmdfix_cancel_inflight
  _CMDFIX_LAST_CMD="$1"
  _CMDFIX_SUGGESTION=""
  _CMDFIX_REASON=""
  if [[ -n "${CMDFIX_TERMINAL:-}" ]]; then
    printf '\e]7770;CMD;%s\a' "${1//$'\n'/ }"
  fi
}

_cmdfix_handle_exit() {
  local last_exit="$1"
  _CMDFIX_LAST_EXIT=$last_exit

  local cmd="$_CMDFIX_LAST_CMD"
  _CMDFIX_LAST_CMD=""

  if [[ -n "${CMDFIX_TERMINAL:-}" ]]; then
    if [[ -n "$cmd" ]]; then
      printf '\e]7770;EXIT;%s;%s\a' "$last_exit" "$PWD"
    fi
    return 0
  fi

  if ! _cmdfix_should_auto_run "$cmd" "$last_exit"; then
    return 0
  fi

  _CMDFIX_LAST_FAILED_CMD="$cmd"
  _CMDFIX_LAST_FAILED_EXIT="$last_exit"

  _cmdfix_cancel_inflight

  local fd
  exec {fd}< <("$CMDFIX_BIN" --cmd "$cmd" --exit "$last_exit" --cwd "$PWD" --json 2>/dev/null)
  _CMDFIX_FD="$fd"
  _CMDFIX_PID=$!
  _CMDFIX_INFLIGHT=1
  zle -F "$fd" _cmdfix_on_ready 2>/dev/null
}

_cmdfix_precmd_hook() {
  _cmdfix_handle_exit $?
}

_cmdfix_line_init() {
  if (( _CMDFIX_INFLIGHT )); then
    zle -M "cmdfix: checking..."
  fi
}

_cmdfix_accept_widget() {
  if [[ -n "$_CMDFIX_SUGGESTION" ]]; then
    BUFFER="$_CMDFIX_SUGGESTION"
    CURSOR=$#BUFFER
    _CMDFIX_SUGGESTION=""
    _CMDFIX_REASON=""
    zle -M ""
    zle -R
    return 0
  fi

  local target_cmd="${_CMDFIX_LAST_FAILED_CMD:-$(fc -ln -1 2>/dev/null)}"
  local target_exit="${_CMDFIX_LAST_FAILED_EXIT:-${_CMDFIX_LAST_EXIT:-1}}"
  target_cmd="${target_cmd## }"
  [[ -n "$target_cmd" ]] || return 0

  _cmdfix_cancel_inflight
  zle -M "cmdfix: checking..."
  zle -R

  local fixed
  fixed="$("$CMDFIX_BIN" --cmd "$target_cmd" --exit "$target_exit" --cwd "$PWD" 2>/dev/null)"

  if [[ -n "$fixed" ]]; then
    BUFFER="$fixed"
    CURSOR=$#BUFFER
    zle -M ""
  else
    zle -M "cmdfix: no fix found"
  fi
  zle -R
}

fix() {
  local fixed=""
  if (( $# == 0 )); then
    if [[ -n "$_CMDFIX_SUGGESTION" ]]; then
      fixed="$_CMDFIX_SUGGESTION"
    else
      local last_cmd="${_CMDFIX_LAST_FAILED_CMD:-$(fc -ln -2 -2 2>/dev/null)}"
      last_cmd="${last_cmd## }"
      [[ -n "$last_cmd" ]] || { echo "cmdfix: no previous command" >&2; return 1; }
      fixed="$("$CMDFIX_BIN" --cmd "$last_cmd" --exit "${_CMDFIX_LAST_EXIT:-1}" --cwd "$PWD")"
    fi
  else
    fixed="$("$CMDFIX_BIN" --ask "$*" --cwd "$PWD")"
  fi

  if [[ -n "$fixed" ]]; then
    print -z -- "$fixed"
  else
    echo "cmdfix: no suggestion found" >&2
    return 1
  fi
}

cmdfix-toggle() {
  if (( CMDFIX_ENABLED )); then
    CMDFIX_ENABLED=0
    _cmdfix_cancel_inflight
    echo "cmdfix: auto-suggest paused for this tab"
  else
    CMDFIX_ENABLED=1
    echo "cmdfix: auto-suggest enabled"
  fi
}

autoload -Uz add-zsh-hook add-zle-hook-widget
add-zsh-hook preexec _cmdfix_preexec

if (( $+functions[precmd] )); then
  if [[ "$functions[precmd]" != *"_cmdfix_handle_exit"* ]]; then
    functions[_cmdfix_orig_precmd]=$functions[precmd]
    precmd() {
      local _cmdfix_rc=$?
      _cmdfix_orig_precmd
      _cmdfix_handle_exit "$_cmdfix_rc"
    }
  fi
else
  add-zsh-hook precmd _cmdfix_precmd_hook
fi

add-zle-hook-widget line-init _cmdfix_line_init 2>/dev/null || true

zle -N _cmdfix_accept_widget
bindkey "$CMDFIX_KEYBIND" _cmdfix_accept_widget
