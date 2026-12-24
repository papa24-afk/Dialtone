# Dialtone Installation & Build Guide

This document describes how to set up, build, and run Dialtone on Windows 10 and Windows 11 (64-bit).

---

## Table of Contents
1. [Prerequisites](#prerequisites)
2. [Running from Source](#running-from-source)
3. [Building Standalone Distribution](#building-standalone-distribution)
4. [Hardware Requirements](#hardware-requirements)
5. [Windows Driver Requirements](#windows-driver-requirements)

---

## 1. Prerequisites

To run or build Dialtone from source, ensure you have:
- **Operating System:** Windows 10 (64-bit) or Windows 11 (64-bit).
- **Node.js:** Node.js 18.x or later with `npm`.
- **Python:** Python 3.10 to 3.14 (64-bit).
- **Git:** Git for Windows.

Dialtone's core backend utilizes the Python standard library and low-level Win32 `ctypes` bindings (`kernel32.dll`, `winmm.dll`), which eliminates complex C++ compiler toolchains during standard execution.

---

## 2. Running from Source

1. **Clone the repository:**
   ```bash
   git clone https://github.com/papa24-afk/Dialtone.git
   cd Dialtone
   ```

2. **Install Node dependencies:**
   ```bash
   npm install
   ```

3. **Install optional Python dependencies:**
   The backend runs using standard Python libraries. For dynamic COM port auto-discovery, install `pyserial`:
   ```bash
   pip install pyserial
   ```

4. **Start the application:**
   The desktop shell is a Tauri (Rust) window, and it embeds the compiled backend, so build the backend once first (see section 3, step 2), then:
   ```bash
   npm run dev
   ```
   To work on the UI in a normal browser instead, run the backend directly (`npm run backend`) and serve `src/ui` from a local web server. Set `DIALTONE_EXTRA_ORIGINS` to that server's origin (for example `http://127.0.0.1:5500`) so the backend accepts its requests.

---

## 3. Building Standalone Distribution

The build produces an NSIS installer and a portable `dialtone.exe` (the Python backend is embedded inside it).

1. **Install the toolchains:**
   - Python 3.10+ with `pip install pyserial pyinstaller`.
   - Rust (https://rustup.rs). Either the default MSVC toolchain (needs Visual Studio Build Tools with the C++ workload), or the GNU toolchain (`stable-x86_64-pc-windows-gnu`) plus MinGW-w64, for example `winget install BrechtSanders.WinLibs.POSIX.UCRT`. With the GNU toolchain, put MinGW's `bin` folder on `PATH` and set `RUSTFLAGS=-C link-self-contained=yes`.

2. **Build everything:**
   ```bash
   npm install
   npm run build
   ```
   `npm run build` first compiles `src/backend/modem_bridge.py` into `src-tauri/binaries/modem_bridge.exe` with PyInstaller, then runs `tauri build`.

   If the build fails with "os error 3" or path-length errors, your clone is in a deeply nested folder. Set `CARGO_TARGET_DIR` to a short path such as `C:\dt-target`.

3. **Output** (under `src-tauri/target/release/`, or your `CARGO_TARGET_DIR`):
   - `dialtone.exe`: portable, runs without installing anything. When built with the MinGW (GNU) toolchain, keep `WebView2Loader.dll` from this folder next to it, or it will not start.
   - `bundle/nsis/Dialtone_<version>_x64-setup.exe`: per-user installer.

### Where Dialtone keeps its files
- Contacts, messages and call history: `%APPDATA%\Dialtone\switchboard.db`
- Backend log: `%APPDATA%\Dialtone\logs\backend.log`
- Extracted backend: `%LOCALAPPDATA%\com.papa24afk.dialtone\backend\`

The backend listens only on `127.0.0.1:8765` and rejects requests from web pages other than the Dialtone window.

---

## 4. Hardware Requirements

- **Cellular USB Modem:** A compatible 3G/4G USB modem (e.g., Huawei K4201). See [SUPPORTED_MODEMS.md](SUPPORTED_MODEMS.md) for detailed compatibility.
- **Active SIM Card:** A functional mini/micro/nano SIM card with active cellular voice, SMS, and data service.
- **Audio Peripherals:** Standard laptop speakers/headphones and microphone for call audio.

---

## 5. Windows Driver Requirements

- On Windows 10 and Windows 11, the standard Microsoft CDC-ACM USB Serial driver (`usbser.sys`) is built into the OS.
- When a compatible modem is switched into Composite Serial Mode (`VID_12D1&PID_14FB`), Windows automatically binds `usbser.sys` to each serial interface, exposing standard virtual COM ports (e.g., `COM7` for AT commands and `COM6` for PCM audio).
- If your device defaults to Mobile Broadband mode (`MBIM`), consult [TROUBLESHOOTING.md](TROUBLESHOOTING.md) for switching instructions.
