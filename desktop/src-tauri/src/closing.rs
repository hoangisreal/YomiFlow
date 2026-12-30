//! Closing the window while the page holds words that are not saved
//! (`beforeClose` in `lib/desktop/desktop.ts`): the page is asked first.
//!
//! The page's own `onCloseRequested` is not used: its listener outlives a reload of the page, and
//! then nobody is left to close the window.

use std::sync::atomic::{AtomicBool, Ordering};

use tauri::menu::MenuItem;
use tauri::{App, Manager, State, Window};

#[derive(Default)]
pub(crate) struct Unsaved(AtomicBool);

impl Unsaved {
    pub(crate) fn set(&self, unsaved: bool) {
        self.0.store(unsaved, Ordering::SeqCst);
    }

    /// Whether to ask the page. Yes only once until the page says again that it holds something,
    /// as it does on hearing the question: a page that hangs cannot keep the window open.
    pub(crate) fn ask(&self) -> bool {
        self.0.swap(false, Ordering::SeqCst)
    }
}

#[tauri::command]
pub(crate) fn set_unsaved(state: State<'_, Unsaved>, unsaved: bool) {
    state.set(unsaved);
}

/// The reader said yes: close without asking again.
#[tauri::command]
pub(crate) fn close_window(window: Window) -> Result<(), String> {
    window.destroy().map_err(|e| e.to_string())
}

/// For macOS, where the Quit of Tauri's default menu (Cmd+Q) ends the app without a word to its
/// window: a Quit in its place that closes the window. The Dock's Quit and logging out still end
/// the app at once.
pub(crate) fn quit_closes_window(app: &App) -> tauri::Result<()> {
    let first = app.menu().map(|menu| menu.items()).transpose()?;
    let Some(app_menu) = first.as_ref().and_then(|items| items.first()?.as_submenu()) else {
        return Ok(());
    };
    let text = format!("Quit {}", app.package_info().name);
    let quit = MenuItem::with_id(app, "quit", text, true, Some("Cmd+Q"))?;
    let end = app_menu.items()?.len();
    app_menu.append(&quit)?;
    app_menu.remove_at(end.saturating_sub(1))?;
    app.on_menu_event(|app, event| {
        if event.id() == "quit" {
            match app.get_webview_window("main") {
                Some(window) if window.close().is_ok() => {}
                _ => app.exit(0),
            }
        }
    });
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::Unsaved;

    #[test]
    fn asks_once_until_the_page_answers() {
        let unsaved = Unsaved::default();
        assert!(!unsaved.ask());
        unsaved.set(true);
        assert!(unsaved.ask());
        assert!(!unsaved.ask());
        unsaved.set(true); // the page heard the question
        assert!(unsaved.ask());
        unsaved.set(true);
        unsaved.set(false); // saved, or the page was loaded again
        assert!(!unsaved.ask());
    }
}
