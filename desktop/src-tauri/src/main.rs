// Release builds on Windows: no console window behind the app.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! YomiFlow desktop shell (docs/adr/0011-local-api-and-sidecar.md).
//!
//! Owns the Python sidecar: picks a random token, hands it over on the child's stdin (never
//! argv, which other local users can read), waits for `READY <port>`, then gives port+token to
//! the WebView. Shutdown closes the child's stdin, which makes the sidecar exit; if the shell
//! crashes, the OS closes the pipe for us, so the sidecar never outlives the shell.

mod closing;
mod dropped;
mod sidecar;
mod updater;

use std::time::Duration;

use tauri::webview::PageLoadEvent;
use tauri::{AppHandle, DragDropEvent, Emitter, Manager, RunEvent, WindowEvent};
use tauri_plugin_notification::NotificationExt;

use closing::Unsaved;
use dropped::Dropped;
use sidecar::{start_sidecar, stop_sidecar, Sidecar};
use updater::CachedUpdate;

#[tauri::command]
fn smoke_done(app: AppHandle, ok: bool, detail: String) {
    // CI smoke-tests the release binary, so this cannot be compiled out; outside a smoke
    // run it must not let the page quit the app.
    let Ok(mode) = std::env::var("YOMIFLOW_SMOKE") else {
        return;
    };
    if mode == "unsaved" {
        app.state::<Unsaved>().set(true);
    }
    println!("SMOKE {} {}", if ok { "OK" } else { "FAIL" }, detail);
    // "hold" keeps the app open so the CI harness can kill the shell and check for orphans;
    // "unsaved" so that it can press Cmd+Q as if the page held words that are not saved.
    if mode != "hold" && mode != "unsaved" {
        app.exit(if ok { 0 } else { 1 });
    }
}

/// System notification when a job ends, only if the window is not in front (the page shows
/// its own message otherwise). Returns whether one was shown.
#[tauri::command]
fn notify(app: AppHandle, title: String, body: String) -> Result<bool, String> {
    let focused = app
        .get_webview_window("main")
        .and_then(|w| w.is_focused().ok())
        .unwrap_or(false);
    if focused {
        return Ok(false);
    }
    app.notification()
        .builder()
        .title(title)
        .body(body)
        .show()
        .map_err(|e| e.to_string())?;
    Ok(true)
}

fn main() {
    if std::env::var("YOMIFLOW_SMOKE").is_ok() {
        // CI must never hang on a broken WebView.
        std::thread::spawn(|| {
            std::thread::sleep(Duration::from_secs(120));
            println!("SMOKE FAIL timeout");
            std::process::exit(3);
        });
    }
    let mut context = tauri::generate_context!();
    if cfg!(target_os = "linux") {
        // The page is not told about dropped files there (`dropped.rs`). Elsewhere it is, and the
        // shell taking the drop would keep them from it.
        for window in &mut context.config_mut().app.windows {
            window.drag_drop_enabled = true;
        }
    }
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_notification::init())
        .invoke_handler(tauri::generate_handler![
            sidecar::sidecar_info,
            smoke_done,
            updater::update_status,
            updater::update_check,
            updater::update_install,
            notify,
            closing::set_unsaved,
            closing::close_window,
            dropped::dropped_files,
            dropped::dropped_file
        ])
        // Before the window exists: its page loads while `setup` has not run yet.
        .manage(Unsaved::default())
        .on_page_load(|webview, load| {
            if load.event() == PageLoadEvent::Started {
                webview.state::<Unsaved>().set(false); // what the last page held is gone
            }
        })
        .on_window_event(|window, event| match event {
            WindowEvent::DragDrop(DragDropEvent::Drop { paths, .. }) => {
                window.state::<Dropped>().take(paths);
            }
            WindowEvent::CloseRequested { api, .. }
                if window.state::<Unsaved>().ask() && window.emit("close-asked", ()).is_ok() =>
            {
                api.prevent_close();
                let _ = window.unminimize(); // or nobody sees the question
                let _ = window.set_focus();
            }
            _ => {}
        })
        .setup(|app| {
            // Never fails and never waits: a setup error makes Tauri panic, which closed the
            // app silently; `sidecar_info` reports a failed start to the page instead.
            app.manage(Sidecar::default());
            app.manage(CachedUpdate::default());
            app.manage(Dropped::default());
            start_sidecar(app.handle().clone());
            if cfg!(target_os = "macos") {
                if let Err(e) = closing::quit_closes_window(app) {
                    eprintln!("the menu keeps its own Quit: {e}");
                }
            }
            Ok(())
        })
        .build(context)
        .expect("error while building YomiFlow");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            stop_sidecar(handle);
        }
    });
}
