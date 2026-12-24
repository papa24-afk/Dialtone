"""
Switchboard / CellularPC Backend Modem & Audio Bridge
Handles Huawei K4201 AT communication, incoming/outgoing calls, URCs, SMS, USSD,
SQLite persistence, and bi-directional 16-bit 8000Hz PCM voice audio routing via COM6.
"""

import sys
import os
import time
import json
import threading
import queue
import re
import math
import uuid
import ctypes
from ctypes import wintypes
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs
import subprocess

try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

# Local modules
from database import db, normalize_number
from audio_router import audio_router, diagnostics, WAVEFORMATEX, WAVEHDR

k32 = ctypes.windll.kernel32
winmm = ctypes.windll.winmm

# 64-bit Windows ctypes function signatures
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]

k32.SetCommTimeouts.restype = wintypes.BOOL
k32.SetCommTimeouts.argtypes = [wintypes.HANDLE, ctypes.c_void_p]

k32.ClearCommError.restype = wintypes.BOOL
k32.ClearCommError.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p]

k32.ReadFile.restype = wintypes.BOOL
k32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]

k32.WriteFile.restype = wintypes.BOOL
k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]

k32.CloseHandle.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

def is_valid_handle(h):
    if not h or h == 0:
        return False
    if h == -1 or h == INVALID_HANDLE_VALUE or h == 0xFFFFFFFFFFFFFFFF or h == 0xFFFFFFFF:
        return False
    return True

# Windows SCSI Pass-Through for Huawei dongle mode-switching
class SCSI_PASS_THROUGH_DIRECT(ctypes.Structure):
    _fields_ = [
        ('Length', wintypes.USHORT),
        ('ScsiStatus', ctypes.c_ubyte),
        ('PathId', ctypes.c_ubyte),
        ('TargetId', ctypes.c_ubyte),
        ('Lun', ctypes.c_ubyte),
        ('CdbLength', ctypes.c_ubyte),
        ('SenseInfoLength', ctypes.c_ubyte),
        ('DataIn', ctypes.c_ubyte),
        ('DataTransferLength', wintypes.ULONG),
        ('TimeOutValue', wintypes.ULONG),
        ('DataBuffer', ctypes.c_void_p),
        ('SenseInfoOffset', wintypes.ULONG),
        ('Cdb', ctypes.c_ubyte * 16)
    ]

IOCTL_SCSI_PASS_THROUGH_DIRECT = 0x4D014
IOCTL_STORAGE_EJECT_MEDIA = 0x2D4808

k32.DeviceIoControl.restype = wintypes.BOOL
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p]

k32.GetVolumeInformationW.restype = wintypes.BOOL
k32.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]

def send_scsi_cdb(target_dev, cdb_bytes):
    if len(target_dev) == 1:
        target = f"\\\\.\\{target_dev}:"
    elif not target_dev.startswith("\\\\"):
        target = f"\\\\.\\{target_dev}"
    else:
        target = target_dev

    h = k32.CreateFileW(target, 0xC0000000, 3, None, 3, 0, None)
    if not is_valid_handle(h):
        h = k32.CreateFileW(target, 0x80000000, 3, None, 3, 0, None)
    if not is_valid_handle(h):
        return False
    
    spt = SCSI_PASS_THROUGH_DIRECT()
    spt.Length = ctypes.sizeof(SCSI_PASS_THROUGH_DIRECT)
    spt.CdbLength = min(len(cdb_bytes), 16)
    spt.DataIn = 0
    spt.DataTransferLength = 0
    spt.TimeOutValue = 3
    for i, b in enumerate(cdb_bytes[:16]):
        spt.Cdb[i] = b
        
    ret = wintypes.DWORD(0)
    ok = k32.DeviceIoControl(
        h, IOCTL_SCSI_PASS_THROUGH_DIRECT,
        ctypes.byref(spt), ctypes.sizeof(spt),
        ctypes.byref(spt), ctypes.sizeof(spt),
        ctypes.byref(ret), None
    )
    err = k32.GetLastError()
    k32.CloseHandle(h)
    return bool(ok or err in (121, 1117))

# Windows decides at plug-in which setup a Huawei stick (12D1:1F17) uses: with the
# "Microsoft OS descriptor" query on (osvc=01DE, the default) it picks internet-only (MBIM);
# with it off (osvc=0000) it shows the CD drive, which Dialtone switches to voice mode.
HUAWEI_USBFLAGS_KEY = r"SYSTEM\CurrentControlSet\Control\usbflags\12D11F170102"

