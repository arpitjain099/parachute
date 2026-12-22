// Parachute: menu bar shell around the local server.
//
// The shell starts the bundled server (or uses one that is already running),
// puts an icon in the menu bar, and shows pages the server serves. It polls
// GET /api/ui to show the listening pill and the confirmation card.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{self, OpenOptions};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use tauri::image::Image;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{
    AppHandle, Manager, PhysicalPosition, RunEvent, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent,
};

const PORT: u16 = 8765;
const POPOVER: (f64, f64) = (380.0, 600.0);
// Tall enough for a six-line answer; the pill sits at the bottom and the window ignores clicks.
const PILL: (f64, f64) = (640.0, 260.0);
const CONFIRM: (f64, f64) = (460.0, 620.0);
// The session bar under the menu bar: state, what it heard, pause and stop. Clickable.
const ORB: (f64, f64) = (600.0, 150.0);

// The hotkey wording differs per platform: the listener binds Right Option on macOS
// and Right Alt on Windows.
#[cfg(target_os = "windows")]
const TALK_LABEL: &str = "Start or end a session (tap Right Alt)";
#[cfg(not(target_os = "windows"))]
const TALK_LABEL: &str = "Start or end a session (tap Right Option)";


struct Server(Mutex<Option<Child>>);

fn base() -> String {
    format!("http://127.0.0.1:{PORT}")
}

fn page(name: &str) -> WebviewUrl {
    WebviewUrl::External(format!("{}/app/{}.html", base(), name).parse().expect("valid url"))
}

fn agent() -> ureq::Agent {
    ureq::AgentBuilder::new()
        .timeout(Duration::from_millis(1500))
        .build()
}

fn healthy() -> bool {
    agent().get(&format!("{}/health", base())).call().is_ok()
}

fn get_json(path: &str) -> Option<serde_json::Value> {
    agent()
        .get(&format!("{}{}", base(), path))
        .call()
        .ok()?
        .into_json()
        .ok()
}

/// Starts, pauses or ends a session (prototype/session.py).
fn session(action: &str) {
    let _ = agent()
        .post(&format!("{}/api/session", base()))
        .set("Origin", &base())
        .send_json(serde_json::json!({ "action": action }));
}

fn log_path() -> PathBuf {
    #[cfg(target_os = "windows")]
    let dir = {
        let base = std::env::var("LOCALAPPDATA")
            .unwrap_or_else(|_| std::env::temp_dir().to_string_lossy().into_owned());
        PathBuf::from(base).join("Parachute").join("logs")
    };
    #[cfg(not(target_os = "windows"))]
    let dir = {
        let home = std::env::var("HOME").unwrap_or_else(|_| "/tmp".into());
        PathBuf::from(home).join("Library/Logs/voice-agent")
    };
    let _ = fs::create_dir_all(&dir);
    dir.join("app-server.log")
}

/// Starts the bundled server unless one already answers on the port.
fn start_server() -> Option<Child> {
    if healthy() {
        return None;
    }
    let exe = std::env::current_exe().ok()?;
    #[cfg(target_os = "windows")]
    let bin = exe.parent()?.join("voice-agent-server.exe");
    #[cfg(not(target_os = "windows"))]
    let bin = exe.parent()?.join("voice-agent-server");
    if !bin.exists() {
        eprintln!("voice-agent-server not found next to the app; start `./va serve` yourself.");
        return None;
    }
    let log = OpenOptions::new().create(true).append(true).open(log_path()).ok()?;
    let err = log.try_clone().ok()?;
    let mut cmd = Command::new(bin);
    cmd.env("VA_APP_PID", std::process::id().to_string())
        .arg("serve")
        .arg("--port")
        .arg(PORT.to_string())
        .stdin(Stdio::null())
        .stdout(Stdio::from(log))
        .stderr(Stdio::from(err));
    // No flashing console window when the frozen server starts on Windows.
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd.spawn().ok()
}

fn wait_healthy(limit: Duration) -> bool {
    let t0 = Instant::now();
    while t0.elapsed() < limit {
        if healthy() {
            return true;
        }
        thread::sleep(Duration::from_millis(200));
    }
    false
}

