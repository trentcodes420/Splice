use std::fs::File;
use std::io::Read;
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::{Child, Command};
use std::sync::Mutex;

use serde::Serialize;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::{Emitter, Manager, RunEvent};

struct WorkerState {
    child: Mutex<Option<Child>>,
    port: u16,
    token: String,
}

#[derive(Serialize)]
struct Session {
    base: String,
    token: String,
}

#[tauri::command]
fn worker_session(state: tauri::State<WorkerState>) -> Session {
    Session {
        base: format!("http://127.0.0.1:{}", state.port),
        token: state.token.clone(),
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let worker = start_worker();
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .manage(worker)
        .invoke_handler(tauri::generate_handler![worker_session])
        .setup(|app| {
            let import_files = MenuItem::with_id(app, "import-files", "Import Files…", true, Some("CmdOrCtrl+I"))?;
            let import_folder = MenuItem::with_id(app, "import-folder", "Import Folder…", true, None::<&str>)?;
            let undo = MenuItem::with_id(app, "undo", "Undo", true, Some("CmdOrCtrl+Z"))?;
            let redo = MenuItem::with_id(app, "redo", "Redo", true, Some("CmdOrCtrl+Shift+Z"))?;
            let quit = PredefinedMenuItem::quit(app, None)?;
            let separator = PredefinedMenuItem::separator(app)?;
            let file_menu = Submenu::with_items(app, "File", true, &[&import_files, &import_folder, &separator, &quit])?;
            let edit_menu = Submenu::with_items(app, "Edit", true, &[&undo, &redo])?;
            let menu = Menu::with_items(app, &[&file_menu, &edit_menu])?;
            app.set_menu(menu)?;
            app.on_menu_event(|app_handle, event| {
                if let Some(window) = app_handle.get_webview_window("main") {
                    let _ = window.emit("menu-action", event.id.as_ref());
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Splice")
        .run(|app, event| {
            if matches!(event, RunEvent::Exit) {
                if let Some(state) = app.try_state::<WorkerState>() {
                    if let Some(child) = state.child.lock().expect("worker lock").as_mut() {
                        let _ = child.kill();
                    }
                }
            }
        });
}

fn start_worker() -> WorkerState {
    let port = free_port();
    let token = random_token();
    let data = data_dir();
    std::fs::create_dir_all(&data).expect("application support directory");
    let worker = worker_dir();
    let uv = find_uv();
    let child = Command::new(uv)
        .args(["run", "--project", &worker.to_string_lossy(), "python", "-m", "splice"])
        .env("SPLICE_TOKEN", &token)
        .env("SPLICE_HOST", "127.0.0.1")
        .env("SPLICE_PORT", port.to_string())
        .env("SPLICE_DATA_DIR", &data)
        .current_dir(&worker)
        .spawn()
        .expect("failed to start the Splice worker");
    WorkerState {
        child: Mutex::new(Some(child)),
        port,
        token,
    }
}

fn free_port() -> u16 {
    let listener = TcpListener::bind("127.0.0.1:0").expect("free port");
    listener.local_addr().expect("port").port()
}

fn random_token() -> String {
    let mut file = File::open("/dev/urandom").expect("urandom");
    let mut bytes = [0u8; 32];
    file.read_exact(&mut bytes).expect("token");
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn data_dir() -> PathBuf {
    let home = std::env::var("HOME").unwrap_or_else(|_| ".".into());
    PathBuf::from(home).join("Library/Application Support/Splice")
}

fn worker_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../worker")
}

fn find_uv() -> PathBuf {
    if let Ok(path) = std::env::var("SPLICE_UV") {
        return PathBuf::from(path);
    }
    let home = std::env::var("HOME").unwrap_or_default();
    for candidate in [
        format!("{home}/.local/bin/uv"),
        "/opt/homebrew/bin/uv".to_string(),
        "/usr/local/bin/uv".to_string(),
    ] {
        if PathBuf::from(&candidate).exists() {
            return PathBuf::from(candidate);
        }
    }
    PathBuf::from("uv")
}
