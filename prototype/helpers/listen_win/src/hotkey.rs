//! Global hotkey. Emits exactly one `{"key": "toggle"}` on the chosen gesture and
//! nothing else (contract section 5; listen.swift:303-323).
//!
//! The macOS gesture is a lone Right Option tap: pressed and released alone, within
//! 0.45 s, with no other modifier held and no other key pressed in between. Holding it
//! as a modifier (Option-e for an accent) does not toggle.
//!
//! Windows has no Right Option, and session.py does not care which physical key is used,
//! so the key is the port's choice. THIS IS THE ONE OPEN DESIGN DECISION (see README).
//! Two backends, selected by the VA_LISTEN_HOTKEY environment variable:
//!
//!   tap   (default) - a lone Right Alt tap via a low-level keyboard hook
//!                     (SetWindowsHookEx WH_KEYBOARD_LL). Reproduces the exact macOS
//!                     tap-vs-hold rule, including "held as a modifier does not count".
//!                     More intrusive (a global hook) and must not swallow AltGr.
//!   chord           - Ctrl+Alt+Space via RegisterHotKey. Simplest and most reliable,
//!                     no hook, no admin, cannot eat a real keystroke, but loses the
//!                     "tap one key" feel. The recommended fallback.
//!
//! The hook never swallows the key (it always calls the next hook), so normal typing is
//! unaffected. A Right Alt pressed as AltGr arrives together with a synthetic Left Ctrl,
//! so the "no other modifier held" test rejects it: AltGr typists do not trigger toggles.

/// Which hotkey backend to run. Shared across platforms so main.rs can select one.
pub enum Mode {
    Tap,
    Chord,
}

impl Mode {
    /// tap by default (lone Right Alt); VA_LISTEN_HOTKEY=chord switches to Ctrl+Alt+Space.
    pub fn from_env() -> Mode {
        match std::env::var("VA_LISTEN_HOTKEY").as_deref() {
            Ok("chord") => Mode::Chord,
            _ => Mode::Tap,
        }
    }
}

// --------------------------------- Windows backend ----------------------------------

#[cfg(windows)]
mod imp {
    use super::Mode;
    use std::sync::{Mutex, OnceLock};
    use std::time::Instant;

    use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
        GetAsyncKeyState, RegisterHotKey, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_CONTROL,
        VK_LMENU, VK_LWIN, VK_RMENU, VK_RWIN, VK_SHIFT, VK_SPACE,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, DispatchMessageW, GetMessageW, SetWindowsHookExW, TranslateMessage,
        HC_ACTION, KBDLLHOOKSTRUCT, MSG, WH_KEYBOARD_LL, WM_HOTKEY, WM_KEYDOWN, WM_KEYUP,
        WM_SYSKEYDOWN, WM_SYSKEYUP,
    };

    /// Tap gesture state, mirroring listen.swift's Hotkey (downAt + clean).
    struct HkState {
        down: bool,       // Right Alt currently held (to ignore auto-repeat)
        clean: bool,      // the pending tap is still a lone, uncontaminated press
        down_at: Instant, // when the current Right Alt press started
    }

    static HK: OnceLock<Mutex<HkState>> = OnceLock::new();

    pub fn run(mode: Mode) {
        match mode {
            Mode::Tap => run_tap(),
            Mode::Chord => run_chord(),
        }
    }

    fn run_tap() {
        let _ = HK.set(Mutex::new(HkState {
            down: false,
            clean: false,
            down_at: Instant::now(),
        }));
        unsafe {
            let hmod = GetModuleHandleW(std::ptr::null());
            let hook = SetWindowsHookExW(WH_KEYBOARD_LL, Some(ll_keyboard_proc), hmod, 0);
            if hook.is_null() {
                crate::protocol::emit_error(
                    "couldn't install the keyboard hook; hotkey is disabled",
                );
                return;
            }
            pump(false); // a low-level hook needs its thread to run a message loop
        }
    }

    fn run_chord() {
        unsafe {
            // hwnd = null: WM_HOTKEY is posted to this thread's message queue.
            let ok = RegisterHotKey(
                std::ptr::null_mut(),
                1,
                MOD_CONTROL | MOD_ALT | MOD_NOREPEAT,
                VK_SPACE as u32,
            );
            if ok == 0 {
                crate::protocol::emit_error(
                    "couldn't register the hotkey Ctrl+Alt+Space; hotkey is disabled",
                );
                return;
            }
            pump(true);
        }
    }

    /// The thread message loop. When `watch_hotkey` is set, a WM_HOTKEY emits a toggle
    /// (chord backend); otherwise toggles come from the keyboard hook callback.
    unsafe fn pump(watch_hotkey: bool) {
        let mut msg: MSG = std::mem::zeroed();
        loop {
            let r = GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0);
            if r == 0 || r == -1 {
                break;
            }
            if watch_hotkey && msg.message == WM_HOTKEY {
                crate::protocol::emit_toggle();
            }
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    unsafe extern "system" fn ll_keyboard_proc(
        code: i32,
        wparam: windows_sys::Win32::Foundation::WPARAM,
        lparam: windows_sys::Win32::Foundation::LPARAM,
    ) -> windows_sys::Win32::Foundation::LRESULT {
        if code == HC_ACTION as i32 {
            let kb = &*(lparam as *const KBDLLHOOKSTRUCT);
            handle_key(kb.vkCode, wparam as u32);
        }
        // Never swallow the key: pass it on so typing is unaffected.
        CallNextHookEx(std::ptr::null_mut(), code, wparam, lparam)
    }

    fn handle_key(vk: u32, msg: u32) {
        let lock = match HK.get() {
            Some(l) => l,
            None => return,
        };
        let mut s = lock.lock().unwrap_or_else(|e| e.into_inner());

        let is_down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;
        let is_up = msg == WM_KEYUP || msg == WM_SYSKEYUP;
        let rmenu = VK_RMENU as u32;

        if vk != rmenu {
            // Any other real key press cancels a pending tap (listen.swift:313).
            if is_down {
                s.clean = false;
            }
            return;
        }

        if is_down {
            // Ignore auto-repeat so holding the key does not keep the timer small.
            if s.down {
                return;
            }
            s.down = true;
            s.down_at = Instant::now();
            // Clean only if no other modifier was held at press time (listen.swift:317).
            s.clean = !other_modifier_down();
        } else if is_up {
            s.down = false;
            if s.clean && s.down_at.elapsed().as_secs_f64() < 0.45 {
                s.clean = false;
                drop(s);
                crate::protocol::emit_toggle();
            }
        }
    }

    fn key_down(vk: i32) -> bool {
        // GetAsyncKeyState high bit set means the key is currently down.
        unsafe { (GetAsyncKeyState(vk) as u16 & 0x8000) != 0 }
    }

    fn other_modifier_down() -> bool {
        key_down(VK_CONTROL as i32)
            || key_down(VK_SHIFT as i32)
            || key_down(VK_LWIN as i32)
            || key_down(VK_RWIN as i32)
            || key_down(VK_LMENU as i32)
    }
}

#[cfg(windows)]
pub fn run(mode: Mode) {
    imp::run(mode);
}

// ------------------------------- non-Windows stub -----------------------------------

#[cfg(not(windows))]
pub fn run(_mode: Mode) {
    // There is no global hotkey backend off Windows. This listener targets Windows; the
    // stub only lets the crate compile on a dev machine so the audio, VAD, WAV and
    // protocol paths can be checked there. The hotkey thread simply parks.
    std::thread::park();
}
