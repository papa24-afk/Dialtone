# Using a Huawei stick on a new Windows PC

Huawei sticks such as the Vodafone K4201 have two modes:

- **Internet mode** (Windows "Mobile Broadband"). This is what Windows picks by default.
- **Voice mode**: serial ports that Dialtone uses for calls, texts and balance codes.
  Voice mode uses Windows' built-in serial driver, so no driver needs installing.

Windows puts a new stick in internet mode. To get to voice mode, Dialtone needs the stick
to show its USB drive (CD) first. Then it sends the switch command.

## The one step every new PC needs

Run this once from an **administrator** command prompt or PowerShell, then unplug and
replug the stick:

```powershell
reg add "HKLM\SYSTEM\CurrentControlSet\Control\usbflags\12D11F170102" /v osvc /t REG_BINARY /d 0000 /f
```

From then on, the stick comes up as its USB drive, and Dialtone switches it to voice mode
within about 20 seconds when Dialtone is open. Without Dialtone, the stick stays as the USB
drive and gives no internet. To have Dialtone switch it back to internet mode when you quit,
also do step 1 below. To skip the replug, also do step 2.

`12D11F170102` is the K4201's ID. Another Huawei model has a different ID: look under
`HKLM\SYSTEM\CurrentControlSet\Control\usbflags` for the `12D1....` key with an `osvc` value.
Leave the keys of its voice-mode IDs alone (`12D114FB...`, `12D11001...`). Setting those to
`0000` stops the stick from starting in voice mode.

# Switching modes automatically (optional)

The stick only changes mode when it restarts. When Dialtone opens, it sets the stick to come
back in voice mode. When you quit, it sets it back to internet mode and restarts the stick
with a modem command. A stick in internet mode doesn't accept modem commands, so on its own
Dialtone can't restart it, and you have to unplug and replug it once after opening Dialtone.

The optional steps below change that. They need an administrator PowerShell.

## 1. Let your account set the stick's start-up mode

Without this, Dialtone can't choose the mode, and the stick stays in whichever mode Windows
last picked.

```powershell
$sid  = (New-Object Security.Principal.NTAccount('YOUR-USER-NAME')).Translate([Security.Principal.SecurityIdentifier])
$path = 'SYSTEM\CurrentControlSet\Control\usbflags\12D11F170102'
[Microsoft.Win32.Registry]::LocalMachine.CreateSubKey($path).Close()
$k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($path, 'ReadWriteSubTree', 'ChangePermissions, ReadKey, WriteKey')
$acl = $k.GetAccessControl()
$acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule($sid, 'QueryValues, SetValue', 'Allow')))
$k.SetAccessControl($acl); $k.Close()
```

`12D11F170102` is the K4201's ID in internet mode. Another Huawei model has a different ID:
look under `HKLM\SYSTEM\CurrentControlSet\Control\usbflags` for the `12D1....` key with
an `osvc` value.

## 2. Install the restart script and task

1. Copy `restart-modem.ps1` (in this folder) to `C:\ProgramData\Dialtone\`. Then make that
   folder changeable by administrators only: Properties > Security > Advanced > Disable
   inheritance. Keep SYSTEM and Administrators with full control and Users with Read & execute.
2. Register the task that Dialtone starts:

```powershell
$a = New-ScheduledTaskAction -Execute "$env:windir\System32\WindowsPowerShell\v1.0\powershell.exe" `
     -Argument '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "C:\ProgramData\Dialtone\restart-modem.ps1"'
$p = New-ScheduledTaskPrincipal -UserId 'YOUR-USER-NAME' -LogonType S4U -RunLevel Highest
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskPath '\Dialtone\' -TaskName 'Restart modem' -Action $a -Principal $p -Settings $s
```

When Dialtone finds the stick in internet mode, it runs `schtasks /run /tn "\Dialtone\Restart modem"`.
It does this at most 3 times per session, 90 seconds apart. The script first removes the
stick's device entry and rescans. If the stick is still in internet mode, it power-cycles the
stick's USB port, which works like a replug. The stick comes back as its USB drive, and
Dialtone switches it to voice mode within about 25 seconds. Each run is logged to
`C:\ProgramData\Dialtone\restart-modem.log`.

Admin tools that combine steps 1 and 2 in one script can trip Windows Defender's
"potentially unwanted" check, so the steps are kept separate here.

## Undo

```powershell
Unregister-ScheduledTask -TaskPath '\Dialtone\' -TaskName 'Restart modem' -Confirm:$false
Remove-Item -Recurse 'C:\ProgramData\Dialtone'
```

The permission from step 1 can be removed in `regedit` (right-click the key > Permissions).
