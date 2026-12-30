param(
    # Ports this checkout listens on. Restart-KAIT.ps1 forwards its own -Ports here.
    [int[]]$Ports = @(17801, 3001)
)

$ErrorActionPreference = "Continue"

$root = $PSScriptRoot
$runtimeDir = Join-Path $root ".kait-runtime"
$stateFile = Join-Path $runtimeDir "start-kait-state.json"

Write-Host "==============================" -ForegroundColor Cyan
Write-Host "   KAIT AI OS - ALL STOP     " -ForegroundColor Cyan
Write-Host "==============================" -ForegroundColor Cyan
Write-Host "Project Root: $root" -ForegroundColor Gray

$targets = New-Object System.Collections.Generic.List[object]
$seenPids = New-Object "System.Collections.Generic.HashSet[int]"

function Add-Target {
    param(
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [Parameter(Mandatory = $true)][string]$Source,
        [string]$Name = ""
    )
    if ($ProcessId -le 0) { return }
    if ($ProcessId -eq $PID) { return }
    if ($seenPids.Add($ProcessId)) {
        $targets.Add([PSCustomObject]@{
            pid = $ProcessId
            source = $Source
            name = $Name
        }) | Out-Null
    }
}

function Get-ListeningPids {
    param([Parameter(Mandatory = $true)][int]$Port)
    try {
        if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
            $rows = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
            return @(
                $rows |
                Select-Object -ExpandProperty OwningProcess -Unique |
                Where-Object { $_ -and $_ -gt 0 }
            )
        }
    } catch {
        # ignore
    }
    return @()
}

function Add-TargetsFromState {
    if (-not (Test-Path $stateFile)) { return }
    try {
        $state = Get-Content -Path $stateFile -Raw | ConvertFrom-Json
        $procList = @($state.processes)
        if ($procList.Count -eq 0) { return }
        $ordered = $procList | Sort-Object started_at -Descending
        foreach ($p in $ordered) {
            Add-Target -ProcessId ([int]$p.pid) -Source "state" -Name ([string]$p.name)
        }
        if ($state.run_id) {
            Write-Host ("Loaded state file (run_id={0})" -f $state.run_id) -ForegroundColor Gray
        }
    } catch {
        Write-Host ("Failed to parse state file: {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
    }
}

function Test-KaitProcessBelongsToRoot {
    param([Parameter(Mandatory = $true)][int]$ProcessId)
    # The listener can be a grandchild whose own command line carries no path
    # (e.g. the system python child of .venv\Scripts\python.exe). Walk the parent
    # chain so a checkout's own listener is still recognized, while another
    # checkout's listener on the same port stays out of scope.
    $escapedRoot = [regex]::Escape($root)
    $currentId = $ProcessId
    for ($depth = 0; $depth -lt 8; $depth++) {
        if ($currentId -le 0) { break }
        try {
            $proc = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $currentId) -ErrorAction SilentlyContinue
        } catch {
            return $false
        }
        if (-not $proc) { break }
        $cmd = [string]$proc.CommandLine
        if ($cmd -and ($cmd -match $escapedRoot)) { return $true }
        $currentId = [int]$proc.ParentProcessId
    }
    return $false
}

function Add-TargetsFromPorts {
    foreach ($port in @($Ports)) {
        $portListenerPids = Get-ListeningPids -Port $port
        foreach ($listenerPid in $portListenerPids) {
            # A listener on a documented port may belong to another checkout on this
            # machine. Only stop processes this checkout started.
            if (-not (Test-KaitProcessBelongsToRoot -ProcessId ([int]$listenerPid))) {
                Write-Host ("Skipping port {0} listener PID {1}: not started from {2}" -f $port, $listenerPid, $root) -ForegroundColor DarkYellow
                continue
            }
            Add-Target -ProcessId ([int]$listenerPid) -Source ("port:{0}" -f $port)
        }
    }
}

function Add-TargetsFromCommandLine {
    try {
        $rootPattern = [regex]::Escape($root)
        $processes = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and $_.CommandLine -match $rootPattern
        }

        foreach ($p in $processes) {
            $cmd = [string]$p.CommandLine
            $name = [string]$p.Name
            $processPid = [int]$p.ProcessId

            $isBackend = $cmd -match "kait_os_main\.run" -or $cmd -match "kait_os_main\.app:(app|get_app)" -or $cmd -match "--port\s+17801" -or $cmd -match "uvicorn\s+kait_os_main\.app:app" -or $cmd -match "python(\.exe)?\s+main\.py"
            $isGraphWorker = $cmd -match "kait_os_main\.workers\.graph_worker\.WorkerSettings"
            $isMemoryWorker = $cmd -match "kait_os_main\.workers\.memory_worker\.WorkerSettings"
            $isFrontend = $cmd -match "kait_studio" -and $cmd -match "(npm|vite)"
            $isDesktop = $cmd -match "kait_desktop" -and $cmd -match "electron"

            if ($isBackend -or $isGraphWorker -or $isMemoryWorker -or $isFrontend -or $isDesktop) {
                Add-Target -ProcessId $processPid -Source "cmdline" -Name $name
            }
        }
    } catch {
        Write-Host ("CommandLine scan failed: {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
    }
}

function Stop-ProcessTree {
    param(
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [string]$Label = ""
    )
    try {
        $proc = Get-Process -Id $ProcessId -ErrorAction Stop
    } catch {
        return $false
    }

    $suffix = if ($Label) { " [$Label]" } else { "" }
    Write-Host ("Stopping PID {0} ({1}){2}" -f $ProcessId, $proc.ProcessName, $suffix) -ForegroundColor Yellow

    try {
        & taskkill /PID $ProcessId /T /F | Out-Null
        return $true
    } catch {
        try {
            Stop-Process -Id $ProcessId -Force -ErrorAction Stop
            return $true
        } catch {
            Write-Host ("Failed to stop PID {0}: {1}" -f $ProcessId, $_.Exception.Message) -ForegroundColor DarkYellow
            return $false
        }
    }
}

function Stop-DockerServices {
    $kaitOsDir = Join-Path $root "kait_os_main"
    if (-not (Test-Path $kaitOsDir)) { return }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { return }

    # Another checkout on this machine can own a compose project with the same
    # folder name (kait_os_main). Stop only containers this checkout started.
    $ownedIds = @()
    try {
        $ownedIds = @(& docker ps -aq --filter ("label=com.docker.compose.project.working_dir={0}" -f $kaitOsDir) 2>$null | Where-Object { $_ })
    } catch {
        $ownedIds = @()
    }
    if ($ownedIds.Count -eq 0) {
        Write-Host "No docker services owned by this checkout; docker stop skipped." -ForegroundColor DarkYellow
        return
    }

    Write-Host "Stopping docker services owned by this checkout..." -ForegroundColor Magenta
    try {
        & docker stop @ownedIds | Out-Host
    } catch {
        Write-Host ("Docker stop skipped: {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
    }
}

Add-TargetsFromState
Add-TargetsFromPorts
Add-TargetsFromCommandLine

if ($targets.Count -eq 0) {
    Write-Host "No matching KAIT process found." -ForegroundColor DarkYellow
} else {
    foreach ($target in $targets) {
        $label = if ($target.name) { "$($target.source):$($target.name)" } else { "$($target.source)" }
        Stop-ProcessTree -ProcessId ([int]$target.pid) -Label $label | Out-Null
    }
}

Stop-DockerServices

if (Test-Path $stateFile) {
    Remove-Item -Path $stateFile -Force -ErrorAction SilentlyContinue
}

Write-Host "Done." -ForegroundColor Green
