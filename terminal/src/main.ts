import '@xterm/xterm/css/xterm.css';
import './style.css';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import { WebLinksAddon } from '@xterm/addon-web-links';
import { invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';

interface FailedCommandEvent {
  cmd: string;
  exitCode: number;
  output: string;
  cwd: string;
}

interface CmdfixResult {
  command: string;
  reason: string;
  error?: string;
}

interface ModelsResponse {
  backend: string;
  selected: string;
  models: string[];
}

const termContainer = document.getElementById('terminal-container') as HTMLDivElement;
const statusBadge = document.getElementById('status-badge') as HTMLSpanElement;
const modelSelect = document.getElementById('model-select') as HTMLSelectElement;
const autofixToggle = document.getElementById('autofix-toggle') as HTMLInputElement;

const askBtn = document.getElementById('ask-btn') as HTMLButtonElement;
const askBar = document.getElementById('ask-bar') as HTMLDivElement;
const askInput = document.getElementById('ask-input') as HTMLInputElement;
const askSubmit = document.getElementById('ask-submit') as HTMLButtonElement;
const askClose = document.getElementById('ask-close') as HTMLButtonElement;

const fixDock = document.getElementById('fix-dock') as HTMLElement;
const fixTitle = document.getElementById('fix-title') as HTMLSpanElement;
const fixMeta = document.getElementById('fix-meta') as HTMLSpanElement;
const fixCommandEl = document.getElementById('fix-command') as HTMLElement;
const fixReasonEl = document.getElementById('fix-reason') as HTMLDivElement;
const btnRun = document.getElementById('btn-run') as HTMLButtonElement;
const btnLoad = document.getElementById('btn-load') as HTMLButtonElement;
const btnExplain = document.getElementById('btn-explain') as HTMLButtonElement;
const btnCopy = document.getElementById('btn-copy') as HTMLButtonElement;
const btnDismiss = document.getElementById('btn-dismiss') as HTMLButtonElement;

let currentSuggestion = '';
let activeRequestId = 0;

const term = new Terminal({
  fontFamily: '"JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace',
  fontSize: 13.5,
  cursorBlink: true,
  scrollback: 5000,
  theme: {
    background: '#0d1117',
    foreground: '#e6edf3',
    cursor: '#3fb950',
    selectionBackground: '#264f78',
  },
});

const fitAddon = new FitAddon();
term.loadAddon(fitAddon);
term.loadAddon(new WebLinksAddon());
term.open(termContainer);
fitAddon.fit();

function syncResize() {
  fitAddon.fit();
  invoke('pty_resize', { cols: term.cols, rows: term.rows }).catch(() => {});
}

function showFixDock(title: string, meta: string, command: string, reason: string, loading = false) {
  currentSuggestion = command;
  fixTitle.textContent = title;
  fixMeta.textContent = meta;
  fixCommandEl.textContent = loading ? 'Checking local --help / man + LLM...' : command;
  fixReasonEl.textContent = reason;
  btnRun.disabled = loading || !command;
  btnLoad.disabled = loading || !command;
  btnExplain.disabled = loading || !command;
  btnCopy.disabled = loading || !command;
  fixDock.classList.remove('hidden');
  requestAnimationFrame(syncResize);
}

function hideFixDock() {
  currentSuggestion = '';
  fixDock.classList.add('hidden');
  requestAnimationFrame(syncResize);
  term.focus();
}

async function loadModels() {
  try {
    const res = await invoke<ModelsResponse>('cmdfix_models');
    statusBadge.textContent = `${res.backend}: ${res.selected}`;
    modelSelect.innerHTML = '';
    for (const m of res.models) {
      const opt = document.createElement('option');
      opt.value = m;
      opt.textContent = m;
      if (m === res.selected) opt.selected = true;
      modelSelect.appendChild(opt);
    }
  } catch {
    statusBadge.textContent = 'ollama offline';
  }
}

async function triggerAsk() {
  const query = askInput.value.trim();
  if (!query) return;
  askBar.classList.add('hidden');
  const reqId = ++activeRequestId;
  showFixDock('CmdFix Ask', query, '', '', true);
  try {
    const res = await invoke<CmdfixResult>('cmdfix_ask', {
      query,
      model: modelSelect.value || '',
    });
    if (reqId !== activeRequestId) return;
    if (res.command) {
      showFixDock('CmdFix Suggestion', query, res.command, res.reason || '');
    } else {
      showFixDock('CmdFix', 'No command generated', '', res.error || '');
    }
  } catch (err) {
    if (reqId !== activeRequestId) return;
    showFixDock('CmdFix Error', String(err), '', '');
  }
}

btnRun.addEventListener('click', () => {
  if (!currentSuggestion) return;
  const cmd = currentSuggestion;
  hideFixDock();
  invoke('pty_write', { data: `${cmd}\r` }).catch(() => {});
});

btnLoad.addEventListener('click', () => {
  if (!currentSuggestion) return;
  const cmd = currentSuggestion;
  hideFixDock();
  invoke('pty_write', { data: cmd }).catch(() => {});
});

btnExplain.addEventListener('click', async () => {
  if (!currentSuggestion) return;
  fixReasonEl.textContent = 'Explaining...';
  try {
    const res = await invoke<CmdfixResult>('cmdfix_explain', {
      cmd: currentSuggestion,
      model: modelSelect.value || '',
    });
    fixReasonEl.textContent = res.reason || 'No explanation available.';
  } catch (err) {
    fixReasonEl.textContent = `Explain failed: ${err}`;
  }
});

async function copyText(text: string) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    await invoke('clipboard_write', { text }).catch(() => {});
  }
}