def set_huawei_plugin_mode(voice):
    """Sets how the stick comes up the next time it starts. Returns False if Windows refuses
    (the key needs a one-time permission grant for this account)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, HUAWEI_USBFLAGS_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "osvc", 0, winreg.REG_BINARY, b"\x00\x00" if voice else b"\x01\xde")
        print(f"[*] Huawei stick will start in {'voice-ready' if voice else 'internet'} mode next time.")
        return True
    except OSError as e:
        print(f"[-] Cannot set the Huawei start-up mode ({e}); a replug may be needed to switch modes.")
        return False

# Optional Windows scheduled task, set up once with admin rights, that makes Windows find
# the stick again as if it were replugged (C:\ProgramData\Dialtone\restart-modem.ps1).
# A stick in internet (MBIM) mode ignores AT commands, so this is the only way to switch
# it to voice mode without a physical replug.
RESTART_TASK = r"\Dialtone\Restart modem"

def run_restart_task():
    """Starts the restart task. Returns False if it isn't set up on this PC."""
    try:
        r = subprocess.run(["schtasks", "/run", "/tn", RESTART_TASK], capture_output=True,
                           text=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            print("[*] Restarting the USB modem so it comes back in voice mode...")
            return True
        print("[*] Modem restart task not set up; unplug and replug the modem to switch it.")
    except Exception as e:
        print(f"[-] Could not start the modem restart task: {e!r}")
    return False

# Huawei "switch to serial ports" commands (SCSI CDBs sent to the stick's CD drive):
SWITCH_TO_1001 = "11063000000000010000000000000000"  # 12D1:1001, vendor ports: need a driver
SWITCH_TO_14FB = "11060000000000000000000000000000"  # 12D1:14FB, standard ports: built-in driver

def _huawei_1001_has_driver():
    """True if Windows already has a serial driver bound to a K4201's 1001-mode ports
    (installed by the Vodafone/Huawei software or bound by hand)."""
    try:
        import winreg
        base = r"SYSTEM\CurrentControlSet\Enum\USB\VID_12D1&PID_1001&MI_00"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    return False
                i += 1
                try:
                    with winreg.OpenKey(k, sub) as dev:
                        if winreg.QueryValueEx(dev, "Service")[0]:
                            return True
                except OSError:
                    pass
    except OSError:
        return False

def huawei_switch_commands():
    """Order to try the switch commands in. 11 06 30 (to 1001) has been reliable on the
    K4201; 11 06 00 (to 14FB) needs no driver but has made the stick drop off USB, so it
    comes first only on a PC with no driver for the 1001 ports."""
    if _huawei_1001_has_driver():
        return [SWITCH_TO_1001, SWITCH_TO_14FB]
    return [SWITCH_TO_14FB, SWITCH_TO_1001]

def find_cdfs_drive():
    """
    Finds the virtual CD-ROM a Huawei/Vodafone stick shows in storage mode.
    Only CD-ROM drives whose volume label identifies the modem qualify: a real DVD
    drive or a mounted ISO must never receive mode-switch / eject commands.
    """
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        if k32.GetDriveTypeW(root) != 5:  # DRIVE_CDROM only
            continue
        try:
            vol_buf = ctypes.create_unicode_buffer(261)
            fs_buf = ctypes.create_unicode_buffer(261)
            k32.GetVolumeInformationW(root, vol_buf, 261, None, None, None, fs_buf, 261)
            vol_name = vol_buf.value
            label = vol_name.upper()
            if any(tag in label for tag in ("HUAWEI", "VODAFONE", "MOBILE PARTNER", "MOBILE BROADBAND", "MOBILE CONNECT", "K4201")):
                return letter, vol_name
        except Exception:
            pass
    return None, None

def parse_modem_timestamp(ts_raw):
    """'26/11/04,20:45:00+00' (3GPP TS 27.005 SCTS) -> '2026-11-04 20:45:00'; now() if unparseable."""
    try:
        dp, tp = ts_raw.split(",", 1)
        tp = re.split(r"[+-]", tp)[0]
        y, m, d = dp.split("/")
        year = f"20{y}" if len(y) == 2 else y
        return f"{year}-{m}-{d} {tp}"
    except Exception:
        return time.strftime("%Y-%m-%d %H:%M:%S")

def join_long_sms_parts(msgs):
    """
    In text mode a long SMS (>160 GSM chars) arrives as separate SIM entries, one per part,
    with no part numbers. Parts of one message come from the same sender within seconds and
    every part except the last is full length (153 GSM-7 / 67 UCS-2 chars). Join those.
    """
    out = []
    for m in msgs:
        prev = out[-1] if out else None
        if prev and prev["sender"] == m["sender"] and prev["direction"] == m["direction"]:
            try:
                t1 = time.mktime(time.strptime(prev["ts"], "%Y-%m-%d %H:%M:%S"))
                t2 = time.mktime(time.strptime(m["ts"], "%Y-%m-%d %H:%M:%S"))
                close_in_time = abs(t2 - t1) <= 15
            except Exception:
                close_in_time = False
            last_part_len = prev.get("_last_part_len", len(prev["body"]))
            if close_in_time and (last_part_len >= 150 or 64 <= last_part_len <= 70):
                prev["body"] += m["body"]
                prev["_last_part_len"] = len(m["body"])
                continue
        out.append(dict(m))
    return out

MBN_QUERY_FAILED = object()  # netsh timed out / could not run: "unknown", not "absent"

def _parse_mbn_interfaces(out):
    """Splits `netsh mbn show interfaces` output into one dict per interface."""
    blocks, cur = [], None
    for raw in out.splitlines():
        line = raw.strip()
        if ":" not in line:
            continue
        key, val = (s.strip() for s in line.split(":", 1))
        if key == "Name":
            cur = {}
            blocks.append(cur)
        if cur is not None:
            cur[key] = val
    return blocks

def _mbn_score(iface):
    """Prefers the modem the user actually plugged in and that has service."""
    score = 0
    if iface.get("Provider Name"):
        score += 4
    if "removable" in iface.get("Device type", "").lower():
        score += 2
    try:
        score += int(iface.get("Signal", "0").replace("%", "")) / 100.0
    except ValueError:
        pass
    return score

def query_windows_mbn_status():
    """
    Returns a dict for the best Mobile Broadband (MBIM) modem, None when Windows
    reports none, or MBN_QUERY_FAILED when netsh could not answer in time.
    netsh is slow (3-5 s on machines with two WWAN modems), so the timeout is generous.
    """
    try:
        res = subprocess.run(
            ["netsh", "mbn", "show", "interfaces"],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return MBN_QUERY_FAILED
    ifaces = [b for b in _parse_mbn_interfaces(res.stdout) if b.get("Model") or b.get("Manufacturer")]
    if not ifaces:
        return None
    best = max(ifaces, key=_mbn_score)
    # Only report what netsh actually returns; never invent carrier or signal values.
    signal_pct, signal_dbm = 0, 0
    try:
        signal_pct = int(best.get("Signal", "0").replace("%", ""))
    except ValueError:
        pass
    rssi = best.get("RSSI / RSCP", "")
    if "(" in rssi:
        try:
            signal_dbm = int(rssi.split("(")[1].split("dBm")[0].strip())
        except ValueError:
            pass
    return {
        "present": True,
        "model": best.get("Model") or "Mobile Broadband Modem",
        "carrier": best.get("Provider Name") or "Unknown carrier",
        "signal_pct": signal_pct,
        "signal_dbm": signal_dbm,
        "state": "Connected (Data Mode)",
        # USB stick (can be switched to voice mode by replugging) vs a modem built into the laptop.
        "removable": "removable" in best.get("Device type", "").lower()
                     or bool(re.search(r"huawei|vodafone|zte|e3372|k\d{4}", " ".join(
                         [best.get("Model", ""), best.get("Manufacturer", "")]), re.I)),
    }

WAVE_FORMAT_PCM = 1

class COMSTAT(ctypes.Structure):
    _fields_ = [
        ("fBitFields", wintypes.DWORD),
        ("cbInQue", wintypes.DWORD),
        ("cbOutQue", wintypes.DWORD)
    ]

class COMMTIMEOUTS(ctypes.Structure):
    _fields_ = [
        ("ReadIntervalTimeout", wintypes.DWORD),
        ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
        ("ReadTotalTimeoutConstant", wintypes.DWORD),
        ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
        ("WriteTotalTimeoutConstant", wintypes.DWORD)
    ]

class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port silently, so two
    # backends could fight over the modem. Fail loudly instead.
    allow_reuse_address = False

def decode_ussd_text(raw_text):
    if not raw_text:
        return ""
    cleaned = raw_text.strip()
    # Check if 16-bit hex UCS2 (e.g. 00480065006C006C006F)
    if len(cleaned) >= 4 and len(cleaned) % 4 == 0 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        try:
            return bytes.fromhex(cleaned).decode("utf-16-be")
        except Exception:
            pass
    return raw_text.replace("\\r", "").replace("\\n", "\n").strip()

def decode_sms_text(raw_text):
    if not raw_text:
        return ""
    cleaned = raw_text.strip()
    if len(cleaned) >= 4 and len(cleaned) % 4 == 0 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        try:
            return bytes.fromhex(cleaned).decode("utf-16-be")
        except Exception:
            pass
    return raw_text.strip()

# Per-vendor knowledge for USB modems with an AT command port.
#   vids:           USB vendor IDs
#   at_keywords:    substrings of the Windows driver description of the AT port
#   audio_keywords: substrings of the description of the PCM voice port (if the vendor has one)
#   init:           vendor-specific setup sent after the standard 3GPP init
#   voice_on/off:   commands that route call audio as 8 kHz 16-bit mono PCM over audio_port
#   voice_verified: True only where call audio was tested on real hardware
# SMS (AT+CMGF/CMGS/CMGL/CNMI) and USSD (AT+CUSD) are standard 3GPP TS 27.005/27.007
# commands, so they work the same on every vendor.
VENDOR_PROFILES = {
    "huawei": {
        "name": "Huawei", "vids": ("12D1",),
        "at_keywords": ("modem",), "audio_keywords": ("pc ui", "application", "audio"),
        # The stick's port layout (^SETPORT, stored in its NVRAM) is only read here. Writing
        # "FF;..." (as older Dialtone builds did) removes the CD-drive stage at power-up; on
        # Windows 10/11 the stick then boots straight into internet (MBIM) mode and can no
        # longer be switched to voice mode. See _handle_setport_reply.
        # ^USSDMODE=0: plain-text USSD. In mode 1 (PDU/hex, the default on some firmware,
        # e.g. K4201 22.158.41.00.5011) every text AT+CUSD request fails with CME ERROR.
        "init": ["AT^SETPORT?", "AT^USSDMODE=0",
                 "AT^CVOICE=0,8000,16,20", "AT^DDSETEX=2"],
        "voice_on": ["AT^CVOICE=0", "AT^DDSETEX=2"], "voice_off": [],
        "voice_verified": True,
        # Restarts the stick. With Dialtone gone, Windows then puts it back in internet mode.
        "reboot": ["AT^RESET"],
    },
    "quectel": {
        "name": "Quectel", "vids": ("2C7C",),
        "at_keywords": ("at port",), "audio_keywords": ("nmea",),
        # UC20/EC20/EC25: AT+QPCMV=1,0 streams 8 kHz 16-bit PCM over the USB NMEA port.
        "init": [], "voice_on": ["AT+QPCMV=1,0"], "voice_off": ["AT+QPCMV=0"],
        "voice_verified": False,
    },
    "simcom": {
        "name": "SIMCom", "vids": ("1E0E",),
        "at_keywords": ("at port",), "audio_keywords": ("audio",),
        # SIM7500/SIM7600: AT+CPCMREG=1 streams 8 kHz 16-bit PCM over the USB audio port.
        "init": [], "voice_on": ["AT+CPCMREG=1"], "voice_off": ["AT+CPCMREG=0"],
        "voice_verified": False,
    },
    "zte": {
        "name": "ZTE", "vids": ("19D2",),
        "at_keywords": ("modem", "at "), "audio_keywords": (),
        "init": [], "voice_on": [], "voice_off": [], "voice_verified": False,
    },
    "sierra": {
        "name": "Sierra Wireless", "vids": ("1199",),
        "at_keywords": ("modem", "at "), "audio_keywords": (),
        "init": [], "voice_on": [], "voice_off": [], "voice_verified": False,
    },
    "telit": {
        "name": "Telit", "vids": ("1BC7",),
        "at_keywords": ("modem", "at "), "audio_keywords": (),
        "init": [], "voice_on": [], "voice_off": [], "voice_verified": False,
    },
    "fibocom": {
        "name": "Fibocom", "vids": ("2CB7",),
        "at_keywords": ("modem", "at "), "audio_keywords": (),
        "init": [], "voice_on": [], "voice_off": [], "voice_verified": False,
    },
    "qualcomm": {
        "name": "Qualcomm-based", "vids": ("05C6",),
        "at_keywords": ("modem", "at "), "audio_keywords": (),
        "init": [], "voice_on": [], "voice_off": [], "voice_verified": False,
    },
}

GENERIC_PROFILE = {
    "name": "Generic", "vids": (), "at_keywords": (), "audio_keywords": (),
    "init": [], "voice_on": [], "voice_off": [], "voice_verified": False,
}

LAST_SCAN_VENDOR = None  # vendor key of the modem found by the last scan

# <AcT> values in +COPS replies (3GPP TS 27.007).
ACT_NAMES = {0: "2G (GSM)", 1: "2G (GSM)", 3: "2G (EDGE)", 2: "3G (UMTS)", 4: "3G (HSDPA)",
             5: "3G (HSUPA)", 6: "3G (HSPA+)", 7: "4G (LTE)", 13: "5G (NR)"}

def vendor_from_hwid(text):
    """Maps a port's description + hardware ID to a VENDOR_PROFILES key, or None."""
    up = (text or "").upper()
    for key, prof in VENDOR_PROFILES.items():
        for vid in prof["vids"]:
            if f"VID_{vid}" in up or f"VID:PID={vid}" in up:
                return key
    if "HUAWEI" in up:
        return "huawei"
    return None

def vendor_from_manufacturer(text):
    low = (text or "").lower()
    for key, words in (("huawei", ("huawei",)), ("quectel", ("quectel",)), ("simcom", ("simcom", "sim tech", "simtech")),
                       ("zte", ("zte",)), ("sierra", ("sierra",)), ("telit", ("telit",)),
                       ("fibocom", ("fibocom",)), ("qualcomm", ("qualcomm",))):
        if any(w in low for w in words):
            return key
    return None

def scan_cellular_modem_ports():
    """
    Dynamically scans Windows serial ports to identify:
    1. AT Command Port (used for calls, SMS, USSD, network status)
    2. Audio PCM Port (used for 16-bit 8000Hz PCM voice streaming)
    """
    try:
        import serial.tools.list_ports
        ports = list(serial.tools.list_ports.comports())
    except Exception:
        ports = []

    at_port = None
    audio_port = None

    global LAST_SCAN_VENDOR
    LAST_SCAN_VENDOR = None

    if ports:
        # Group COM ports by modem vendor (USB VID). Unrelated serial devices (Intel AMT
        # serial-over-LAN, the built-in data-only Intel XMM WWAN, Bluetooth, Arduinos...)
        # are never touched: writing "AT" to them every 1.5 s could make Dialtone
        # "connect" to the wrong device and then drop again.
        by_vendor = {}
        for p in ports:
            vendor = vendor_from_hwid(f"{p.description} {p.hwid}")
            if vendor:
                by_vendor.setdefault(vendor, []).append(p)

        for vendor, vports in by_vendor.items():
            profile = VENDOR_PROFILES[vendor]
            at_p = audio_p = None
            # 1. Pick ports by their driver description (e.g. "Quectel USB AT Port").
            for p in vports:
                desc = (p.description or "").lower()
                if not at_p and any(k in desc for k in profile["at_keywords"]):
                    at_p = p.device
                elif not audio_p and any(k in desc for k in profile["audio_keywords"]):
                    audio_p = p.device
            # 2. Otherwise probe this vendor's ports for one that answers "OK".
            if not at_p:
                for p in vports:
                    if p.device != audio_p and _port_answers_at(p.device):
                        at_p = p.device
                        break
            # 3. Huawei sticks only expose AT + PCM ports in voice mode; the spare one is audio.
            if at_p and not audio_p and vendor == "huawei":
                audio_p = next((p.device for p in vports if p.device != at_p), None)
            if at_p:
                at_port, audio_port = at_p, audio_p
                LAST_SCAN_VENDOR = vendor
                break

    # Legacy fallback for COM7 / COM6, only when pyserial could not list ports at all.
    if not at_port and not ports:
        h = k32.CreateFileW("\\\\.\\COM7", 0xC0000000, 0, None, 3, 0, None)
        if is_valid_handle(h):
            k32.CloseHandle(h)
            at_port = "COM7"
            audio_port = "COM6"
            LAST_SCAN_VENDOR = "huawei"

    return at_port, audio_port


def _port_answers_at(device):
    """Sends a bare AT to a COM port and reports whether it answered OK."""
    try:
        h = k32.CreateFileW(f"\\\\.\\{device}", 0xC0000000, 0, None, 3, 0, None)
        if not is_valid_handle(h):
            return False
        try:
            to = COMMTIMEOUTS(100, 0, 100, 0, 100)
            k32.SetCommTimeouts(h, ctypes.byref(to))
            written = wintypes.DWORD(0)
            k32.WriteFile(h, b"AT\r\n", 4, ctypes.byref(written), None)
            time.sleep(0.15)
            buf = ctypes.create_string_buffer(256)
            rb = wintypes.DWORD(0)
            k32.ReadFile(h, buf, 255, ctypes.byref(rb), None)
            return b"OK" in buf.raw[:rb.value]
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False

class ModemVoiceBridge:
    def __init__(self, at_port="COM7", audio_port="COM6"):
        self.at_port = at_port
        self.audio_port = audio_port
        self.h_at = None
        self.running = False
        self.modem_connected = False
        self.serial_lock = threading.RLock()
        self.audio_lock = threading.Lock()
        
        # Call State
        self.call_state = "IDLE"  # IDLE, DIALING, RINGING, CONNECTED, INCOMING, HELD
        self.current_call_id = None
        self.active_number = ""
        self.caller_id = ""
        self.active_contact_name = None
        self.call_connected_time = None
        self.call_start_time = None
        self.last_ring_at = 0         # last RING/+CLIP from the modem while a call comes in
        self.ring_silenced = False    # the user silenced the ringtone for this call
        self._ring_thread = None
        self._user_hangup = None      # "declined"/"cancelled" while the user's hang-up is sent
        self._finish_lock = threading.Lock()

        # Audio Router
        self.audio_router = audio_router
        self.is_muted = False
        self.speaker_enabled = True
        
        # Cellular Status
        self.signal_csq = 0
        self.signal_percent = 0
        self.signal_dbm = 0
        self.carrier_name = "Searching for Modem..."
        self.network_type = "Offline"
        self.network_registered = False
        self.model = "Searching for Modem..."
        self.imei = "N/A"
        self.firmware = "N/A"
        self.vendor = None          # VENDOR_PROFILES key of the connected modem
        self.manufacturer = None
        
        # Subscribers for SSE
        self.subscribers = []
        self.subscribers_lock = threading.Lock()
        
        # USSD State
        self.latest_ussd = None
        self.ussd_session_active = False
        self.at_busy = False
        
        # SMS Sending Synchronization
        self.sms_prompt_event = threading.Event()
        self.sms_result_event = threading.Event()
        self.sms_result_text = ""

    @property
    def profile(self):
        return VENDOR_PROFILES.get(self.vendor or "", GENERIC_PROFILE)

    def open(self, at_port=None, audio_port=None, vendor=None):
        self.vendor = vendor or LAST_SCAN_VENDOR or self.vendor
        if at_port:
            self.at_port = at_port
        # Always take the scanned audio port, including "none" for modems without one.
        self.audio_port = audio_port
        self.audio_router.audio_port = audio_port

        print(f"[*] Opening AT command port {self.at_port} (Audio: {self.audio_port})...")
        with self.serial_lock:
            if is_valid_handle(self.h_at):
                try:
                    k32.CloseHandle(self.h_at)
                except Exception:
                    pass
                self.h_at = None

            self.h_at = k32.CreateFileW(f"\\\\.\\{self.at_port}", 0xC0000000, 0, None, 3, 0, None)
            if not is_valid_handle(self.h_at):
                print(f"[-] Failed to open {self.at_port} (Error {k32.GetLastError()})")
                self.h_at = None
                self.modem_connected = False
                return False
                
            to = COMMTIMEOUTS(0xFFFFFFFF, 0, 0, 0, 1000)
            k32.SetCommTimeouts(self.h_at, ctypes.byref(to))
            
            self.running = True
            self.modem_connected = True
        
        # Background serial reader thread
        if not hasattr(self, 'reader_thread') or not self.reader_thread or not self.reader_thread.is_alive():
            self.reader_thread = threading.Thread(target=self._at_read_loop, name="AT-Reader", daemon=True)
            self.reader_thread.start()
        
        # Background poller (signal & network registration & USB keepalive)
        if not hasattr(self, 'poller_thread') or not self.poller_thread or not self.poller_thread.is_alive():
            self.poller_thread = threading.Thread(target=self._poll_loop, name="AT-Poller", daemon=True)
            self.poller_thread.start()
        
        time.sleep(0.3)
        self._init_modem()
        return True

    def _handle_setport_reply(self, line):
        """
        "^SETPORT:FF;1,2,3" means the stick skips its CD-drive stage at power-up, so Windows
        puts it straight into internet mode and Dialtone can't switch it. Put the CD stage
        (A1 = CD-ROM, A2 = SD card) back in front, keeping the rest of the layout.
        """
        value = line.split(":", 1)[1].strip().strip('"')
        print(f"[*] Huawei port layout: {value}")
        if value.upper().startswith("FF;") and not getattr(self, "_setport_fixed", False):
            self._setport_fixed = True
            fixed = "A1,A2;" + value.split(";", 1)[1]
            print(f"[*] Restoring the CD-drive stage so mode switching works again: {fixed}")
            self.send_at(f'AT^SETPORT="{fixed}"', wait_time=0)

    def release_to_internet(self):
        """
        Called when Dialtone quits. Restarts a Huawei stick so Windows switches it back to
        internet (Mobile Broadband) mode; other brands are just disconnected.
        """
        self.shutting_down = True  # stops the switcher from flipping it back to voice mode
        self._release_to_internet_inner()

    def _switch_stick_to_voice(self):
        """A removable stick showed up in internet-only mode while Dialtone is open: set it
        to come up voice-ready and restart it through the restart task, if that is set up.
        At most 3 tries per run, 90 s apart, so a stick that won't switch isn't restarted
        over and over."""
        now = time.time()
        tries = getattr(self, "_stick_restart_tries", 0)
        if (getattr(self, "shutting_down", False) or tries >= 3
                or now - getattr(self, "_stick_restart_at", 0) < 90):
            return
        if not set_huawei_plugin_mode(voice=True):
            return  # it would come back in internet mode anyway
        self._stick_restart_at = now
        if run_restart_task():
            self._stick_restart_tries = tries + 1
        else:
            self._stick_restart_tries = 3  # not set up on this PC: don't keep trying

    def _release_to_internet_inner(self):
        if self.vendor == "huawei" or getattr(self, "mbim_removable", False):
            set_huawei_plugin_mode(voice=False)  # so the restart below lands in internet mode
        reboot = self.profile.get("reboot") if self.modem_connected else None
        if reboot:
            # Restart first: stopping call audio can be slow right after a call, and the
            # desktop shell only waits a few seconds before force-stopping the backend.
            try:
                print("[*] Restarting modem so it returns to internet mode...")
                for cmd in reboot:
                    self.send_at(cmd, wait_time=0.5)
            except Exception as e:
                print(f"[-] Modem restart failed: {e!r}")
        self.close()

    def close(self):
        print(f"[*] Disconnecting modem {self.at_port}...")
        self.running = False
        with self.serial_lock:
            if is_valid_handle(self.h_at):
                try:
                    k32.CloseHandle(self.h_at)
                except Exception:
                    pass
                self.h_at = None
        self.stop_voice_audio()
        self.modem_connected = False
        self.network_registered = False
        self.carrier_name = "Searching for Modem..."
        self.model = "Searching for Modem..."
        self.signal_dbm = 0
        self.signal_percent = 0
        self.network_type = "Offline"
        if self.call_state != "IDLE":
            self._finish_call()  # unplugged mid-call: close the call record and the call screen

    def start_hardware_watchdog(self):
        t_watchdog = threading.Thread(target=self._hardware_watchdog_loop, name="Modem-Watchdog", daemon=True)
        t_watchdog.start()
        t_cdfs = threading.Thread(target=self._cdfs_switcher_loop, name="CDFS-Switcher", daemon=True)
        t_cdfs.start()

    def _cdfs_switcher_loop(self):
        print("[*] Huawei CDFS auto-switcher armed. Monitoring USB insertion...")
        last_switch = 0
        tries = 0
        first_seen = 0
        while True:
            try:
                if not self.modem_connected and not getattr(self, "shutting_down", False):
                    letter, name = find_cdfs_drive()
                    now = time.time()
                    if not letter:
                        first_seen = 0
                        if now - last_switch > 60:
                            tries = 0
                    elif not first_seen:
                        first_seen = now
                    # Wait 3 s after the drive appears: Windows reads it first (AutoPlay), and
                    # a K4201 switched in the middle of those reads can lock up and drop off
                    # USB until it is replugged.
                    if letter and now - first_seen >= 3 and (now - last_switch > 12):
                        print(f"[+] Detected Huawei/Vodafone CDFS drive on {letter}: ({name})")
                        last_switch = now
                        commands = huawei_switch_commands()
                        send_scsi_cdb(letter, bytes.fromhex(commands[tries % len(commands)]))
                        tries += 1
                        print("[+] Huawei switch command sent. The modem restarts with its voice and SMS ports...")
            except Exception:
                pass
            time.sleep(0.25)

    def _hardware_watchdog_loop(self):
        consecutive_errors = 0
        mbn_misses = 0
        while True:
            try:
                if not self.modem_connected:
                    at_p, aud_p = scan_cellular_modem_ports()
                    if at_p:
                        print(f"[+] Cellular modem detected on {at_p} (Audio: {aud_p or 'N/A'})")
                        if self.open(at_p, aud_p):
                            print(f"[+] Successfully connected to modem on {self.at_port}!")
                            self.mbim_mode = False
                            consecutive_errors = 0
                            self.broadcast_event("modem_connected", {"connected": True, "model": self.model})
                            self.broadcast_event("status_update", self.get_status())
                    else:
                        mbn = query_windows_mbn_status()
                        if mbn is MBN_QUERY_FAILED:
                            pass  # netsh too slow / busy: keep the last known state instead of flickering
                        elif mbn:
                            mbn_misses = 0
                            was_mbim = getattr(self, "mbim_mode", False)
                            new_vals = (mbn["carrier"], mbn["model"], mbn["signal_pct"], mbn["signal_dbm"])
                            old_vals = (self.carrier_name, self.model, self.signal_percent, self.signal_dbm)
                            if not was_mbim or new_vals != old_vals:
                                if not was_mbim:
                                    print(f"[*] {mbn['model']} found in Mobile Broadband (data-only) mode "
                                          f"({mbn['carrier']}, {mbn['signal_pct']}%).")
                                self.mbim_mode = True
                                self.carrier_name, self.model, self.signal_percent, self.signal_dbm = new_vals
                                self.network_type = "Internet only"
                                self.mbim_removable = mbn.get("removable", False)
                                self.broadcast_event("status_update", self.get_status())
                                if not was_mbim and self.mbim_removable:
                                    self._switch_stick_to_voice()
                        else:
                            # Require several clean "no modem" answers before giving up, so one
                            # odd netsh reply never makes the UI drop to "Searching".
                            mbn_misses += 1
                            if getattr(self, "mbim_mode", False) and mbn_misses >= 3:
                                print("[-] Mobile Broadband modem no longer reported by Windows.")
                                self.mbim_mode = False
                                self.carrier_name = "Searching for Modem..."
                                self.model = "Searching for Modem..."
                                self.signal_percent = 0
                                self.signal_dbm = 0
                                self.network_type = "Offline"
                                self.broadcast_event("status_update", self.get_status())
                else:
                    if not is_valid_handle(self.h_at):
                        consecutive_errors += 1
                    else:
                        cs = COMSTAT()
                        errs = wintypes.DWORD(0)
                        ok = k32.ClearCommError(self.h_at, ctypes.byref(errs), ctypes.byref(cs))
                        if not ok:
                            consecutive_errors += 1
                        else:
                            consecutive_errors = 0

                    if consecutive_errors >= 2:
                        print("[-] Cellular modem disconnected / unplugged!")
                        self.close()
                        consecutive_errors = 0
                        self.broadcast_event("modem_disconnected", {"connected": False})
                        self.broadcast_event("status_update", self.get_status())
            except Exception:
                pass
            time.sleep(1.5)

    def _write_at_raw(self, cmd_bytes):
        with self.serial_lock:
            if not is_valid_handle(self.h_at):
                return False
            written = wintypes.DWORD(0)
            return k32.WriteFile(self.h_at, cmd_bytes, len(cmd_bytes), ctypes.byref(written), None)

    def send_at(self, cmd, wait_time=0.15):
        full_cmd = (cmd + "\r\n").encode("utf-8")
        self._write_at_raw(full_cmd)
        if wait_time > 0:
            time.sleep(wait_time)

    def _init_modem(self):
        prof = self.profile
        print(f"[*] Configuring {prof['name']} modem for Voice, SMS & USSD...")
        # Real values arrive from ATI / AT+CGSN / AT+COPS? / AT+CREG? replies below.
        self.model = f"{prof['name']} modem" if self.vendor else "Cellular modem"
        self.manufacturer = prof["name"] if self.vendor else None
        self.imei = "N/A"
        self.firmware = "N/A"
        self.network_type = "Searching..."
        self.network_registered = False
        self.send_at("ATE0")               # Echo off
        self.send_at("AT+CMEE=2")          # Verbose errors
        self._ident_until = time.time() + 5
        self.send_at("ATI", wait_time=0.3) # Manufacturer / Model / Revision / IMEI (labelled lines)
        self.send_at("AT+CGSN", wait_time=0.2)  # IMEI (bare 15-digit line) for modems whose ATI omits it
        self.send_at("AT+COPS=3,0")        # Report operator as a long alphanumeric name
        for cmd in prof["init"]:           # Vendor-specific setup (e.g. Huawei voice port layout)
            self.send_at(cmd)
        self.send_at("AT+CLIP=1")          # Enable Caller ID
        self.send_at("AT+CRC=1")           # Extended cellular ring reporting
        self.send_at("AT+CMGF=1")          # SMS Text Mode
        self.send_at('AT+CSCS="GSM"')      # GSM charset
        self.send_at('AT+CPMS="SM","SM","SM"') # Set SMS storage to SIM
        self.send_at("AT+CNMI=2,1,0,0,0")  # Enable new SMS URC indications (+CMTI)
        self.send_at("AT+CUSD=1")          # Enable USSD unsolicited notifications (+CUSD)
        self.send_at("AT+CREG=1")          # Enable network registration URCs
        self.send_at("AT+CLVL=5")          # Speaker output level
        self.send_at("AT+CSQ")             # Initial signal strength
        self.send_at("AT+CREG?")           # Initial registration state
        self.send_at("AT+COPS?")           # Operator + radio technology
        
        # Sync any unread SMS stored on SIM card on startup
        threading.Thread(target=self._sync_sim_messages, daemon=True).start()

    def _sync_sim_messages(self):
        time.sleep(1.5)
        self.send_at('AT+CMGL="ALL"')

    def broadcast_event(self, event_type, data):
        payload = json.dumps({"event": event_type, "data": data})
        message = f"event: {event_type}\ndata: {payload}\n\n"
        with self.subscribers_lock:
            for q in list(self.subscribers):
                try:
                    q.put_nowait(message)
                except Exception:
                    self.subscribers.remove(q)

    def _at_read_loop(self):
        """
        Non-blocking Win32 reader loop for COM7 with multi-line quote awareness
        for USSD menus (+CUSD) and SMS retrieval (+CMGR, +CMGL).
        """
        raw_buf = bytearray()
        cs = COMSTAT()
        errs = wintypes.DWORD(0)
        
        while self.running:
            if not is_valid_handle(self.h_at):
                time.sleep(0.05)
                continue
                
            k32.ClearCommError(self.h_at, ctypes.byref(errs), ctypes.byref(cs))
            if cs.cbInQue > 0:
                chunk = ctypes.create_string_buffer(cs.cbInQue)
                read_bytes = wintypes.DWORD(0)
                ok = k32.ReadFile(self.h_at, chunk, cs.cbInQue, ctypes.byref(read_bytes), None)
                if ok and read_bytes.value > 0:
                    raw_buf.extend(chunk.raw[:read_bytes.value])
                    
                    # 0. Check for SMS prompt '>' when sending an SMS
                    if self.at_busy and b">" in raw_buf:
                        p_pos = raw_buf.find(b">")
                        raw_buf = raw_buf[p_pos+1:]
                        self.sms_prompt_event.set()
                        continue

                    # 1. Check for multiline +CUSD: response in buffer
                    text_view = raw_buf.decode("utf-8", errors="replace")
                    
                    # 0b. Check for SMS submission confirmation or error
                    if self.at_busy and ("+CMGS:" in text_view or "+CMS ERROR" in text_view):
                        cmgs_m = re.search(r'(\+CMGS:\s*\d+.*?\r?\n\s*OK|\+CMS ERROR:.*?\r?\n)', text_view, re.DOTALL)
                        if cmgs_m:
                            self.sms_result_text = cmgs_m.group(0)
                            self.sms_result_event.set()
                            consumed_len = len(text_view[:cmgs_m.end()].encode("utf-8", errors="replace"))
                            raw_buf = raw_buf[consumed_len:]
                            continue

                    if getattr(self, "ussd_pending", False) and time.time() - getattr(self, "ussd_sent_time", 0) > 15.0:
                        self.ussd_pending = False
                        self.ussd_session_active = False
                        self.latest_ussd = {
                            "type": 2,
                            "text": "Network request timed out. Please try again.",
                            "active": False,
                            "time": time.strftime("%H:%M:%S")
                        }
                        print("[USSD Request Timeout]")
                        self.broadcast_event("ussd_response", self.latest_ussd)

                    if "+CUSD:" in text_view:
                        cusd_idx = text_view.find("+CUSD:")
                        cusd_tail = text_view[cusd_idx:]
                        
                        # Check if quote-less network termination e.g. +CUSD: 2
                        cusd_term_m = re.match(r'\+CUSD:\s*(\d+)\s*(?:\r?\n|$)', cusd_tail)
                        if cusd_term_m and int(cusd_term_m.group(1)) == 2:
                            self.ussd_pending = False
                            self.ussd_session_active = False
                            self.latest_ussd = {
                                "type": 2,
                                "text": "Session terminated by network.",
                                "active": False,
                                "time": time.strftime("%H:%M:%S")
                            }
                            print("[USSD Terminated (Type 2)]")
                            self.broadcast_event("ussd_response", self.latest_ussd)
                            consumed_len = len(text_view[:cusd_idx + cusd_term_m.end()].encode("utf-8", errors="replace"))
                            raw_buf = raw_buf[consumed_len:]
                            continue

                        # Check if opening quote exists but closing quote hasn't arrived yet
                        first_q = cusd_tail.find('"')
                        if first_q != -1 and cusd_tail.find('"', first_q + 1) == -1:
                            # Incomplete USSD string still streaming from network; wait for more bytes
                            time.sleep(0.04)
                            continue

                        # Match complete +CUSD: <type>, "<text>" [, <dcs>]
                        cusd_m = re.search(r'\+CUSD:\s*(\d+)\s*,\s*"(.*?)"(?:\s*,\s*(\d+))?', text_view, re.DOTALL)
                        if cusd_m:
                            self.ussd_pending = False
                            m_type = int(cusd_m.group(1))
                            decoded_text = decode_ussd_text(cusd_m.group(2))
                            # Some networks split one answer into several "+CUSD: 0" parts
                            # (e.g. Telecel *124#: main account, then bundles). Join parts that
                            # arrive within a few seconds of each other instead of overwriting.
                            prev = self.latest_ussd or {}
                            now = time.time()
                            if (m_type == 0 and prev.get("type") == 0 and prev.get("text")
                                    and now - getattr(self, "_ussd_last_part", 0) < 8
                                    and getattr(self, "_ussd_last_part", 0) >= getattr(self, "ussd_sent_time", 0)):
                                decoded_text = prev["text"] + "\n\n" + decoded_text
                            self._ussd_last_part = now
                            self.ussd_session_active = (m_type == 1)
                            self.latest_ussd = {
                                "type": m_type,
                                "text": decoded_text,
                                "active": self.ussd_session_active,
                                "time": time.strftime("%H:%M:%S")
                            }
                            print(f"[USSD Response (Type {m_type})]:\n{decoded_text}")
                            self.broadcast_event("ussd_response", self.latest_ussd)
                            consumed_len = len(text_view[:cusd_m.end()].encode("utf-8", errors="replace"))
                            raw_buf = raw_buf[consumed_len:]
                            continue

                    if getattr(self, "ussd_pending", False) and ("+CME ERROR:" in text_view or "\r\nERROR" in text_view):
                        err_m = re.search(r'(\+CME ERROR:\s*\d+|ERROR)', text_view)
                        if err_m:
                            self.ussd_pending = False
                            err_txt = err_m.group(0).strip()
                            self.latest_ussd = {
                                "type": 2,
                                "text": f"USSD Request Failed ({err_txt})",
                                "active": False,
                                "time": time.strftime("%H:%M:%S")
                            }
                            print(f"[USSD Failed]: {err_txt}")
                            self.broadcast_event("ussd_response", self.latest_ussd)
                            consumed_len = len(text_view[:err_m.end()].encode("utf-8", errors="replace"))
                            raw_buf = raw_buf[consumed_len:]
                            continue

                    # 2. Check for +CMGR: (Read single SMS response)
                    if "+CMGR:" in text_view:
                        cmgr_m = re.search(r'\+CMGR:\s*"([^"]+)",\s*"([^"]+)"(?:,[^,\r\n]*)*?,\s*"([^"]+)"[^\r\n]*\r?\n(.*?)\r?\n(?:\r?\nOK|\r?\n\+CME ERROR|\r?\n\r?\n|OK)', text_view, re.DOTALL)
                        if cmgr_m:
                            stat = cmgr_m.group(1)
                            sender = cmgr_m.group(2)
                            ts_raw = cmgr_m.group(3)
                            body = decode_sms_text(cmgr_m.group(4))
                            
                            # Normalize timestamp e.g. "26/11/04,20:45:00+00" -> "2026-11-04 20:45:00"
                            ts_formatted = time.strftime("%Y-%m-%d %H:%M:%S")
                            if "/" in ts_raw and "," in ts_raw:
                                try:
                                    dp, tp = ts_raw.split(",")[0], ts_raw.split(",")[1].split("+")[0].split("-")[0]
                                    y, m, d = dp.split("/")
                                    year = f"20{y}" if len(y) == 2 else y
                                    ts_formatted = f"{year}-{m}-{d} {tp}"
                                except Exception:
                                    pass

                            print(f"[SMS Received] From: {sender} | Text: {body}")
                            msg = db.save_message(sender, "inbound", body, "received", timestamp=ts_formatted)
                            self.broadcast_event("sms_received", msg)

                            consumed_len = len(text_view[:cmgr_m.end()].encode("utf-8", errors="replace"))
                            raw_buf = raw_buf[consumed_len:]
                            # The message stays on the SIM; only check whether the SIM is nearly full.
                            self._last_fetched_idx = None
                            self.send_at("AT+CPMS?", wait_time=0)
                            continue

                    # 3. Check for +CMGL: (List SMS responses)
                    # Wait for the final OK that ends the list, not an older OK still in the buffer.
                    if "+CMGL:" in text_view and text_view.rfind("\nOK") > text_view.rfind("+CMGL:"):
                        cmgl_items = list(re.finditer(r'\+CMGL:\s*(\d+),"([^"]+)","([^"]+)"(?:,[^,\r\n]*)*,"([^"]+)"\r?\n(.*?)\r?\n(?=\+CMGL:|OK|\r?\n\r?\n)', text_view, re.DOTALL))
                        if cmgl_items:
                            parsed = []
                            for item in cmgl_items:
                                stat = item.group(2)
                                parsed.append({
                                    "idx": int(item.group(1)),
                                    "direction": "outbound" if ("SENT" in stat.upper() or "STO" in stat.upper()) else "inbound",
                                    "sender": item.group(3),
                                    "ts": parse_modem_timestamp(item.group(4)),
                                    "body": decode_sms_text(item.group(5)),
                                })
                            for m in join_long_sms_parts(parsed):
                                db.save_message(m["sender"], m["direction"], m["body"], "received", timestamp=m["ts"])
                            # Messages stay on the SIM (deleting them would lose them if the
                            # database is ever lost); only clear read ones when the SIM is nearly full.
                            self.send_at("AT+CPMS?", wait_time=0)
                            self.broadcast_event("sms_received", {"synced": len(parsed)})

                            end_pos = cmgl_items[-1].end()
                            raw_buf = raw_buf[len(text_view[:end_pos].encode("utf-8", errors="replace")):]
                            continue

                    # 4. Process line-by-line standard single-line URCs
                    while b"\n" in raw_buf:
                        pos = raw_buf.index(b"\n")
                        line = raw_buf[:pos].decode("utf-8", errors="replace").strip()
                        raw_buf = raw_buf[pos+1:]
                        if line:
                            self._handle_urc(line)
            else:
                time.sleep(0.02)

    def _handle_urc(self, line):
        if line.startswith("^DSFLOWRPT"):
            return

        # 1. Incoming Call Detection (RING, +CRING, +CLIP)
        if line.startswith("RING") or line.startswith("+CRING: VOICE"):
            self.last_ring_at = time.time()
            if self.call_state == "IDLE":
                self.call_state = "INCOMING"
                if not self.current_call_id:
                    self.current_call_id = str(uuid.uuid4())
                number = self.caller_id or "Unknown Caller"
                contact = db.find_contact_by_number(number)
                self.active_contact_name = contact["name"] if contact else None
                db.start_call_record(self.current_call_id, number, direction="incoming", contact_name=self.active_contact_name)
                print(f"[!] INCOMING CALL! Caller: {number} ({self.active_contact_name or 'Unknown'})")
                self.broadcast_event("incoming_call", {
                    "call_id": self.current_call_id,
                    "number": number,
                    "contact_name": self.active_contact_name,
                    "carrier": self.carrier_name,
                    "timestamp": time.strftime("%H:%M:%S")
                })
                self._start_ringing()
        elif line.startswith("+CLIP:"):
            self.last_ring_at = time.time()
            match = re.search(r'\+CLIP:\s*"([^"]+)"', line)
            if match and self.call_state in ("IDLE", "INCOMING"):
                self.caller_id = match.group(1)
                self.active_number = self.caller_id
                self.call_state = "INCOMING"
                if not self.current_call_id:
                    self.current_call_id = str(uuid.uuid4())
                contact = db.find_contact_by_number(self.caller_id)
                self.active_contact_name = contact["name"] if contact else None
                db.start_call_record(self.current_call_id, self.caller_id, direction="incoming", contact_name=self.active_contact_name)
                print(f"[+] CALLER ID: {self.caller_id} ({self.active_contact_name or 'Unknown'})")
                self.broadcast_event("incoming_call", {
                    "call_id": self.current_call_id,
                    "number": self.caller_id,
                    "contact_name": self.active_contact_name,
                    "carrier": self.carrier_name,
                    "timestamp": time.strftime("%H:%M:%S")
                })
                self._start_ringing()

        # 2. Outgoing Call Progression (^ORIG, ^CONF, ^CONN, ^CEND)
        elif line.startswith("^ORIG:"):
            self.call_state = "DIALING"
            self.broadcast_event("call_state", {
                "state": "DIALING",
                "number": self.active_number,
                "contact_name": self.active_contact_name
            })
        elif line.startswith("^CONF:"):
            self.call_state = "RINGING"
            self.broadcast_event("call_state", {
                "state": "RINGING",
                "number": self.active_number,
                "contact_name": self.active_contact_name
            })
        elif line.startswith("^CONN:") or line.startswith("+COLP:") or line.startswith("VOICE"):
            self.call_state = "CONNECTED"
            if not self.call_connected_time:
                self.call_connected_time = time.time()
            if self.current_call_id:
                db.update_call_connected(self.current_call_id)
            print("[+] CALL CONNECTED! Starting bidirectional PCM voice routing...")
            self.broadcast_event("call_state", {
                "state": "CONNECTED",
                "number": self.active_number or self.caller_id,
                "contact_name": self.active_contact_name
            })
            self.start_voice_audio()

        elif line.startswith("+CLCC:"):
            # Universal 3GPP call list: +CLCC: <id>, <dir>, <stat>, <mode>, <mpty>, ...
            m = re.search(r'\+CLCC:\s*\d+,\d+,(\d+)', line)
            if m:
                clcc_stat = int(m.group(1))
                if clcc_stat == 0 and self.call_state != "CONNECTED":
                    print("[+] +CLCC confirmed Active call state! Transitioning to CONNECTED.")
                    self.call_state = "CONNECTED"
                    if not self.call_connected_time:
                        self.call_connected_time = time.time()
                    if self.current_call_id:
                        db.update_call_connected(self.current_call_id)
                    self.broadcast_event("call_state", {
                        "state": "CONNECTED",
                        "number": self.active_number or self.caller_id,
                        "contact_name": self.active_contact_name
                    })
                    self.start_voice_audio()

        elif line.startswith("^CEND:") or line.startswith("NO CARRIER") or line.startswith("BUSY"):
            print("[*] CALL TERMINATED / DISCONNECTED.")
            self._finish_call("busy" if line.startswith("BUSY") and self.call_state != "INCOMING" else None)

        # 3. New SMS Indication (+CMTI: "SM", <index> or +CMTI: "ME", <index>)
        elif line.startswith("+CMTI:"):
            match = re.search(r'\+CMTI:\s*"([^"]+)"\s*,\s*(\d+)', line)
            if match:
                mem = match.group(1)
                idx = int(match.group(2))
                print(f"[SMS] New message arrived in {mem} at storage index {idx}")
                self._last_fetched_idx = idx
                threading.Thread(target=self._fetch_single_sms, args=(idx, mem), daemon=True).start()

        # 4. Signal & Network Updates
        elif line.startswith("^RSSI:") or line.startswith("+CSQ:"):
            match = re.search(r'(?:\^RSSI:|\+CSQ:)\s*(\d+)', line)
            if match:
                csq = int(match.group(1))
                self.signal_csq = csq
                if csq > 31:
                    # 99 = "not known or not detectable" (3GPP TS 27.007), not full strength.
                    self.signal_percent = 0
                    self.signal_dbm = 0
                else:
                    self.signal_percent = min(100, int((csq / 31.0) * 100))
                    self.signal_dbm = -113 + (csq * 2)
                self.broadcast_event("status_update", self.get_status())
        elif line.startswith("+COPS:"):
            # +COPS: <mode>,<format>,"<operator>"[,<AcT>]  (3GPP TS 27.007)
            match = re.search(r'\+COPS:\s*\d+\s*,\s*\d+\s*,\s*"([^"]+)"(?:\s*,\s*(\d+))?', line)
            if match:
                raw_op = match.group(1)
                op_map = {
                    "62002": "Telecel Ghana",
                    "62001": "MTN Ghana",
                    "62003": "AT (AirtelTigo)",
                    "62006": "Glo Ghana"
                }
                self.carrier_name = op_map.get(raw_op, raw_op)
                self.network_registered = True
                if match.group(2) is not None:
                    self.network_type = ACT_NAMES.get(int(match.group(2)), self.network_type)
                self.broadcast_event("status_update", self.get_status())
        elif line.startswith("+CREG:"):
            # Unsolicited "+CREG: <stat>" or query reply "+CREG: <n>,<stat>[,...]"
            toks = [t.strip() for t in line.split(":", 1)[1].split(",")]
            if toks and toks[0].isdigit():
                # "<n>,<stat>" (query reply) when the 2nd field is a plain number,
                # otherwise "<stat>[,"<lac>","<ci>"]" (unsolicited).
                stat = int(toks[1]) if len(toks) >= 2 and toks[1].isdigit() else int(toks[0])
                registered = stat in (1, 5)  # 1 = home network, 5 = roaming
                if registered != self.network_registered:
                    self.network_registered = registered
                    if not registered:
                        self.network_type = "Not registered"
                    else:
                        self.send_at("AT+COPS?", wait_time=0)
                    self.broadcast_event("status_update", self.get_status())
        elif line.startswith("^SETPORT:"):
            self._handle_setport_reply(line)
        elif line.startswith("+CPMS:"):
            # "+CPMS: "SM",<used>,<total>,..." (query) or "+CPMS: <used>,<total>,..." (set reply)
            nums = [int(n) for n in re.findall(r"\b\d+\b", line)]
            if len(nums) >= 2 and nums[1] > 0 and nums[0] >= nums[1] - 2:
                # Nearly full: new SMS could not be received. Everything read is already saved
                # in Dialtone's database, so delete only read messages (3GPP TS 27.005 delflag 1).
                print(f"[SMS] SIM storage nearly full ({nums[0]}/{nums[1]}); clearing read messages already saved.")
                self.send_at("AT+CMGD=1,1", wait_time=0)
        elif self._parse_identity_line(line):
            self.broadcast_event("status_update", self.get_status())
        elif line.startswith("^MODE:"):
            if "5" in line:
                self.network_type = "3G (HSPA+)"
            elif "3" in line:
                self.network_type = "2G (EDGE)"
            self.network_registered = True
            self.broadcast_event("status_update", self.get_status())

    def _parse_identity_line(self, line):
        """
        Reads modem identity from ATI ("Manufacturer: ...", "Model: ...", "Revision: ...",
        "IMEI: ...") and AT+CGSN (a bare 15-digit IMEI). Returns True if something changed.
        """
        if time.time() > getattr(self, "_ident_until", 0):
            return False  # only right after ATI / AT+CGSN, never from SMS text etc.
        key, _, val = line.partition(":")
        val = val.strip()
        if re.fullmatch(r"\d{15}", line):
            if self.imei != line:
                self.imei = line
                return True
            return False
        if not val:
            return False
        k = key.strip().lower()
        if k == "manufacturer":
            self.manufacturer = val
            v = vendor_from_manufacturer(val)
            if v and v != self.vendor:
                # The port scan could not tell (generic driver names); adopt the real vendor.
                self.vendor = v
            return True
        if k == "model":
            brand = (self.manufacturer or "").split()[0] if self.manufacturer else ""
            if brand and brand.lower() not in val.lower():
                self.model = f"{brand.title()} {val}"   # e.g. "Huawei K4201"
            else:
                self.model = val
            return True
        if k in ("revision", "firmware"):
            self.firmware = val
            return True
        if k == "imei" and re.fullmatch(r"\d{14,16}", val):
            self.imei = val
            return True
        return False

    def _poll_loop(self):
        """
        Polls signal and keeps COM7 active during calls to prevent Windows USB Selective Suspend.
        """
        while self.running:
            time.sleep(3)
            if not self.modem_connected:
                continue
            if self.at_busy:
                continue
            if self.call_state == "IDLE":
                self.send_at("AT+CSQ", wait_time=0.1)
                self.send_at("AT+CREG?", wait_time=0.1)
            elif self.call_state in ("DIALING", "RINGING", "CONNECTED"):
                self.send_at("AT+CLCC", wait_time=0.05)
                self.send_at("AT+CPAS", wait_time=0.05)

    # -------------------------------------------------------------
    # CALL ACTIONS
    # -------------------------------------------------------------
    def _finish_call(self, final_status=None):
        """Closes the call record, resets the call state and tells the UI the call is over."""
        with self._finish_lock:  # the modem's report and the user's hang-up can arrive together
            if self.call_state == "IDLE":
                return
            # Only time spent actually talking counts; ringing time does not.
            duration = int(time.time() - self.call_connected_time) if self.call_connected_time else 0
            if self.call_connected_time:
                final_status = "completed"
            else:
                final_status = (self._user_hangup or final_status
                                or ("missed" if self.call_state == "INCOMING" else "failed"))
            call_id = self.current_call_id
            self.call_state = "IDLE"  # also stops the ringtone
            self.active_number = ""
            self.caller_id = ""
            self.active_contact_name = None
            self.call_connected_time = None
            self.call_start_time = None
            self.current_call_id = None
            self._user_hangup = None
        if call_id:
            db.finish_call_record(call_id, final_status, duration)
        self.broadcast_event("call_state", {"state": "IDLE"})
        self.stop_voice_audio()
        self.audio_router.set_mute(False)  # never start the next call muted

    def _start_ringing(self):
        if self._ring_thread and self._ring_thread.is_alive():
            return
        self.ring_silenced = False
        self._ring_thread = threading.Thread(target=self._ring_loop, args=(self.current_call_id,), name="Ringtone", daemon=True)
        self._ring_thread.start()

    def _ring_loop(self, call_id):
        """
        Plays the ringtone on the default speaker until the call is answered, declined,
        silenced or given up. Also ends the call as missed when the modem stops reporting
        rings without saying the caller hung up (rings normally repeat every 5 seconds).
        """
        def ringing():
            return self.call_state == "INCOMING" and self.current_call_id == call_id

        h_out = wintypes.HANDLE()
        wfx = WAVEFORMATEX(WAVE_FORMAT_PCM, 1, 16000, 32000, 2, 16, 0)
        opened = False
        try:
            pcm = make_ringtone(16000)
            buf = ctypes.create_string_buffer(pcm, len(pcm))
            hdr = WAVEHDR(ctypes.cast(buf, ctypes.c_char_p), len(pcm), 0, 0, 0, 0, None, 0)
            opened = winmm.waveOutOpen(ctypes.byref(h_out), -1, ctypes.byref(wfx), 0, 0, 0) == 0
            if opened:
                winmm.waveOutPrepareHeader(h_out, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
            else:
                print("[-] Ringtone: no speaker available.")
            next_burst = 0
            while ringing():
                now = time.time()
                if now - self.last_ring_at > 15:
                    print("[*] Ringing stopped without a hang-up report. Marking the call as missed.")
                    self._finish_call("missed")
                    break
                if opened and self.ring_silenced:
                    winmm.waveOutReset(h_out)
                elif opened and now >= next_burst:
                    winmm.waveOutReset(h_out)
                    winmm.waveOutWrite(h_out, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                    next_burst = now + 3.0
                time.sleep(0.05)
        except Exception as e:
            print(f"[-] Ringtone error: {e!r}")
        finally:
            if opened:
                winmm.waveOutReset(h_out)
                winmm.waveOutUnprepareHeader(h_out, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                winmm.waveOutClose(h_out)

    def silence_ringer(self):
        self.ring_silenced = True
        return {"status": "silenced"}

    def dial(self, number):
        if not self.modem_connected or not self.h_at:
            return {"status": "error", "error": "no modem in voice mode is plugged in"}
        if self.call_state != "IDLE":
            return {"status": "error", "error": "another call is still going on"}

        clean_num = re.sub(r"[\s\-().]", "", number)
        if not re.fullmatch(r"\+?[0-9*#]+", clean_num):
            return {"status": "error", "error": "that isn't a phone number"}
        self.active_number = clean_num
        self.current_call_id = str(uuid.uuid4())
        
        contact = db.find_contact_by_number(clean_num)
        self.active_contact_name = contact["name"] if contact else None
        
        db.start_call_record(self.current_call_id, clean_num, direction="outgoing", contact_name=self.active_contact_name)
        
        self.call_state = "DIALING"
        self.call_connected_time = None
        self.call_start_time = time.time()
        
        self.broadcast_event("call_state", {
            "state": "DIALING",
            "number": clean_num,
            "contact_name": self.active_contact_name
        })
        
        # 1. Set volume, then start PC voice audio (vendor-specific routing) right away so
        #    ringback tone, network prompts and voice are heard.
        self.send_at("AT+CLVL=5", wait_time=0.1)
        audio_ok = self.start_voice_audio()

        # 2. Submit cellular dial command (standard 3GPP, works on every voice modem)
        self.send_at(f"ATD{clean_num};", wait_time=0.2)
        result = {"status": "dialing", "number": clean_num, "call_id": self.current_call_id}
        if not audio_ok:
            result["warning"] = self.voice_audio_note()
        return result

    def voice_audio_supported(self):
        """True when Dialtone knows how to route this modem's call audio to the PC."""
        return bool(self.profile["voice_on"]) and bool(self.audio_port)

    def voice_audio_note(self):
        prof = self.profile
        if not prof["voice_on"]:
            return (f"Calling. Call sound through the PC isn't available for {prof['name']} modems yet, "
                    f"so you won't hear the call here.")
        if not self.audio_port:
            return "Calling, but the modem's sound connection wasn't found, so you won't hear the call here. Try unplugging and replugging the modem."
        return "Calling, but call sound couldn't start. Check your speaker and microphone in Windows Sound settings."

    def hangup(self):
        if self.call_state == "IDLE":
            self._user_hangup = None
            self.broadcast_event("call_state", {"state": "IDLE"})  # clears a call screen left open
        else:
            self._user_hangup = "declined" if self.call_state == "INCOMING" else "cancelled"
        self.ring_silenced = True
        self.send_at("ATH", wait_time=0.1)
        self.send_at("AT+CHUP", wait_time=0.1)
        self._finish_call()  # does nothing if the modem's own report already closed the call
        return {"status": "idle"}

    def answer(self):
        if self.call_state != "INCOMING":
            return {"status": "error", "error": "the caller already hung up"}
        print("[*] Answering incoming call...")
        self.ring_silenced = True
        self.send_at("ATA", wait_time=0.3)
        self.call_state = "CONNECTED"
        self.call_connected_time = time.time()
        if self.current_call_id:
            db.update_call_connected(self.current_call_id)
        self.broadcast_event("call_state", {
            "state": "CONNECTED",
            "number": self.caller_id or self.active_number,
            "contact_name": self.active_contact_name
        })
        self.start_voice_audio()
        return {"status": "connected"}

    def hold_call(self):
        self.send_at("AT+CHLD=2")
        self.call_state = "HELD"
        self.broadcast_event("call_state", {"state": "HELD", "number": self.active_number})
        return {"status": "held"}

    def resume_call(self):
        self.send_at("AT+CHLD=1")
        self.call_state = "CONNECTED"
        self.broadcast_event("call_state", {"state": "CONNECTED", "number": self.active_number})
        return {"status": "connected"}

    def send_dtmf(self, digit):
        if not re.fullmatch(r"[0-9*#A-D]", str(digit)):
            return {"status": "error", "error": "not a keypad digit"}
        self.send_at(f"AT+VTS={digit}")
        return {"status": "dtmf_sent", "digit": digit}

    # -------------------------------------------------------------
    # BI-DIRECTIONAL AUDIO ROUTING (COM6 PCM 8000Hz 16-BIT)
    # -------------------------------------------------------------
    def start_voice_audio(self):
        with self.audio_lock:
            try:
                if self.audio_router.running:
                    return True
                if not self.voice_audio_supported():
                    print(f"[!] {self.voice_audio_note()}")
                    return False
                print(f"[*] Engaging voice audio routing ({self.audio_port})...")
                for cmd in self.profile["voice_on"]:
                    self.send_at(cmd, wait_time=0.15)
                self.send_at("AT+CLVL=5", wait_time=0.1)
                success = self.audio_router.start()
                diagnostics.log("STATUS", f"start_voice_audio executed. Success: {success}")
                return success
            except Exception as e:
                print(f"[-] Error starting voice audio routing: {e}")
                diagnostics.log("ERROR", f"start_voice_audio exception: {e}")
                return False

    def stop_voice_audio(self):
        with self.audio_lock:
            was_running = self.audio_router.running
            self.audio_router.stop()
            if was_running and is_valid_handle(self.h_at):
                for cmd in self.profile["voice_off"]:
                    self.send_at(cmd, wait_time=0.05)
            diagnostics.log("STATUS", "stop_voice_audio executed.")

    # -------------------------------------------------------------
    # USSD & SMS
    # -------------------------------------------------------------
    def send_ussd(self, code):
        clean_code = code.strip()
        # Never log what is typed into a menu (it is often a mobile-money PIN), and only the
        # service number of a code, since codes like *110*1*<PIN># can carry secrets too.
        if self.ussd_session_active or not clean_code.startswith(("*", "#")):
            print("[*] Sending USSD menu reply (not logged)")
        else:
            m = re.match(r"[*#]+\d+", clean_code)
            shown = m.group(0) + ("#" if m.group(0) == clean_code.rstrip("#") else "…") if m else "(code)"
            print(f"[*] Sending USSD: {shown}")
        if not self.modem_connected or not is_valid_handle(self.h_at):
            msg = {"type": 2, "text": "Cellular AT port not active (Modem in Broadband Data Mode).", "active": False, "time": time.strftime("%H:%M:%S")}
            self.latest_ussd = msg
            self.broadcast_event("ussd_response", msg)
            return {"status": "error", "message": "Modem not in AT command mode"}
        self.ussd_pending = True
        self.ussd_sent_time = time.time()
        # ",15" = default GSM 7-bit alphabet (3GPP TS 23.038); required by many modems.
        self.send_at(f'AT+CUSD=1,"{clean_code}",15')
        return {"status": "sent", "code": clean_code}

    def cancel_ussd(self):
        print("[*] Cancelling active USSD session...")
        self.send_at("AT+CUSD=2")
        self.ussd_session_active = False
        self.latest_ussd = {"type": 2, "text": "USSD session cancelled.", "active": False, "time": time.strftime("%H:%M:%S")}
        self.broadcast_event("ussd_response", self.latest_ussd)
        return {"status": "cancelled"}

    def send_sms(self, to_number, text):
        clean_num = to_number.strip().replace(" ", "")
        print(f"[*] Submitting SMS to modem: {clean_num} -> {text}")
        
        with self.serial_lock:
            self.at_busy = True
            self.sms_prompt_event.clear()
            self.sms_result_event.clear()
            self.sms_result_text = ""
            try:
                # 1. Text mode
                self.send_at("AT+CMGF=1", wait_time=0.1)
                
                # 2. Send AT+CMGS
                cmd_init = f'AT+CMGS="{clean_num}"\r\n'.encode()
                self._write_at_raw(cmd_init)
                
                # 3. Wait for prompt event from _at_read_loop
                prompt_ok = self.sms_prompt_event.wait(timeout=5.0)
                if not prompt_ok:
                    print("[-] Prompt '>' not received from modem! Cancelling with ESC...")
                    self._write_at_raw(b"\x1b")
                    msg = db.save_message(clean_num, "outbound", text, "failed")
                    self.broadcast_event("sms_failed", msg)
                    return {"status": "failed", "error": "the modem didn't respond, try again in a moment", "message": msg}
                
                # 4. Send SMS body + Ctrl+Z (\x1a)
                body = text.encode("utf-8") + b"\x1a"
                self._write_at_raw(body)
                
                # 5. Wait for network submission confirmation from _at_read_loop
                result_ok = self.sms_result_event.wait(timeout=15.0)
                if result_ok and "+CMGS:" in self.sms_result_text:
                    print(f"[+] SMS successfully transmitted to cellular network: {self.sms_result_text.strip()}")
                    msg = db.save_message(clean_num, "outbound", text, "sent")
                    self.broadcast_event("sms_sent", msg)
                    return {"status": "sent", "message": msg}
                else:
                    err_text = self.sms_result_text.strip() or "Network submission timeout"
                    print(f"[-] SMS network submission failed: {err_text}")
                    self._write_at_raw(b"\x1b")
                    msg = db.save_message(clean_num, "outbound", text, "failed")
                    self.broadcast_event("sms_failed", msg)
                    return {"status": "failed", "error": err_text, "message": msg}
            finally:
                self.at_busy = False

    def _fetch_single_sms(self, idx, mem=None):
        """Reads message at index idx using AT+CMGR directly on COM7."""
        time.sleep(0.3)
        if mem:
            self.send_at(f'AT+CPMS="{mem}","{mem}","{mem}"', wait_time=0.1)
        self.send_at(f"AT+CMGR={idx}", wait_time=0.4)
        # Message is parsed by _at_read_loop and saved to SQLite

    def get_status(self):
        duration = 0
        if self.call_connected_time:
            duration = int(time.time() - self.call_connected_time)
        elif self.call_state in ("DIALING", "RINGING") and getattr(self, "call_start_time", None):
            duration = int(time.time() - self.call_start_time)
            
        mbim = getattr(self, "mbim_mode", False) and not self.modem_connected
        return {
            "modem_connected": self.modem_connected,
            "mbim_mode": mbim,
            "mbim_removable": bool(mbim and getattr(self, "mbim_removable", False)),
            # True for ~45 s after Dialtone started the restart task (see _switch_stick_to_voice).
            "modem_switching": bool(not self.modem_connected and getattr(self, "_stick_restart_tries", 0) in (1, 2, 3)
                                    and time.time() - getattr(self, "_stick_restart_at", 0) < 45),
            "port": self.at_port if self.modem_connected else ("Mobile Broadband" if mbim else "Disconnected"),
            "audio_port": self.audio_port if self.modem_connected else "Disconnected",
            "model": self.model if (self.modem_connected or mbim) else "Searching for Modem...",
            "imei": self.imei if self.modem_connected else "N/A",
            "firmware": self.firmware if self.modem_connected else "N/A",
            "manufacturer": self.manufacturer if self.modem_connected else None,
            "vendor": self.vendor if self.modem_connected else None,
            "voice_audio_supported": self.voice_audio_supported() if self.modem_connected else False,
            "voice_audio_verified": bool(self.modem_connected and self.profile["voice_verified"]),
            "carrier": self.carrier_name if (self.modem_connected or mbim) else "No Cellular Modem",
            "network_type": self.network_type if (self.modem_connected or mbim) else "Offline",
            "network_registered": self.network_registered if self.modem_connected else mbim,
            "signal_csq": self.signal_csq if self.modem_connected else (int(self.signal_percent * 31 / 100) if mbim else 0),
            "signal_percent": self.signal_percent,
            "signal_dbm": self.signal_dbm,
            "call_state": self.call_state,
            "active_number": self.active_number or self.caller_id,
            "caller_id": self.caller_id,
            "contact_name": self.active_contact_name,
            "call_duration": duration,
            "audio_active": self.audio_router.running,
            "is_muted": self.audio_router.is_muted,
            "speaker_enabled": self.audio_router.speaker_enabled,
            "ussd_session_active": self.ussd_session_active,
            "latest_ussd": self.latest_ussd
        }

def make_ringtone(rate):
    """Two short soft trills (about 1.1 s) as 16-bit mono PCM."""
    out = bytearray()
    for start, length in ((0.0, 0.45), (0.6, 0.45)):
        out.extend(bytes(2 * max(0, int(start * rate) - len(out) // 2)))
        n = int(length * rate)
        for i in range(n):
            t = i / rate
            freq = 784 if int(t * 20) % 2 == 0 else 988  # G5 / B5, alternating every 50 ms
            fade = min(1.0, i / (0.01 * rate), (n - i) / (0.08 * rate))
            out.extend(int(32767 * 0.3 * fade * math.sin(2 * math.pi * freq * t)).to_bytes(2, "little", signed=True))
    return bytes(out)

bridge = ModemVoiceBridge("COM7", "COM6")

API_PORT = 8765

# Only the Dialtone desktop shell may drive the modem. Without this check any web page
# open in the user's browser could POST to 127.0.0.1:8765 and dial numbers, send SMS or
# run raw AT commands.
#  - "http://tauri.localhost" / "tauri://localhost": the Tauri (Rust) desktop shell
#  - "null" / "file://": a page opened from disk (legacy Electron shell, local testing)
#  - no Origin header: non-browser clients such as curl or the shell's health check
ALLOWED_ORIGINS = {
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
    "null",
    "file://",
}
# Developers previewing the UI from a local web server can allow extra origins, e.g.
#   set DIALTONE_EXTRA_ORIGINS=http://127.0.0.1:5500
ALLOWED_ORIGINS.update(o.strip() for o in os.environ.get("DIALTONE_EXTRA_ORIGINS", "").split(",") if o.strip())
ALLOWED_HOSTS = {f"127.0.0.1:{API_PORT}", f"localhost:{API_PORT}"}

def parse_query(path):
    """Returns (path, {key: value}) with proper URL decoding (%2B -> '+', %20 -> ' ')."""
    path_clean, _, query_str = path.partition("?")
    params = {k: v[0] for k, v in parse_qs(query_str, keep_blank_values=True).items()}
    return path_clean, params

class APIHandler(BaseHTTPRequestHandler):
    def _send_cors(self):
        origin = self.headers.get("Origin")
        self.send_header("Access-Control-Allow-Origin", origin if origin in ALLOWED_ORIGINS else "null")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, DELETE")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Vary", "Origin")

    def _request_allowed(self):
        origin = self.headers.get("Origin")
        if origin is not None and origin not in ALLOWED_ORIGINS:
            return False
        # Blocks DNS-rebinding attacks, where a hostile site resolves its own name to 127.0.0.1.
        host = self.headers.get("Host")
        if host is not None and host not in ALLOWED_HOSTS:
            return False
        return True

    def _dispatch(self, handler):
        if not self._request_allowed():
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status": "error", "error": "Forbidden origin"}')
            return
        try:
            handler()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as e:
            print(f"[-] API error on {self.command} {self.path}: {e!r}")
            try:
                self.send_response(500)
                self._send_cors()
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"status": "error", "error": str(e)}).encode())
            except Exception:
                pass

    def log_request(self, code="-", size="-"):
        # The UI polls /api/status every 2 seconds; logging each request would grow
        # backend.log without bound. Errors are still logged via log_error.
        pass

    def do_OPTIONS(self):
        if not self._request_allowed():
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(200)
        self._send_cors()
        self.end_headers()

    def do_GET(self):
        self._dispatch(self._handle_get)

    def do_POST(self):
        self._dispatch(self._handle_post)

    def do_DELETE(self):
        self._dispatch(self._handle_delete)

    def _handle_get(self):
        path_clean, query_params = parse_query(self.path)

        if path_clean == "/api/status":
            self._respond_json(bridge.get_status())

        elif path_clean == "/api/calls":
            f_type = query_params.get("filter", "all")
            search = query_params.get("search", "")
            calls = db.get_call_history(filter_type=f_type, search=search)
            self._respond_json(calls)

        elif path_clean == "/api/conversations":
            search = query_params.get("search", "")
            convs = db.get_conversations(search=search)
            self._respond_json(convs)

        elif path_clean == "/api/messages":
            num = query_params.get("number", "")
            msgs = db.get_messages(num)
            self._respond_json(msgs)

        elif path_clean == "/api/contacts":
            search = query_params.get("search", "")
            contacts = db.get_contacts(search=search)
            self._respond_json(contacts)

        elif path_clean == "/api/ussd":
            self._respond_json({
                "latest": bridge.latest_ussd,
                "session_active": bridge.ussd_session_active
            })

        elif path_clean == "/api/audio/diagnostics":
            thread_health = bridge.audio_router.get_thread_health()
            snap = diagnostics.snapshot(thread_statuses=thread_health, call_state=bridge.call_state)
            self._respond_json(snap)

        elif path_clean == "/api/events":
            self.send_response(200)
            self._send_cors()
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            q = queue.Queue()
            with bridge.subscribers_lock:
                bridge.subscribers.append(q)

            init_payload = json.dumps({"event": "status_update", "data": bridge.get_status()})
            self.wfile.write(f"event: status_update\ndata: {init_payload}\n\n".encode())
            self.wfile.flush()

            try:
                # Keep the stream open even while no modem is plugged in; otherwise the UI
                # never receives the "modem_connected" event. The loop ends when the client
                # disconnects (the write raises).
                while True:
                    try:
                        msg = q.get(timeout=15.0)
                        self.wfile.write(msg.encode())
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": heartbeat\n\n")
                        self.wfile.flush()
            except Exception:
                pass
            finally:
                with bridge.subscribers_lock:
                    if q in bridge.subscribers:
                        bridge.subscribers.remove(q)
        else:
            self.send_response(404)
            self.end_headers()

    def _handle_post(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length).decode("utf-8") if content_length > 0 else "{}"
        try:
            data = json.loads(body) if body else {}
        except Exception:
            data = {}

        if self.path == "/api/shutdown":
            # Sent by the desktop shell when Dialtone quits: hand the modem back to
            # Windows in internet mode, then exit.
            print("[*] Shutdown requested by the desktop shell.")
            self._respond_json({"status": "ok"})
            def _finish():
                threading.Timer(6.0, lambda: os._exit(0)).start()  # never outlive a stuck cleanup
                try:
                    bridge.release_to_internet()
                finally:
                    os._exit(0)
            threading.Thread(target=_finish, name="Shutdown", daemon=True).start()

        elif self.path == "/api/dial":
            number = data.get("number", "").strip()
            res = bridge.dial(number)
            self._respond_json(res)

        elif self.path == "/api/hangup":
            res = bridge.hangup()
            self._respond_json(res)

        elif self.path == "/api/answer":
            res = bridge.answer()
            self._respond_json(res)

        elif self.path == "/api/silence":
            self._respond_json(bridge.silence_ringer())

        elif self.path == "/api/hold":
            res = bridge.hold_call()
            self._respond_json(res)

        elif self.path == "/api/resume":
            res = bridge.resume_call()
            self._respond_json(res)

        elif self.path == "/api/dtmf":
            digit = data.get("digit", "1")
            res = bridge.send_dtmf(digit)
            self._respond_json(res)

        elif self.path == "/api/ussd":
            code = data.get("code", "").strip()
            res = bridge.send_ussd(code)
            self._respond_json(res)

        elif self.path == "/api/ussd/cancel":
            res = bridge.cancel_ussd()
            self._respond_json(res)

        elif self.path == "/api/sms/send":
            to = data.get("to", "").strip()
            text = data.get("text", "").strip()
            res = bridge.send_sms(to, text)
            self._respond_json(res)

        elif self.path == "/api/messages/read":
            number = data.get("number", "").strip()
            db.mark_conversation_read(number)
            self._respond_json({"status": "marked_read", "number": number})

        elif self.path == "/api/conversations/delete":
            number = data.get("number", "").strip()
            db.delete_conversation(number)
            self._respond_json({"status": "deleted", "number": number})

        elif self.path == "/api/contacts/delete":
            cid = data.get("id")
            db.delete_contact(cid)
            self._respond_json({"status": "deleted", "id": cid})

        elif self.path == "/api/calls/clear":
            db.clear_call_history()
            self._respond_json({"status": "cleared"})

        elif self.path == "/api/contacts/save":
            name = data.get("name", "").strip()
            number = data.get("phone_number", "").strip()
            category = data.get("category", "Personal")
            notes = data.get("notes", "")
            avatar_color = data.get("avatar_color", "#8b5cf6")
            contact = db.save_contact(name, number, avatar_color=avatar_color, category=category, notes=notes)
            self._respond_json(contact)

        elif self.path == "/api/audio/mute":
            muted = bool(data.get("muted", False))
            bridge.audio_router.set_mute(muted)
            self._respond_json({"status": "updated", "muted": muted})

        elif self.path == "/api/audio/speaker":
            enabled = bool(data.get("enabled", True))
            bridge.audio_router.set_speaker(enabled)
            self._respond_json({"status": "updated", "speaker_enabled": enabled})

        elif self.path == "/api/audio/start":
            res = bridge.start_voice_audio()
            self._respond_json({"status": "started" if res else "failed"})

        elif self.path == "/api/audio/stop":
            bridge.stop_voice_audio()
            self._respond_json({"status": "stopped"})

        elif self.path == "/api/audio/test":
            def chime():
                wfx = WAVEFORMATEX(WAVE_FORMAT_PCM, 1, 8000, 16000, 2, 16, 0)
                h_out = wintypes.HANDLE()
                if winmm.waveOutOpen(ctypes.byref(h_out), -1, ctypes.byref(wfx), 0, 0, 0) == 0:
                    pcm = bytearray()
                    for i in range(3200): # 0.4s D5 (587Hz)
                        s = int(32767 * 0.25 * math.sin(2 * math.pi * 587 * i / 8000))
                        pcm.extend(s.to_bytes(2, "little", signed=True))
                    for i in range(4800): # 0.6s A5 (880Hz)
                        s = int(32767 * 0.25 * math.sin(2 * math.pi * 880 * i / 8000))
                        pcm.extend(s.to_bytes(2, "little", signed=True))
                    buf = ctypes.create_string_buffer(bytes(pcm))
                    hdr = WAVEHDR(ctypes.cast(buf, ctypes.c_char_p), len(pcm), 0, 0, 0, 0, None, 0)
                    winmm.waveOutPrepareHeader(h_out, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                    winmm.waveOutWrite(h_out, ctypes.byref(hdr), ctypes.sizeof(WAVEHDR))
                    time.sleep(1.1)
                    winmm.waveOutReset(h_out)
                    winmm.waveOutClose(h_out)
            threading.Thread(target=chime, daemon=True).start()
            self._respond_json({"status": "testing_audio"})

        elif self.path == "/api/at":
            cmd = data.get("command", "").strip()
            bridge.send_at(cmd)
            self._respond_json({"status": "executed", "command": cmd})
        else:
            self.send_response(404)
            self.end_headers()

    def _handle_delete(self):
        path_clean, query_params = parse_query(self.path)

        if path_clean == "/api/calls":
            call_id = query_params.get("id")
            if call_id:
                db.delete_call_record(call_id)
            else:
                db.clear_call_history()
            self._respond_json({"status": "deleted"})

        elif path_clean == "/api/conversations":
            number = query_params.get("number")
            if number:
                db.delete_conversation(number)
            self._respond_json({"status": "deleted"})

        elif path_clean == "/api/messages":
            msg_id = query_params.get("id")
            if msg_id:
                db.delete_message(int(msg_id))
            self._respond_json({"status": "deleted"})

        elif path_clean == "/api/contacts":
            c_id = query_params.get("id")
            if c_id:
                db.delete_contact(int(c_id))
            self._respond_json({"status": "deleted"})
        else:
            self.send_response(404)
            self.end_headers()

    def _respond_json(self, data):
        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

def _watch_parent_process(parent_pid):
    """
    Exits the backend when the desktop shell that launched it is gone (for example after
    a crash or a forced kill), so the modem COM ports are never left locked by an orphan.
    """
    SYNCHRONIZE = 0x00100000
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.WaitForSingleObject.restype = wintypes.DWORD
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    h = k32.OpenProcess(SYNCHRONIZE, False, parent_pid)
    if not h:
        print(f"[-] Parent process {parent_pid} not found; parent watchdog disabled.")
        return
    k32.WaitForSingleObject(h, 0xFFFFFFFF)  # INFINITE
    print("[*] Desktop shell exited. Shutting down backend...")
    threading.Timer(6.0, lambda: os._exit(0)).start()  # never outlive a stuck cleanup
    try:
        bridge.release_to_internet()
    except Exception:
        pass
    os._exit(0)

def run_server(port=API_PORT):
    # Bind first: if another backend already owns the port, exit before touching the modem.
    server_address = ("127.0.0.1", port)
    httpd = None
    for attempt in range(10):
        try:
            httpd = ThreadingHTTPServer(server_address, APIHandler)
            break
        except OSError as e:
            # A previous backend may still be shutting down (e.g. quick app restart).
            last_error = e
            time.sleep(0.5)
    if httpd is None:
        print(f"[-] Cannot listen on 127.0.0.1:{port} ({last_error}). Is another Dialtone backend running?")
        sys.exit(2)

    parent_pid = os.environ.get("DIALTONE_PARENT_PID", "")
    if parent_pid.isdigit():
        threading.Thread(target=_watch_parent_process, args=(int(parent_pid),), name="Parent-Watchdog", daemon=True).start()

    set_huawei_plugin_mode(voice=True)  # a Huawei stick plugged in from now on comes up voice-ready
    at_p, aud_p = scan_cellular_modem_ports()
    if at_p:
        bridge.open(at_p, aud_p)
    else:
        print("[*] No cellular modem detected on startup. Hardware watchdog scanner armed...")

    bridge.start_hardware_watchdog()

    print(f"[+] Dialtone Backend listening on http://127.0.0.1:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        bridge.close()
        httpd.server_close()

if __name__ == "__main__":
    run_server()
