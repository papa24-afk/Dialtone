# Supported Modems & Hardware Compatibility Guide

This document maintains the hardware compatibility list, chipset specifications, and configuration details for USB cellular modems used with Dialtone.

> **Important Note on Cellular Voice Support:** Not all cellular USB dongles support voice calls. Many newer 4G/LTE USB modems operate exclusively as mobile broadband data cards (NDIS/CDC-ECM/MBIM) without internal voice baseband routing or voice AT commands enabled in firmware. **Dialtone does not claim voice capabilities for data-only modems.**

---

## 1. Hardware Compatibility Status

| Modem | USB vendor ID | Texts and USSD | Calls with sound through the PC | Status |
| :--- | :--- | :--- | :--- | :--- |
| **Huawei K4201** (Vodafone K4201) | `12D1` | Yes | Yes | **Tested on real hardware** |
| Other Huawei sticks | `12D1` | Expected | Expected if the firmware allows voice | Untested |
| Quectel (UC20, EC20, EC25) | `2C7C` | Expected | Commands included (`AT+QPCMV`) | Untested |
| SIMCom (SIM7500, SIM7600) | `1E0E` | Expected | Commands included (`AT+CPCMREG`) | Untested |
| ZTE | `19D2` | Expected once COM ports show | No | Untested |
| Sierra Wireless | `1199` | Expected once COM ports show | No | Untested |
| Telit | `1BC7` | Expected once COM ports show | No | Untested |
| Fibocom | `2CB7` | Expected once COM ports show | No | Untested |
| Qualcomm-based | `05C6` | Expected once COM ports show | No | Untested |
| HiLink / router-mode sticks | any | No | No | Not supported |
| Modems built into laptops | any | No | No | Not supported |

"Expected" means Dialtone uses standard commands (3GPP TS 27.005 / 27.007) that these modems should accept, but nobody has confirmed it yet. Automatic mode switching works only for Huawei sticks. Other brands must already show COM ports in Device Manager.

If you test a modem, please report it with the [modem verification template](../.github/ISSUE_TEMPLATE/modem_verification.md).

---

## 2. Deep Dive: Huawei K4201 (Vodafone K4201-I)

The **Huawei K4201** is the primary reference modem developed and tested with Dialtone.

<p align="center">
  <img src="screenshots/huawei_k4201_hardware.jpg" alt="Huawei K4201 / Vodafone K4201-I USB Dongle" width="280" />
  <br />
  <em>Figure 1: Verified Huawei K4201 (Vodafone K4201-I) HSPA+ USB Modem.</em>
</p>

### Technical Profile
- **Chipset:** HiSilicon Balong V3R2 / Qualcomm baseband.
- **Form Factor:** USB 2.0 Dongle with standard SIM slot.
- **Networks:** HSPA+ / UMTS (900/2100 MHz) and GSM / GPRS / EDGE (850/900/1800/1900 MHz).
- **Audio Interface:** Secondary CDC-ACM serial port (`COM6`) carrying 16-bit 8000Hz mono PCM audio frames.
- **AT Command Port:** Primary CDC-ACM serial port (`COM7`).

### USB Operating Modes

| Mode | USB VID & PID | Driver Assigned | Description |
| :--- | :--- | :--- | :--- |
| **CD-ROM / Storage** | `VID_12D1&PID_1F17` or `PID_1F01` | `usbstor.sys` (Mass Storage) | Initial mode on power-up presenting virtual CD containing Vodafone driver installer. |
| **Mobile Broadband** | `VID_12D1&PID_1F17` or `PID_14DB` | `wmbclass.sys` (MBIM) | Windows 10/11 default data broadband mode. Voice and AT ports are not exposed. |
| **Composite Voice & Serial** | `VID_12D1&PID_14FB` | `usbser.sys` (USB Serial) | Target Dialtone mode. Exposes AT command interface (`MI_00`) and PCM voice streaming interface (`MI_01`). |
| **Vendor Voice & Serial** | `VID_12D1&PID_1001` | Needs a driver | Same two interfaces, used on PCs that already have a driver for them. |

---

## 3. Modem Modes: Stick vs. HiLink

When selecting a cellular modem for desktop communication, understanding the firmware mode is vital:

### 1. Traditional "Stick" Mode (Recommended for Dialtone)
- Presents direct virtual serial COM ports (`usbser`).
- Standard Hayes AT command set (`ATD`, `ATA`, `AT+CMGS`, `AT+CUSD`).
- Permits low-level baseband audio DSP interaction.
- Ideal for Dialtone's calling, SMS, and USSD architecture.

### 2. "HiLink" Mode (Router / Web UI Mode)
- Presents the modem to Windows as an Ethernet network card (CDC-ECM / RNDIS) at `192.168.8.1`.
- Managed via an internal web dashboard.
- Traditional serial COM ports and voice endpoints are disabled or locked behind proprietary HTTP APIs.

---

## 4. How to Inspect Your Modem's Hardware IDs & COM Ports

To identify your modem's current state on Windows:

1. Press `Win + X` and select **Device Manager**.
2. Check the following sections:
   - **Ports (COM & LPT):** Look for `USB Serial Device` or `Huawei Mobile Connect - 3G PC UI Interface`. Note the COM port number (e.g., `COM7`).
   - **Network adapters:** Look for `Cellular` or `Mobile Broadband Adapter` (indicates MBIM/Broadband mode).
   - **DVD/CD-ROM drives:** Look for virtual carrier drives (indicates Mass Storage mode).
3. To view Hardware IDs:
   - Right-click the device -> **Properties** -> **Details** tab.
   - In the Property drop-down, select **Hardware Ids**.
   - You will see strings like `USB\VID_12D1&PID_14FB&REV_0102&MI_00`.

---

## 5. Mode Switching (Huawei)

When a Huawei stick shows its CD drive, Dialtone waits 3 seconds (so Windows can finish reading the drive) and sends one SCSI command:

| Command | Stick comes back as | Used first when |
| :--- | :--- | :--- |
| `11 06 00 00 ...` | `PID_14FB`, standard ports, built-in Windows driver | The PC has no driver for `PID_1001` (most PCs) |
| `11 06 30 00 00 00 00 01 ...` | `PID_1001`, vendor ports, needs a driver | The PC already has that driver |

If the CD drive is still there 12 seconds later, Dialtone tries the other command. `11 06 00` has made a K4201 drop off USB when it was sent as soon as the drive appeared. If that happens, unplug the stick and plug it back in.

Do not eject the CD drive yourself. Dialtone needs it to send the command.

If Windows starts the stick straight in Mobile Broadband mode, there is no CD drive to switch. See [tools/windows/README.md](../tools/windows/README.md) for the one-time fix.

Dialtone no longer writes its own port layout to the modem (`AT^SETPORT`), as version 1.0.0 did. It only removes the `FF` setting if it finds one, because that setting hides the CD drive.