async function pasteToPty() {
  let text = '';
  try {
    text = await navigator.clipboard.readText();
  } catch {
    text = await invoke<string>('clipboard_read').catch(() => '');
  }
  if (text) {
    await invoke('pty_write', { data: text }).catch(() => {});
  }
}

term.attachCustomKeyEventHandler((ev: KeyboardEvent) => {
  if (ev.type !== 'keydown') return true;
  const key = ev.key.toLowerCase();

  // Ctrl+Shift+C -> copy selection (do not send SIGINT)
  if (ev.ctrlKey && ev.shiftKey && key === 'c') {
    ev.preventDefault();
    if (term.hasSelection()) {
      void copyText(term.getSelection());
    }
    return false;
  }

  // Ctrl+Shift+V or Shift+Insert -> paste into PTY
  if ((ev.ctrlKey && ev.shiftKey && key === 'v') || (ev.shiftKey && ev.key === 'Insert')) {
    ev.preventDefault();
    void pasteToPty();
    return false;
  }

  return true;
});

btnCopy.addEventListener('click', async () => {
  if (!currentSuggestion) return;
  await copyText(currentSuggestion);
  btnCopy.textContent = 'Copied!';
  setTimeout(() => {
    btnCopy.textContent = 'Copy';
  }, 1200);
});

btnDismiss.addEventListener('click', hideFixDock);

askBtn.addEventListener('click', () => {
  askBar.classList.toggle('hidden');
  if (!askBar.classList.contains('hidden')) {
    askInput.value = '';
    askInput.focus();
  } else {
    term.focus();
  }
  requestAnimationFrame(syncResize);
});

askClose.addEventListener('click', () => {
  askBar.classList.add('hidden');
  requestAnimationFrame(syncResize);
  term.focus();
});

askSubmit.addEventListener('click', triggerAsk);
askInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') triggerAsk();
  if (e.key === 'Escape') {
    askBar.classList.add('hidden');
    requestAnimationFrame(syncResize);
    term.focus();
  }
});

window.addEventListener('keydown', (e) => {
  if (e.ctrlKey && e.key.toLowerCase() === 'k') {
    e.preventDefault();
    askBtn.click();
  } else if (e.key === 'Escape' && !fixDock.classList.contains('hidden')) {
    hideFixDock();
  }
});

window.addEventListener('resize', syncResize);

term.onData((data) => {
  invoke('pty_write', { data }).catch(() => {});
});

async function boot() {
  await listen<string>('pty-output', (event) => {
    term.write(event.payload);
  });

  await listen<FailedCommandEvent>('cmdfix-failed', async (event) => {
    if (!autofixToggle.checked) return;
    const { cmd, exitCode, output, cwd } = event.payload;
    const reqId = ++activeRequestId;
    showFixDock('CmdFix', `exit ${exitCode}: ${cmd}`, '', '', true);
    try {
      const res = await invoke<CmdfixResult>('cmdfix_fix', {
        cmd,
        exitCode,
        stderr: output,
        cwd,
        model: modelSelect.value || '',
      });
      if (reqId !== activeRequestId) return;
      if (res.command) {
        showFixDock('CmdFix Suggestion', `fixed: ${cmd}`, res.command, res.reason || '');
      } else {
        hideFixDock();
      }
    } catch {
      if (reqId !== activeRequestId) return;
      hideFixDock();
    }
  });

  await loadModels();
  await invoke('pty_start', { cols: term.cols, rows: term.rows });
  term.focus();
}

boot().catch((err) => {
  term.writeln(`\r\nCmdFix Terminal failed to start PTY: ${err}`);
});
