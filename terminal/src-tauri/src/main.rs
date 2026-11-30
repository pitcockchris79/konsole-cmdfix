#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use portable_pty::{native_pty_system, CommandBuilder, MasterPty, PtySize};
use serde::{Deserialize, Serialize};
use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::thread;
use tauri::{AppHandle, Emitter, State};

struct PtyState {
    writer: Mutex<Option<Box<dyn Write + Send>>>,
    master: Mutex<Option<Box<dyn MasterPty + Send>>>,
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct FailedCommandEvent {
    cmd: String,
    exit_code: i32,
    output: String,
    cwd: String,
}

#[derive(Serialize, Deserialize, Clone)]
struct CmdfixResult {
    command: String,
    reason: String,
    #[serde(default)]
    error: String,
}

fn find_cmdfix_bin() -> (String, Vec<String>) {
    // Prefer sibling cmdfix.py when running from the repo, otherwise `cmdfix` in PATH
    if let Ok(exe) = std::env::current_exe() {
        let mut dir = exe.parent().map(PathBuf::from);
        for _ in 0..5 {
            if let Some(d) = dir {
                let candidate = d.join("cmdfix.py");
                if candidate.exists() {
                    return ("python3".into(), vec![candidate.to_string_lossy().into_owned()]);
                }
                dir = d.parent().map(PathBuf::from);
            } else {
                break;
            }
        }
    }
    let home_candidate = std::env::var("HOME")
        .map(|h| PathBuf::from(h).join(".local/bin/cmdfix"))
        .ok();
    if let Some(p) = home_candidate {
        if p.exists() {
            return (p.to_string_lossy().into_owned(), vec![]);
        }
    }
    ("cmdfix".into(), vec![])
}

fn strip_ansi(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut chars = input.chars().peekable();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            match chars.peek() {
                Some('[') => {
                    chars.next();
                    while let Some(nc) = chars.next() {
                        if ('@'..='~').contains(&nc) {
                            break;
                        }
                    }
                }
                Some(']') => {
                    chars.next();
                    while let Some(nc) = chars.next() {
                        if nc == '\x07' {
                            break;
                        }
                        if nc == '\x1b' && chars.peek() == Some(&'\\') {
                            chars.next();
                            break;
                        }
                    }
                }
                _ => {}
            }
        } else if c != '\r' {
            out.push(c);
        }
    }
    out
}

/// Extract OSC 7770 markers (`\x1b]7770;...\x07`) from PTY output, returning clean display text
/// and any parsed markers.
fn extract_osc_7770(chunk: &str, carry: &mut String) -> (String, Vec<String>) {
    let mut buf = String::new();
    if !carry.is_empty() {
        buf.push_str(carry);
        carry.clear();
    }
    buf.push_str(chunk);

    let mut clean = String::with_capacity(buf.len());
    let mut markers = Vec::new();
    let prefix = "\x1b]7770;";
    let mut pos = 0;

    while pos < buf.len() {
        if let Some(rel) = buf[pos..].find(prefix) {
            let start = pos + rel;
            clean.push_str(&buf[pos..start]);
            let after_prefix = start + prefix.len();
            if let Some(end_rel) = buf[after_prefix..].find('\x07') {
                let end = after_prefix + end_rel;
                markers.push(buf[after_prefix..end].to_string());
                pos = end + 1;
            } else {
                // Incomplete OSC sequence split across reads — save for next chunk
                carry.push_str(&buf[start..]);
                return (clean, markers);
            }
        } else {
            // Check if the tail could be a partial prefix of "\x1b]7770;"
            let mut keep_tail = 0;
            let tail = &buf[pos..];
            for k in (1..prefix.len()).rev() {
                if tail.len() >= k && tail.ends_with(&prefix[..k]) {
                    keep_tail = k;
                    break;
                }
            }
            if keep_tail > 0 {
                let split = buf.len() - keep_tail;
                clean.push_str(&buf[pos..split]);
                carry.push_str(&buf[split..]);
            } else {
                clean.push_str(tail);
            }
            break;
        }
    }

    (clean, markers)
}

#[tauri::command]
fn pty_start(app: AppHandle, state: State<PtyState>, cols: u16, rows: u16) -> Result<String, String> {
    let pty_system = native_pty_system();
    let pair = pty_system
        .openpty(PtySize {
            rows: rows.max(10),
            cols: cols.max(40),
            pixel_width: 0,
            pixel_height: 0,
        })
        .map_err(|e| format!("openpty failed: {e}"))?;

    let shell = std::env::var("SHELL").unwrap_or_else(|_| "/bin/zsh".into());
    let mut cmd = CommandBuilder::new(&shell);
    cmd.arg("-l");
    cmd.env("TERM", "xterm-256color");
    cmd.env("COLORTERM", "truecolor");
    cmd.env("CMDFIX_TERMINAL", "1");

    pair.slave
        .spawn_command(cmd)
        .map_err(|e| format!("spawn shell failed: {e}"))?;

    let mut reader = pair
        .master
        .try_clone_reader()
        .map_err(|e| format!("clone reader failed: {e}"))?;
    let writer = pair
        .master
        .take_writer()
        .map_err(|e| format!("take writer failed: {e}"))?;

    *state.writer.lock().unwrap() = Some(writer);
    *state.master.lock().unwrap() = Some(pair.master);

    let app_handle = Arc::new(app);
    thread::spawn(move || {
        let mut buf = [0u8; 4096];
        let mut carry = String::new();
        let mut current_cmd: Option<String> = None;
        let mut captured_output = String::new();

        loop {
            match reader.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    let raw = String::from_utf8_lossy(&buf[..n]);
                    let (clean, markers) = extract_osc_7770(&raw, &mut carry);

                    if !clean.is_empty() {
                        let _ = app_handle.emit("pty-output", &clean);
                        if current_cmd.is_some() && captured_output.len() < 4096 {
                            captured_output.push_str(&strip_ansi(&clean));
                        }
                    }

                    for m in markers {
                        if let Some(cmd_str) = m.strip_prefix("CMD;") {
                            current_cmd = Some(cmd_str.trim().to_string());
                            captured_output.clear();
                        } else if let Some(rest) = m.strip_prefix("EXIT;") {
                            let mut parts = rest.splitn(2, ';');
                            let code = parts.next().and_then(|s| s.parse::<i32>().ok()).unwrap_or(0);
                            let cwd = parts.next().unwrap_or("").to_string();
                            if let Some(cmd_str) = current_cmd.take() {
                                if code != 0 && code != 130 && code != 141 && code != 148 && !cmd_str.is_empty() {
                                    let trimmed_out: String = captured_output.chars().take(1200).collect();
                                    let _ = app_handle.emit(
                                        "cmdfix-failed",
                                        FailedCommandEvent {
                                            cmd: cmd_str,
                                            exit_code: code,
                                            output: trimmed_out,
                                            cwd,
                                        },
                                    );
                                }
                            }
                            captured_output.clear();
                        }
                    }
                }
                Err(_) => break,
            }
        }
    });

    Ok(shell)
}

