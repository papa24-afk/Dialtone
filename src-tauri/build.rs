use std::path::Path;

fn main() {
    // The Python modem bridge is compiled by PyInstaller and embedded into Dialtone.exe,
    // so the final app is a single portable file. Fail early with a clear message if it
    // has not been built yet.
    let backend = Path::new("binaries").join("modem_bridge.exe");
    println!("cargo:rerun-if-changed=binaries/modem_bridge.exe");
    if !backend.exists() {
        panic!(
            "\n\nMissing src-tauri/binaries/modem_bridge.exe.\n\
             Build the Python backend first:  npm run build:backend\n\
             (or just run `npm run build`, which does both steps)\n\n"
        );
    }
    tauri_build::build()
}
