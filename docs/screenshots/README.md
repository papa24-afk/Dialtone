# Dialtone Screenshot Gallery & Checklist

This directory holds verified screenshots and visual media for Dialtone.

To maintain strict developer trust and technical integrity, **no mockups, simulated screenshots, or synthetic device images** are committed to this repository. All visual media must be captured directly from physical hardware sessions.

---

## Screenshot Inventory & Pending Gallery

Phone numbers in these screenshots are covered for privacy.

| Screenshot ID | Description | Target UI View | Hardware / Environment | Status |
| :--- | :--- | :--- | :--- | :---: |
| `01_main_interface.png` | Dialtone Main Dashboard showing connected carrier and quick dials | Home Dashboard | HP EliteBook x360 + Huawei K4201 | **Present** |
| `02_connected_modem.png` | Hardware recognition, signal strength, and carrier badge | Top Navigation Bar & Devices Tab | Huawei K4201 (Telecel Ghana) | **Present** |
| `03_dial_pad.png` | Telephone dialer with numeric keypad, carrier shortcuts, and recents | Calls Tab | HP EliteBook x360 | **Present** |
| `04_active_call.png` | In-call controls (Mute, Hold, DTMF touch-tones, Duration timer) | Active Call Screen | Huawei K4201 (COM6 Audio Routing) | **Present** |
| `05_incoming_call.png` | Incoming call alert modal with Caller ID resolution from Contacts | Call Alert Modal | Huawei K4201 | *Pending User Upload* |
| `06_messages_inbox.png` | SMS conversation threads and multi-party text messaging | Messages Tab | Huawei K4201 SIM SMS Storage | *Pending User Upload* |
| `07_ussd_terminal.png` | Interactive USSD session terminal with balance inquiry response | USSD Console (*124# query) | Telecel Ghana Baseband Network | *Pending User Upload* |
| `08_audio_settings.png` | Real-time PCM audio routing diagnostics and waveOut/waveIn device selection | Audio Tab | Realtek Audio + USB COM6 Audio | **Present** |
| `09_device_manager.png` | Windows Device Manager showing `usbser` bindings for COM7 and COM6 | Windows Device Manager | Windows 11 Build 22631 | *Pending User Upload* |
| `10_call_ended.png` | Summary after a call, with the total call time | Calls Tab | Huawei K4201 (Telecel Ghana) | **Present** |
| `11_calling.png` | Outgoing call before it is answered | Calls Tab | Huawei K4201 (Telecel Ghana) | **Present** |
| `huawei_k4201_hardware.jpg` | Physical photograph of the Huawei K4201 (Vodafone K4201-I) USB dongle | Physical Hardware Proof | HP EliteBook x360 1040 G7 | **Verified & Present** |

### Verified Hardware Photograph

<p align="center">
  <img src="huawei_k4201_hardware.jpg" alt="Huawei K4201 / Vodafone K4201-I USB Cellular Dongle" width="360" />
  <br />
  <em>Figure 1: Physical Huawei K4201 (Vodafone K4201-I) HSPA+ USB stick used for hardware verification on Telecel Ghana.</em>
</p>

---

## Guidelines for Contributing Screenshots

When uploading screenshots to this directory:
1. **Resolution:** Capture at native window resolution (1220x800 or full screen) in PNG format.
2. **Privacy:** **Redact or sanitize any personal phone numbers**, real SIM IMSI numbers, or personal contact names.
3. **Accuracy:** Keep all modem diagnostic logs and version numbers visible to assist debugging.
