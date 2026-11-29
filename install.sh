#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
MARKER_START="# >>> konsole-cmdfix >>>"
MARKER_END="# <<< konsole-cmdfix <<<"

mkdir -p "$BIN_DIR"
chmod +x "${REPO_DIR}/cmdfix.py"
ln -sf "${REPO_DIR}/cmdfix.py" "${BIN_DIR}/cmdfix"
echo "Linked ${BIN_DIR}/cmdfix -> ${REPO_DIR}/cmdfix.py"

install_rc() {
  local rc_file="$1"
  local shell_name="$2"
  local init_line="$3"

  mkdir -p "$(dirname "$rc_file")"
  touch "$rc_file"
  if grep -Fq "$MARKER_START" "$rc_file"; then
    echo "konsole-cmdfix block already present in ${rc_file} (left untouched)."
    return 0
  fi
  cat >> "$rc_file" <<EOF

${MARKER_START}
export PATH="\${HOME}/.local/bin:\${PATH}"
${init_line}
${MARKER_END}
EOF
  echo "Configured ${shell_name} in ${rc_file}."
}

TARGET_SHELL="${1:-$(basename "${SHELL:-zsh}")}"
case "$TARGET_SHELL" in
  zsh)
    install_rc "${HOME}/.zshrc" "zsh" 'eval "$(cmdfix init zsh)"'
    echo "Reload with: source ~/.zshrc"
    ;;
  bash)
    install_rc "${HOME}/.bashrc" "bash" 'eval "$(cmdfix init bash)"'
    echo "Reload with: source ~/.bashrc"
    ;;
  fish)
    install_rc "${HOME}/.config/fish/config.fish" "fish" 'cmdfix init fish | source'
    echo "Reload with: source ~/.config/fish/config.fish"
    ;;
  *)
    echo "Unsupported shell '${TARGET_SHELL}'. Run: ./install.sh zsh|bash|fish" >&2
    exit 2
    ;;
esac

echo "Verify backend with: cmdfix --check"
