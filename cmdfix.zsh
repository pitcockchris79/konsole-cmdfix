# Backwards-compatible entry point delegating to cmdfix_pkg/shells/zsh.zsh
_CMDFIX_SELF_DIR="${${(%):-%x}:A:h}"
[[ -f "${_CMDFIX_SELF_DIR}/cmdfix_pkg/shells/zsh.zsh" ]] && source "${_CMDFIX_SELF_DIR}/cmdfix_pkg/shells/zsh.zsh"
