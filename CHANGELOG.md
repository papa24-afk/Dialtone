# Changelog

All notable changes to the Dialtone project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.1.0] - 2026-12-21

### Changed
- **Desktop shell rewritten in Rust (Tauri 2)**, replacing Electron. The release is a per-user NSIS installer, plus a portable zip: `dialtone.exe` (about 14 MB, with the Python backend embedded) and `WebView2Loader.dll`, which must stay in the same folder. Only one instance runs at a time.
- The backend is stopped when the window closes, and it exits by itself if the shell is killed.
- User data moved to `%APPDATA%\Dialtone` (an existing `switchboard.db` next to the source is copied over once). Logs go to `%APPDATA%\Dialtone\logs\backend.log`.
- **UI restyle**: neutral dark palette with one accent colour, no gradients, glows or blur, a 12px minimum text size, and a cleaner, responsive Home layout.
- **Plain-language UI**: "USSD" is now "Balance & Codes"; signal shows as Excellent/Good/Fair/Weak; "MBIM / data mode" is "Internet only"; technical details (ports, IMEI, dBm, audio rates) are tucked under "Technical details (for support)"; error messages say what to do next.
- Step-by-step guide to switch a USB modem to voice mode, a separate message when only a built-in laptop modem is found, a "Having trouble?" help section on the Devices page, and a hint on the dialer when no modem is ready.
- Message and conversation times show "Yesterday", a weekday or a date for older texts instead of only the time.
- **Quitting Dialtone hands a Huawei stick back to Windows in internet mode** (the stick is restarted on exit), so mobile data works again without replugging.
- Calls: recent calls show the outcome (missed, declined, cancelled or duration) with call-back and message buttons.

### Fixed
- **SMS import no longer deletes texts from the SIM.** Read texts are cleared only when the SIM is nearly full. Long texts that arrive in parts are joined into one message, and the real received time is kept.
- **Clear call time:** the call screen shows a large running clock (00:17, 12:05) under the number. It starts when the call is answered, so ringing time isn't counted.
- **Works like a phone app:** incoming calls ring out loud (with a Silence button) and bring a minimized window up; a summary after each call shows the call time with Call again, Message and Save contact; Recents has search, a Missed filter, delete and clear; type a number and press Enter to call, with matching contacts shown as you type; the call button brings back the last number; hold 0 for +.
- **Call fixes:** incoming calls were saved as "Unknown Caller" even when the number was known; mute carried over to the next call; unplugging the modem during a call left the call open.
- **Reliable switching:** Dialtone waits 3 s after the stick's drive appears before switching (switching while Windows was still reading it could make the stick drop off USB until replugged), and uses the proven 11 06 30 command on PCs that have a driver for its 1001-mode ports.
- **Works on other PCs without a driver:** Huawei sticks are now switched with 11 06 00, which brings the K4201 up as 12D1:14FB with standard serial ports that Windows' built-in driver takes. The previous command led to a mode that needed a driver bound by hand, so Dialtone found no ports on another PC. A new PC still needs one admin command to start the stick voice-ready (see `tools/windows/README.md`).
- **No replug needed (optional setup):** when the one-time `\Dialtone\Restart modem` task is set up (see `tools/windows/README.md`), Dialtone restarts a Huawei stick it finds in internet mode, so it comes back in voice mode by itself. The app shows "Switching to voice mode..." meanwhile.
- Closing the window now takes about a second: the backend restarts the modem and exits by itself instead of being force-stopped (which had left the stick in voice mode).
- **Codes typed into a USSD menu (such as a mobile-money PIN) are no longer written to the log**; long codes only log their service number.
- A text imported again on the next start no longer raises the unread count.
- USSD on Huawei sticks set to PDU mode failed with an error; Dialtone now sets text mode, and replies that arrive in several parts are joined.
- Huawei mode switch: Dialtone now sends the single serial-mode switch command (11 06 30). The old 11 06 00 command made a K4201 drop off USB until it was replugged.
- A call that was never answered showed as "completed" with the ringing time as its duration.

- **Other USB modem brands**:
  - Detection, identity, network type and registration now work for Huawei, Quectel, SIMCom, ZTE, Sierra Wireless, Telit, Fibocom and Qualcomm-based modems, using standard `ATI`, `AT+CGSN`, `+COPS` and `+CREG` replies.
  - SMS and USSD use standard 3GPP commands on every brand.
  - PC call audio uses each vendor's own commands: Huawei `^CVOICE`/`^DDSETEX` (tested), Quectel `+QPCMV` and SIMCom `+CPCMREG` (untested).
  - On other brands calls still connect, and the app says that PC audio isn't available for them yet.
