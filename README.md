# CmdFix (Stage 1 CLI + Stage 2 Local-First Terminal)

Stop digging through `--help`, man pages, and Google when a command fails.

**CmdFix** grounds a local LLM (Ollama by default, or any OpenAI-compatible endpoint) in your machine's own live `--help`, subcommand help, and `man` pages to fix failed commands across **every binary in `$PATH`**.

## Stage 1 — Cross-Shell CLI & Plugin (Zsh, Bash, Fish)

Works inside Konsole, Kitty, Alacritty, Ghostty, GNOME Terminal, macOS iTerm2, and WSL. Zero Python dependencies.

### Install

```bash
# Quick local install (auto-detects zsh/bash/fish)
bash install.sh

# Or via pipx / pip
pipx install .
eval "$(cmdfix init zsh)"   # or bash; for fish: cmdfix init fish | source
```

### Usage

- **Auto-suggest**: Any non-zero exit triggers a background lookup (0ms prompt lag) and shows the fix below your prompt. Press **`Ctrl+G`** to load it into your prompt buffer.
- **`fix`**: Load the fix for the last command.
- **`fix <plain English>`**: e.g. `fix set wlan1 unmanaged in nmcli` — generates a grounded command into your next prompt without auto-running it.
- **`cmdfix --explain "<cmd>"`**: Plain-English breakdown of any command.
- **`cmdfix-toggle`**: Pause/resume auto-suggest in the current tab.
- **`cmdfix models`**: List available models on your active backend.
- **`cmdfix config`**: Show or update persistent settings (`~/.config/cmdfix/config.json`):
  ```bash
  cmdfix config --set model=qwen2.5:7b-instruct-q4_K_M
  cmdfix config --set backend=openai --set openai_base_url=http://127.0.0.1:8080/v1
  ```

---

## Stage 2 — CmdFix Terminal (`terminal/`)

A native Linux desktop terminal built with **Tauri 2 + `xterm.js` + `portable-pty`** that shares the same `cmdfix` engine:

- Real PTY (`vim`, `htop`, `sudo`, ANSI truecolor, resize)
- Invisible OSC 7770 markers capture **actual stderr/stdout** + exact exit codes
- Clickable bottom **Fix Card**: **Run ⏎**, **Load into Prompt**, **Explain**, **Copy**, **Dismiss**
- Top-bar live **Model Picker** + **`Ctrl+K` Ask bar** + **Auto-Fix toggle**

### Run / Build Stage 2

```bash
cd terminal
npm install
npm run build
cd src-tauri && cargo build --release
# Binary: terminal/src-tauri/target/release/cmdfix-terminal
```

---

## Support

CmdFix is free and open-source (MIT). If it saves you time, you can star the repo or support development via [GitHub Sponsors](https://github.com/sponsors/pitcockchris79).

