// Dialtone desktop shell (Tauri / Rust).
//
// Responsibilities:
//   1. Show the UI (src/ui, embedded into the binary at build time).
//   2. Start the Python modem bridge (embedded PyInstaller binary) on 127.0.0.1:8765,
//      unless one is already running, and stop it again when the app exits.
//   3. Allow only one Dialtone window at a time (two would fight over the modem COM ports).

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;

use tauri::{Manager, RunEvent, UserAttentionType};

/// The PyInstaller-built backend, embedded so Dialtone ships as one portable .exe.
static BACKEND_EXE: &[u8] = include_bytes!(concat!(env!("CARGO_MANIFEST_DIR"), "/binaries/modem_bridge.exe"));

const BACKEND_PORT: u16 = 8765;
const CREATE_NO_WINDOW: u32 = 0x0800_0000;
const MAX_LOG_BYTES: u64 = 5 * 1024 * 1024;

struct BackendProcess(Mutex<Option<Child>>);

/// Returns true if something on the backend port answers /api/status with HTTP 200.
fn backend_is_running() -> bool {
    let addr = SocketAddr::from(([127, 0, 0, 1], BACKEND_PORT));
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(400)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let request = format!("GET /api/status HTTP/1.0\r\nHost: 127.0.0.1:{BACKEND_PORT}\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 32];
    match stream.read(&mut buf) {
        // Expect a status line such as "HTTP/1.0 200 OK".
        Ok(n) if n >= 12 => buf.starts_with(b"HTTP/1.") && buf[8..n].trim_ascii_start().starts_with(b"200"),
        _ => false,
    }
}

/// Writes the embedded backend to disk, reusing an identical copy if one is already there.
fn extract_backend(dir: &Path) -> std::io::Result<PathBuf> {
    fs::create_dir_all(dir)?;
    let target = dir.join("modem_bridge.exe");
    if let Ok(meta) = fs::metadata(&target) {
        if meta.len() == BACKEND_EXE.len() as u64 {
            if let Ok(existing) = fs::read(&target) {
                if existing == BACKEND_EXE {
                    return Ok(target);
                }
            }
        }
    }
    // Write to a temp name first so a half-written file is never executed.
    let tmp = dir.join("modem_bridge.exe.tmp");
    {
        let mut f = File::create(&tmp)?;
        f.write_all(BACKEND_EXE)?;
        f.sync_all()?;
    }
    if target.exists() {
        fs::remove_file(&target)?;
    }
    fs::rename(&tmp, &target)?;
    Ok(target)
}

/// Opens the backend log for appending, rotating it once it grows past MAX_LOG_BYTES.
fn open_log(log_dir: &Path) -> std::io::Result<File> {
    fs::create_dir_all(log_dir)?;
    let log = log_dir.join("backend.log");
    if fs::metadata(&log).map(|m| m.len() > MAX_LOG_BYTES).unwrap_or(false) {
        let _ = fs::rename(&log, log_dir.join("backend.old.log"));
    }
    OpenOptions::new().create(true).append(true).open(log)
}

fn append_log(log_dir: &Path, line: &str) {
    if let Ok(mut f) = open_log(log_dir) {
        let _ = writeln!(f, "[SHELL] {line}");
    }
}

/// %APPDATA%\Dialtone: the same folder the Python backend uses when run from source,
/// so contacts, call history and messages are shared between both ways of running it.
fn data_dir(app: &tauri::AppHandle) -> PathBuf {
    app.path()
        .data_dir()
        .map(|d| d.join("Dialtone"))
        .unwrap_or_else(|_| std::env::temp_dir().join("Dialtone"))
}

fn start_backend(app: &tauri::AppHandle) -> Result<Child, String> {
    let data = data_dir(app);
    let log_dir = data.join("logs");
    let local = app
        .path()
        .app_local_data_dir()
        .unwrap_or_else(|_| data.clone());

    let exe = extract_backend(&local.join("backend")).map_err(|e| format!("extracting backend failed: {e}"))?;
    let log = open_log(&log_dir).map_err(|e| format!("opening log failed: {e}"))?;
    let log_err = log.try_clone().map_err(|e| format!("opening log failed: {e}"))?;

    Command::new(&exe)
        .current_dir(&data)
        .env("DIALTONE_DATA_DIR", &data)
        .env("DIALTONE_PARENT_PID", std::process::id().to_string())
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(log_err))
        .creation_flags(CREATE_NO_WINDOW)
        .spawn()
        .map_err(|e| format!("starting {} failed: {e}", exe.display()))
}

/// Called when Dialtone quits.
fn stop_backend(app: &tauri::AppHandle) {
    // The backend watches this process (DIALTONE_PARENT_PID). When the shell exits it
    // restarts a Huawei stick back to internet mode, closes the COM ports and exits within
    // about a second (and force-exits after 6 s). So it is left to shut itself down rather
    // than being killed here, which would leave the stick in voice mode.
    let state = app.state::<BackendProcess>();
    let child = state.0.lock().ok().and_then(|mut guard| guard.take());
    if let Some(child) = child {
        let log_dir = data_dir(app).join("logs");
        append_log(&log_dir, &format!("Leaving backend (pid {}) to shut itself down.", child.id()));
    }
}

/// Called by the UI when an incoming call starts and stops ringing. Shows the window above
/// the others and flashes the taskbar button, so a call isn't missed while Dialtone is
/// minimized or covered.
#[tauri::command]
fn incoming_call_alert(window: tauri::WebviewWindow, ringing: bool) {
    if ringing {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_always_on_top(true);
        let _ = window.request_user_attention(Some(UserAttentionType::Critical));
    } else {
        let _ = window.set_always_on_top(false);
        let _ = window.request_user_attention(None);
    }
}

fn main() {
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            // A second launch just brings the existing window to the front.
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .manage(BackendProcess(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![incoming_call_alert])
        .setup(|app| {
            let handle = app.handle().clone();
            // Start the backend off the UI thread; the UI retries until it answers.
            std::thread::spawn(move || {
                let log_dir = data_dir(&handle).join("logs");
                // A backend from a Dialtone that was just closed may still be shutting down
                // (it exits about a second after its window); give it a moment to go.
                for _ in 0..12 {
                    if !backend_is_running() {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(250));
                }
                if backend_is_running() {
                    append_log(&log_dir, "Backend already running on port 8765; attaching to it.");
                    return;
                }
                match start_backend(&handle) {
                    Ok(child) => {
                        append_log(&log_dir, &format!("Started backend (pid {}).", child.id()));
                        if let Ok(mut guard) = handle.state::<BackendProcess>().0.lock() {
                            *guard = Some(child);
                        }
                    }
                    Err(e) => append_log(&log_dir, &format!("ERROR: {e}")),
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Dialtone");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            stop_backend(handle);
        }
    });
}
