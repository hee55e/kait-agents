param(
  [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName Microsoft.VisualBasic
Add-Type -AssemblyName System.Windows.Forms
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class NativeMethods {
  [DllImport("user32.dll")]
  public static extern bool PostMessage(IntPtr hWnd, UInt32 Msg, IntPtr wParam, IntPtr lParam);

  [DllImport("user32.dll")]
  public static extern bool IsWindowVisible(IntPtr hWnd);
}
"@

function Test-Url {
  param(
    [Parameter(Mandatory = $true)][string]$Url,
    [int]$TimeoutSec = 5
  )

  try {
    $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
    return ($response.StatusCode -ge 200 -and $response.StatusCode -lt 300)
  } catch {
    return $false
  }
}

function Wait-Url {
  param(
    [Parameter(Mandatory = $true)][string]$Url,
    [int]$TimeoutSec = 30
  )

  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    if (Test-Url -Url $Url -TimeoutSec 5) {
      return $true
    }
    Start-Sleep -Milliseconds 500
  }

  throw "Timed out waiting for $Url"
}

function Get-KaitElectronProcesses {
  Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.ProcessName -match 'electron|kait' -or $_.MainWindowTitle -match 'KAIT' } |
    Select-Object ProcessName, Id, StartTime, MainWindowHandle, MainWindowTitle
}

$desktop = Join-Path $RepoRoot 'kait_desktop'
$studio = Join-Path $RepoRoot 'kait_studio'
$backendPython = Join-Path $RepoRoot 'kait_os_main\venv\Scripts\python.exe'
$frontendLauncher = Join-Path $studio 'node_modules\.bin\vite.cmd'
$frontendUrl = 'http://127.0.0.1:5173'
$backendHealthUrl = 'http://127.0.0.1:17801/health'
$debugUrl = 'http://127.0.0.1:9222/json/version'

if (-not (Test-Url -Url $backendHealthUrl -TimeoutSec 3)) {
  Start-Process -FilePath $backendPython -WorkingDirectory $RepoRoot -ArgumentList @(
    '-m',
    'kait_os_main.platforms.client.main',
    '--host', '127.0.0.1',
    '--port', '17801',
    '--no-open-ui'
  ) | Out-Null
}

if (-not (Test-Url -Url $frontendUrl -TimeoutSec 3)) {
  $frontendCmd = 'cd /d "' + $studio + '" && call "' + $frontendLauncher + '" --host 127.0.0.1 --port 5173'
  Start-Process cmd.exe -ArgumentList '/c', $frontendCmd -WorkingDirectory $studio | Out-Null
}

Wait-Url -Url $backendHealthUrl -TimeoutSec 45 | Out-Null
Wait-Url -Url $frontendUrl -TimeoutSec 45 | Out-Null

$launchCutoff = Get-Date
$cmd = 'cd /d "' + $desktop + '" && set KAIT_DEV_MODE=true && set KAIT_DESKTOP_DEVTOOLS=false && set VITE_DEV_URL=http://127.0.0.1:5173 && npm run dev -- --remote-debugging-port=9222'
Start-Process cmd.exe -ArgumentList '/c', $cmd -WorkingDirectory $desktop | Out-Null

Start-Sleep -Seconds 12
$processCandidates = Get-KaitElectronProcesses
$electron = $processCandidates |
  Where-Object { $_.StartTime -ge $launchCutoff.AddSeconds(-2) } |
  Sort-Object StartTime -Descending |
  Select-Object -First 1
if (-not $electron) {
  $electron = $processCandidates |
    Where-Object { $_.MainWindowHandle -ne 0 -or $_.MainWindowTitle } |
    Sort-Object StartTime -Descending |
    Select-Object -First 1
}
if (-not $electron) {
  $processCandidates | ConvertTo-Json -Depth 4
  throw 'Electron process not found after launch'
}

$initial = [pscustomobject]@{
  pid = $electron.Id
  mainWindowTitle = $electron.MainWindowTitle
  mainWindowHandle = $electron.MainWindowHandle
  visible = [bool][NativeMethods]::IsWindowVisible([IntPtr]$electron.MainWindowHandle)
}

[void][NativeMethods]::PostMessage([IntPtr]$electron.MainWindowHandle, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero)
Start-Sleep -Seconds 2

$afterClose = Get-KaitElectronProcesses | Where-Object { $_.Id -eq $electron.Id } | Select-Object -First 1
$closeState = [pscustomobject]@{
  alive = [bool]$afterClose
  mainWindowHandle = if ($afterClose) { $afterClose.MainWindowHandle } else { 0 }
  mainWindowTitle = if ($afterClose) { $afterClose.MainWindowTitle } else { '' }
  visible = if ($afterClose) { [bool][NativeMethods]::IsWindowVisible([IntPtr]$afterClose.MainWindowHandle) } else { $false }
}

Start-Process cmd.exe -ArgumentList '/c', $cmd -WorkingDirectory $desktop | Out-Null
Start-Sleep -Seconds 8

$restored = Get-KaitElectronProcesses |
  Where-Object { $_.MainWindowHandle -ne 0 -or $_.MainWindowTitle } |
  Sort-Object StartTime -Descending |
  Select-Object -First 1
if (-not $restored) {
  throw 'Electron process not found after relaunch'
}

$restoreState = [pscustomobject]@{
  pid = $restored.Id
  sameProcess = ($restored.Id -eq $electron.Id)
  mainWindowHandle = $restored.MainWindowHandle
  mainWindowTitle = $restored.MainWindowTitle
  visible = [bool][NativeMethods]::IsWindowVisible([IntPtr]$restored.MainWindowHandle)
}

$cdpReady = Test-Url -Url $debugUrl -TimeoutSec 5

[pscustomobject]@{
  backendHealthUrl = $backendHealthUrl
  frontendUrl = $frontendUrl
  initial = $initial
  afterClose = $closeState
  afterRelaunch = $restoreState
  cdpReady = $cdpReady
} | ConvertTo-Json -Depth 5
