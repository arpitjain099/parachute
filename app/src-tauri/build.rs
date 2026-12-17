fn main() {
    // Declare the app's own commands so the capability can grant them to the
    // pages the local server serves (remote pages get nothing by default).
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&["open_window", "close_window", "fit_window", "quit_app"]),
    ))
    .expect("failed to run tauri-build");
}
