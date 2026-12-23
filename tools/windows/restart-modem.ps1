# Dialtone: restart a Huawei USB modem so Windows enumerates it again (picking up its
# start-up mode setting) without a physical replug. Run by the "\Dialtone\Restart modem" task.
$ErrorActionPreference = 'Continue'
$log = Join-Path $PSScriptRoot 'restart-modem.log'
function Write-Log($m) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" | Out-File -Append -Encoding utf8 $log }
function Get-Huawei { Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match '^USB\\VID_12D1&PID_[0-9A-F]{4}\\[^\\&]+$' } }
function Test-InternetMode { [bool](Get-Huawei | Where-Object { $_.InstanceId -match 'PID_1F17' -and (Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like ($_.InstanceId) }) }) -and [bool](Get-PnpDevice -PresentOnly -Class Net -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match 'VID_12D1' -or $_.FriendlyName -match 'Mobile Broadband' -and $_.InstanceId -match '12D1' }) }
function Test-Mbim { [bool](Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -match '^USB\\VID_12D1&PID_1F17&MI_00' }) }

Add-Type -Namespace DT -Name Hub -MemberDefinition @"
[DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)]
public static extern Microsoft.Win32.SafeHandles.SafeFileHandle CreateFile(string n, uint a, uint s, IntPtr sa, uint c, uint f, IntPtr t);
[DllImport("kernel32.dll", SetLastError=true)]
public static extern bool DeviceIoControl(Microsoft.Win32.SafeHandles.SafeFileHandle h, uint code, byte[] inb, int inl, byte[] outb, int outl, out int ret, IntPtr ov);
"@

$dev = Get-Huawei | Select-Object -First 1
if (-not $dev) { Write-Log "No Huawei modem present."; exit 0 }
$id = $dev.InstanceId
Write-Log "Restarting $id (MBIM: $(Test-Mbim))"
$parent = (Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_Parent).Data
$port = [uint32](Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_Address).Data

# 1. Remove the device entry and rescan.
& pnputil.exe /remove-device $id /subtree | Out-Null
Start-Sleep -Seconds 1
& pnputil.exe /scan-devices | Out-Null
Start-Sleep -Seconds 6
if (-not (Test-Mbim)) { Write-Log "Done after remove + rescan (MBIM: False)."; exit 0 }

# 2. Still in internet mode: power-cycle its hub port (a software replug).
$hubPath = '\\?\' + ($parent -replace '\\', '#') + '#{f18a0e88-c30c-11d0-8815-00a0c906bed8}'
$h = [DT.Hub]::CreateFile($hubPath, 0x40000000, 2, [IntPtr]::Zero, 3, 0, [IntPtr]::Zero)
if ($h.IsInvalid) { Write-Log "Cannot open hub $parent (error $([Runtime.InteropServices.Marshal]::GetLastWin32Error()))."; exit 1 }
$buf = New-Object byte[] 8; [BitConverter]::GetBytes($port).CopyTo($buf, 0); $ret = 0
$ok = [DT.Hub]::DeviceIoControl($h, 0x220444, $buf, 8, $buf, 8, [ref]$ret, [IntPtr]::Zero)
$err = [Runtime.InteropServices.Marshal]::GetLastWin32Error(); $h.Close()
Start-Sleep -Seconds 6
Write-Log "Port cycle on $parent port $port : ok=$ok error=$err (MBIM now: $(Test-Mbim))."