fn build_window(app: &AppHandle, label: &str) -> tauri::Result<WebviewWindow> {
    let b = WebviewWindowBuilder::new(app, label, page(label));
    let b = match label {
        "popover" => b
            .title("Parachute")
            .inner_size(POPOVER.0, POPOVER.1)
            .decorations(false)
            .transparent(true)
            .resizable(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .visible(false),
        "pill" => b
            .title("Parachute")
            .inner_size(PILL.0, PILL.1)
            .decorations(false)
            .transparent(true)
            .shadow(false)
            .resizable(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .focused(false)
            .visible_on_all_workspaces(true)
            .visible(false),
        "orb" => b
            .title("Parachute: session")
            .inner_size(ORB.0, ORB.1)
            .decorations(false)
            .transparent(true)
            .shadow(false)
            .resizable(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .focused(false)
            .visible_on_all_workspaces(true)
            .visible(false),
        "confirm" => b
            .title("Parachute: confirm")
            .inner_size(CONFIRM.0, CONFIRM.1)
            .decorations(false)
            .transparent(true)
            .resizable(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .visible_on_all_workspaces(true)
            .visible(false),
        "onboarding" => {
            let b = b.title("Welcome to Parachute").inner_size(820.0, 640.0).resizable(false).center();
            #[cfg(target_os = "macos")]
            let b = b.title_bar_style(tauri::TitleBarStyle::Overlay).hidden_title(true);
            b
        }
        _ => {
            let b = b
                .title("Parachute Settings")
                .inner_size(1040.0, 700.0)
                .min_inner_size(820.0, 560.0)
                .center();
            #[cfg(target_os = "macos")]
            let b = b.title_bar_style(tauri::TitleBarStyle::Overlay).hidden_title(true);
            b
        }
    };
    let w = b.build()?;
    if label == "pill" {
        let _ = w.set_ignore_cursor_events(true);
    }
    Ok(w)
}

fn window(app: &AppHandle, label: &str) -> Option<WebviewWindow> {
    app.get_webview_window(label)
        .or_else(|| build_window(app, label).ok())
}

fn show_main(app: &AppHandle, label: &str) {
    if let Some(w) = window(app, label) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

/// Places a fixed-size window on the primary screen: "bottom" centre or "top-right".
fn place(w: &WebviewWindow, size: (f64, f64), at: &str) {
    if let Ok(Some(m)) = w.primary_monitor() {
        let scale = m.scale_factor();
        let (mw, mh) = (m.size().width as f64, m.size().height as f64);
        let (ox, oy) = (m.position().x as f64, m.position().y as f64);
        let (ww, wh) = (size.0 * scale, size.1 * scale);
        let (x, y) = if at == "bottom" {
            (ox + (mw - ww) / 2.0, oy + mh - wh - 110.0 * scale)
        } else if at == "top" {
            (ox + (mw - ww) / 2.0, oy + 30.0 * scale)
        } else if at == "under-orb" {
            // Answers sit right under the session bar, where the eyes already are.
            (ox + (mw - ww) / 2.0, oy + (30.0 + ORB.1 + 2.0) * scale)
        } else {
            (ox + mw - ww - 20.0 * scale, oy + 40.0 * scale)
        };
        let _ = w.set_position(PhysicalPosition::new(x, y));
    }
}

// Only called from the macOS confirm-hide path below; dead on other targets.
#[cfg_attr(not(target_os = "macos"), allow(dead_code))]
fn any_main_window_visible(app: &AppHandle) -> bool {
    ["onboarding", "settings"].iter().any(|l| {
        app.get_webview_window(l)
            .and_then(|w| w.is_visible().ok())
            .unwrap_or(false)
    })
}

/// Shows and hides the pill and the confirmation card to match the server.
fn watch(app: AppHandle) {
    let mut pill_on = false;
    let mut pill_top = false;
    let mut confirm_on = false;
    let mut orb_on = false;
    loop {
        thread::sleep(Duration::from_millis(250));
        let Some(ui) = get_json("/api/ui") else { continue };
        let want_orb = ui["session"]["state"].as_str().map(|s| s != "off").unwrap_or(false);
        if want_orb != orb_on {
            let a = app.clone();
            let _ = app.run_on_main_thread(move || {
                if let Some(o) = a.get_webview_window("orb") {
                    if want_orb {
                        place(&o, ORB, "top");
                        let _ = o.show();
                    } else {
                        let _ = o.hide();
                    }
                }
            });
            orb_on = want_orb;
        }
        let has_prompt = !ui["prompt"].is_null();
        let phase = ui["phase"].as_str().unwrap_or("idle").to_string();
        // In a session the bar already says "Working" and what it heard, so the pill only
        // carries the answer, under the bar.
        let want_pill = phase != "idle" && !has_prompt && !(orb_on && phase == "working");
        let top = orb_on;
        if want_pill != pill_on || has_prompt != confirm_on || (want_pill && top != pill_top) {
            let a = app.clone();
            let (wp, wc, was_confirm) = (want_pill, has_prompt, confirm_on);
            let _ = app.run_on_main_thread(move || {
                if let Some(p) = a.get_webview_window("pill") {
                    if wp {
                        place(&p, PILL, if top { "under-orb" } else { "bottom" });
                        let _ = p.show();
                    } else {
                        let _ = p.hide();
                    }
                }
                if let Some(c) = a.get_webview_window("confirm") {
                    if wc {
                        place(&c, CONFIRM, "top-right");
                        let _ = c.show();
                        let _ = c.set_focus();
                    } else if was_confirm {
                        let _ = c.hide();
                        // Give the keyboard back to the app the user was in.
                        #[cfg(target_os = "macos")]
                        if !any_main_window_visible(&a) {
                            let _ = a.hide();
                        }
                    }
                }
            });
            pill_on = want_pill;
            pill_top = top;
            confirm_on = has_prompt;
        }
    }
}

fn toggle_popover(app: &AppHandle, rect: Option<tauri::Rect>) {
    let Some(w) = window(app, "popover") else { return };
    if w.is_visible().unwrap_or(false) {
        let _ = w.hide();
        return;
    }
    if let Some(r) = rect {
        let scale = w.scale_factor().unwrap_or(2.0);
        let pos = r.position.to_physical::<f64>(scale);
        let size = r.size.to_physical::<f64>(scale);
        let x = pos.x + size.width / 2.0 - POPOVER.0 * scale / 2.0;
        let y = pos.y + size.height + 6.0 * scale;
        let _ = w.set_position(PhysicalPosition::new(x.max(8.0), y));
    }
    let _ = w.eval("window.dispatchEvent(new Event('focus'))");
    let _ = w.show();
    let _ = w.set_focus();
}

fn stop_server(app: &AppHandle) {
    if let Some(state) = app.try_state::<Server>() {
        if let Some(mut child) = state.0.lock().unwrap().take() {
            // SIGTERM first: the PyInstaller launcher passes it on to the real server, which
            // SIGKILL cannot do, and the server's own children (the listener, mac-cua) then
            // see their stdin close and exit.
            #[cfg(not(target_os = "windows"))]
            {
                let _ = Command::new("kill").arg("-TERM").arg(child.id().to_string()).status();
                for _ in 0..30 {
                    if matches!(child.try_wait(), Ok(Some(_))) {
                        return;
                    }
                    thread::sleep(Duration::from_millis(100));
                }
                let _ = child.kill();
                let _ = child.wait();
            }
            // Windows has no SIGTERM: taskkill /T ends the server and the whole tree it owns
            // (the listener and the UIA bridge), which closing stdin alone would not guarantee.
            #[cfg(target_os = "windows")]
            {
                let _ = Command::new("taskkill")
                    .args(["/PID", &child.id().to_string(), "/T", "/F"])
                    .status();
                let _ = child.wait();
            }
        }
    }
}

#[tauri::command]
fn open_window(app: AppHandle, name: String) -> Result<(), String> {
    match name.as_str() {
        "settings" | "onboarding" => {
            if let Some(p) = app.get_webview_window("popover") {
                let _ = p.hide();
            }
            show_main(&app, &name);
            Ok(())
        }
        "popover" => {
            toggle_popover(&app, None);
            Ok(())
        }
        _ => Err("unknown window".into()),
    }
}

#[tauri::command]
fn close_window(app: AppHandle, name: String) -> Result<(), String> {
    let w = app.get_webview_window(&name).ok_or("no such window")?;
    match name.as_str() {
        "settings" | "onboarding" => w.close().map_err(|e| e.to_string()),
        _ => w.hide().map_err(|e| e.to_string()),
    }
}

/// The confirmation card asks for the height of its content, so a one-line
/// question is a small card and a long file list is a tall one.
#[tauri::command]
fn fit_window(app: AppHandle, name: String, height: f64) -> Result<(), String> {
    if name != "confirm" {
        return Err("only the confirmation card resizes".into());
    }
    let w = app.get_webview_window(&name).ok_or("no such window")?;
    let h = height.clamp(160.0, 760.0);
    w.set_size(tauri::LogicalSize::new(CONFIRM.0, h)).map_err(|e| e.to_string())?;
    place(&w, (CONFIRM.0, h), "top-right");
    Ok(())
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    stop_server(&app);
    app.exit(0);
}

fn main() {
    let app = tauri::Builder::default()
        // One copy at a time: opening it again (even a copy from another folder) shows the
        // running one's Settings and exits, so there is never a second menu bar icon.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| show_main(app, "settings")))
        .manage(Server(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![open_window, close_window, fit_window, quit_app])
        .on_window_event(|w, e| {
            if let WindowEvent::Focused(false) = e {
                if w.label() == "popover" {
                    let _ = w.hide();
                }
            }
        })
        .setup(|app| {
            // A normal app: a Dock icon while it runs (clicking it opens Settings), plus the menu bar icon.
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Regular);

            let menu = Menu::with_items(
                app,
                &[
                    &MenuItem::with_id(app, "talk", TALK_LABEL, true, None::<&str>)?,
                    &PredefinedMenuItem::separator(app)?,
                    &MenuItem::with_id(app, "settings", "Settings...", true, None::<&str>)?,
                    &MenuItem::with_id(app, "onboarding", "Set up again", true, None::<&str>)?,
                    &MenuItem::with_id(app, "update", "Check for Updates...", true, None::<&str>)?,
                    &PredefinedMenuItem::separator(app)?,
                    &MenuItem::with_id(app, "quit", "Quit Parachute", true, None::<&str>)?,
                ],
            )?;
            TrayIconBuilder::with_id("main")
                .icon_templated(Image::from_bytes(include_bytes!("../icons/tray@2x.png"))?)
                .tooltip("Parachute")
                .menu(&menu)
                .show_menu_on_left_click(false)
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "talk" => {
                        thread::spawn(|| session("toggle"));
                    }
                    "settings" => show_main(app, "settings"),
                    "onboarding" => show_main(app, "onboarding"),
                    "update" => {
                        // Ask the server (it checks GitHub, cached) and open the right page to download.
                        thread::spawn(|| {
                            let url = get_json("/api/version")
                                .and_then(|v| v.get("url").and_then(|u| u.as_str()).map(String::from))
                                .unwrap_or_else(|| {
                                    "https://github.com/arpitjain099/parachute/releases".into()
                                });
                            #[cfg(target_os = "windows")]
                            let _ = Command::new("cmd").args(["/C", "start", "", &url]).spawn();
                            #[cfg(not(target_os = "windows"))]
                            let _ = Command::new("open").arg(url).spawn();
                        });
                    }
                    "quit" => {
                        stop_server(app);
                        app.exit(0);
                    }
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        rect,
                        ..
                    } = event
                    {
                        toggle_popover(tray.app_handle(), Some(rect));
                    }
                })
                .build(app)?;

            let handle = app.handle().clone();
            thread::spawn(move || {
                let child = start_server();
                if let Some(state) = handle.try_state::<Server>() {
                    *state.0.lock().unwrap() = child;
                }
                if !wait_healthy(Duration::from_secs(30)) {
                    eprintln!("Parachute server did not start; see {}", log_path().display());
                    return;
                }
                let onboarded = get_json("/api/onboarding")
                    .and_then(|v| v["done"].as_bool())
                    .unwrap_or(true);
                let h = handle.clone();
                let _ = handle.run_on_main_thread(move || {
                    for l in ["pill", "confirm", "popover", "orb"] {
                        let _ = window(&h, l);
                    }
                    if !onboarded {
                        show_main(&h, "onboarding");
                    }
                });
                watch(handle);
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Parachute");

    app.run(|app, event| match event {
        // Closing its windows does not quit it; Quit (menu bar, Dock or Command-Q) does.
        RunEvent::ExitRequested { api, code, .. } if code.is_none() => api.prevent_exit(),
        RunEvent::Exit => stop_server(app),
        // Clicking the Dock icon or opening the app again (Spotlight, Finder) shows Settings:
        // on a crowded menu bar the notch can hide the icon, and this is the way back in.
        #[cfg(target_os = "macos")]
        RunEvent::Reopen { .. } => show_main(app, "settings"),
        _ => {}
    });
}