#[tauri::command]
fn pty_write(state: State<PtyState>, data: String) -> Result<(), String> {
    if let Some(w) = state.writer.lock().unwrap().as_mut() {
        w.write_all(data.as_bytes()).map_err(|e| e.to_string())?;
        w.flush().map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn pty_resize(state: State<PtyState>, cols: u16, rows: u16) -> Result<(), String> {
    if let Some(m) = state.master.lock().unwrap().as_ref() {
        m.resize(PtySize {
            rows: rows.max(5),
            cols: cols.max(20),
            pixel_width: 0,
            pixel_height: 0,
        })
        .map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn run_cmdfix_cli(extra_args: Vec<String>) -> Result<String, String> {
    let (bin, mut args) = find_cmdfix_bin();
    args.extend(extra_args);
    let out = Command::new(&bin)
        .args(&args)
        .output()
        .map_err(|e| format!("failed to run {bin}: {e}"))?;
    Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

#[tauri::command]
async fn cmdfix_models() -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let raw = run_cmdfix_cli(vec!["models".into(), "--json".into()])?;
        serde_json::from_str(&raw).map_err(|e| format!("invalid models json: {e}"))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn cmdfix_fix(
    cmd: String,
    exit_code: i32,
    stderr: String,
    cwd: String,
    model: String,
) -> Result<CmdfixResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut args = vec![
            "--cmd".into(),
            cmd,
            "--exit".into(),
            exit_code.to_string(),
            "--stderr".into(),
            stderr,
            "--cwd".into(),
            cwd,
            "--json".into(),
        ];
        if !model.is_empty() {
            args.push("--model".into());
            args.push(model);
        }
        let raw = run_cmdfix_cli(args)?;
        serde_json::from_str(&raw).map_err(|e| format!("invalid cmdfix json: {e} ({raw})"))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn cmdfix_ask(query: String, model: String) -> Result<CmdfixResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut args = vec!["--ask".into(), query, "--json".into()];
        if !model.is_empty() {
            args.push("--model".into());
            args.push(model);
        }
        let raw = run_cmdfix_cli(args)?;
        serde_json::from_str(&raw).map_err(|e| format!("invalid cmdfix json: {e}"))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn cmdfix_explain(cmd: String, model: String) -> Result<CmdfixResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut args = vec!["--explain".into(), cmd, "--json".into()];
        if !model.is_empty() {
            args.push("--model".into());
            args.push(model);
        }
        let raw = run_cmdfix_cli(args)?;
        serde_json::from_str(&raw).map_err(|e| format!("invalid cmdfix json: {e}"))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn clipboard_read() -> Result<String, String> {
    let candidates: &[(&str, &[&str])] = &[
        ("wl-paste", &["--no-newline"]),
        ("xclip", &["-o", "-selection", "clipboard"]),
        ("xsel", &["-ob"]),
    ];
    for (bin, args) in candidates {
        if let Ok(out) = Command::new(bin).args(*args).output() {
            if out.status.success() {
                return Ok(String::from_utf8_lossy(&out.stdout).into_owned());
            }
        }
    }
    Err("no clipboard tool (wl-paste/xclip/xsel) available".into())
}

#[tauri::command]
fn clipboard_write(text: String) -> Result<(), String> {
    let candidates: &[(&str, &[&str])] = &[
        ("wl-copy", &[]),
        ("xclip", &["-i", "-selection", "clipboard"]),
        ("xsel", &["-ib"]),
    ];
    for (bin, args) in candidates {
        if let Ok(mut child) = Command::new(bin)
            .args(*args)
            .stdin(std::process::Stdio::piped())
            .spawn()
        {
            if let Some(mut stdin) = child.stdin.take() {
                let _ = stdin.write_all(text.as_bytes());
            }
            if let Ok(status) = child.wait() {
                if status.success() {
                    return Ok(());
                }
            }
        }
    }
    Err("no clipboard tool (wl-copy/xclip/xsel) available".into())
}

fn main() {
    tauri::Builder::default()
        .manage(PtyState {
            writer: Mutex::new(None),
            master: Mutex::new(None),
        })
        .invoke_handler(tauri::generate_handler![
            pty_start,
            pty_write,
            pty_resize,
            cmdfix_models,
            cmdfix_fix,
            cmdfix_ask,
            cmdfix_explain,
            clipboard_read,
            clipboard_write,
        ])
        .run(tauri::generate_context!())
        .expect("error while running CmdFix Terminal");
}