- New flat app logo and icons.

### Removed
- Fake data and dead controls in the UI: the hard-coded carrier, signal, IMEI and badge counts, and the Record, Add Call and Bluetooth buttons. Also removed: fake audio device lists and DSP toggles, fake window buttons and the promo card.

### Fixed
- The backend now rejects requests from other websites and DNS-rebinding hosts (Origin/Host allowlist).
- Query strings are now URL-decoded properly (searching for `+233…` works).
- Handler errors return JSON 500 instead of dropping the connection.
- `/api/audio/test` crashed with a NameError.
- The live event stream closed when no modem was attached.
- The UI listened for an SMS event name the backend never sends, so new SMS did not appear until refresh.
- Errors from calls, SMS and contact saves were silent; they now show a message.
- Destructive actions use an in-app confirm dialog.
- A missing-signal reading (CSQ 99) showed as full signal.
- **Modem detection flickering on and off**:
  - `netsh mbn` takes 2-5 s on PCs with two WWAN modems but had a 2 s timeout, so most checks failed. The timeout is now 15 s, a slow answer keeps the last known state, and it takes 3 clean "no modem" answers to drop the modem.
  - With two modems (for example a built-in Intel WWAN plus a USB stick), the fields of both were mixed together. Now the plugged-in modem with service is chosen.
  - Carrier and signal in data-only mode were read once and never refreshed.
- The port scan no longer sends `AT` to every COM port (Intel AMT, built-in WWAN, Bluetooth, Arduino...) every 1.5 s, and no longer treats any reply containing "0" as a modem.
- The Huawei auto-switcher no longer sends mode-switch and eject commands to any CD/DVD drive or mounted ISO. Only drives labelled as a Huawei/Vodafone modem get them.
- The connected modem was always reported as "Huawei K4201, 3G (HSPA+), registered". The real model, IMEI, firmware, network type and registration are now read from the modem.

## [1.0.0] - 2026-11-07

### Added
- **Core Desktop Architecture**: Electron frontend powered by a high-performance Python Win32 modem bridge.
- **Huawei USB Dongle Support**: Initial verification and hardware integration for the Huawei K4201 (Vodafone K4201-I) modem.
- **Hardware Mode Switcher**: Automated SCSI pass-through CDB dispatcher (`110620...` and `1b00...`) that intercepts virtual CDFS/CD-ROM partitions and transitions dongles into Composite Serial Mode (`VID_12D1&PID_14FB`).
- **Permanent NVRAM Port Locking**: Capability to program modem NVRAM via `AT^SETPORT="A1,A2;1,2,3"` to persist AT and PC UI voice serial ports across system reboots.
- **Dynamic Serial Port Discovery**: Automatic detection of cellular AT command endpoints (`COM7`) and secondary voice PCM streaming endpoints (`COM6`) via Windows CDC ACM device descriptors.
- **Interactive USSD Terminal**: Full support for single and multi-line network USSD queries (`*124#`, `*110#`, etc.) with session continuity and numerical menu responses.
- **SMS Messaging Engine**: Complete inbound and outbound SMS pipeline using 3GPP AT text mode (`AT+CMGF=1`), with unsolicited indication (`+CMTI`) handling and local thread grouping.
- **PCM Voice Audio Pipeline**: Direct Win32 serial streaming for 16-bit 8000Hz mono PCM audio over secondary modem endpoints, synchronized with Windows Multimedia waveOut and waveIn subsystems with 20ms frame alignment (320 bytes).
- **Local SQLite Persistence**: Thread-safe storage for contacts, call history, message threads, and audio hardware preferences with automatic phone number normalization.
- **Offline Self-Contained UI**: Dark-themed desktop dashboard with real-time SSE telemetry, cellular status header, dialpad, SMS conversations, USSD console, device inspection, and audio diagnostics.

### Verified Hardware
- Huawei K4201 (HSPA+ USB Stick) on Telecel Ghana (Vodafone GH) network.
- Windows 11 (x64) and Windows 10 (x64) compatibility via native `usbser.sys` drivers.
