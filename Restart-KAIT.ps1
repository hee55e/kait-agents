[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = "High")]
param(
    # Stop/start 사이 대기 시간입니다. PowerShell/port release 지연을 흡수합니다.
    [int]$DelaySeconds = 2,

    # Start-KAIT.ps1로 그대로 전달합니다.
    [switch]$ReuseRunning,
    [switch]$NoHotReload,
    [switch]$UseUvicornReload,
    [switch]$EnableMobilePublic,
    [switch]$DisableMobilePublic,
    # Start-KAIT.ps1로 그대로 전달합니다. 격리 실행에서 데스크톱을 띄우지 않습니다.
    [switch]$NoDesktop,


    # 전체 재시작 전 사람이/외부 도구가 수행할 사전 정지 명령을 선택적으로 넣습니다.
    # 예: Admin Runtime Control emergency_stop_all을 호출하는 별도 커맨드가 준비되면 여기에 연결합니다.
    # 기본값은 비워두며, 이 스크립트는 백엔드 내부 process_restart를 호출하지 않습니다.
    [string]$PreQuiesceCommand = "",

    # 이 체크아웃이 실제로 쓰는 포트입니다. Stop-KAIT.ps1과 Start-KAIT.ps1에 전달됩니다.
    [int[]]$Ports = @(17801, 3001)
)

$ErrorActionPreference = "Continue"
$root = $PSScriptRoot
$runtimeDir = Join-Path $root ".kait-runtime"
$stateFile = Join-Path $runtimeDir "start-kait-state.json"
$stopScript = Join-Path $root "Stop-KAIT.ps1"
$startScript = Join-Path $root "Start-KAIT.ps1"

Write-Host "==============================" -ForegroundColor Cyan
Write-Host "   KAIT AI OS - RESTART       " -ForegroundColor Cyan
Write-Host "==============================" -ForegroundColor Cyan
Write-Host "Project Root: $root" -ForegroundColor Gray
Write-Host "State file: $stateFile" -ForegroundColor Gray
if ($WhatIfPreference) {
    Write-Host "Mode: WhatIf preview only - no process will be stopped or started." -ForegroundColor Yellow
}

function Get-ListeningPids {
    param([Parameter(Mandatory = $true)][int]$Port)
    try {
        # Use netstat instead of Get-NetTCPConnection so -WhatIf does not trigger noisy
        # module auto-import alias creation on Windows PowerShell.
        $lines = & netstat -ano -p tcp 2>$null
        return @(
            $lines |
            Where-Object { $_ -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$" } |
            ForEach-Object { [int]$Matches[1] } |
            Select-Object -Unique |
            Where-Object { $_ -and $_ -gt 0 }
        )
    } catch {
        # preview helper must not break restart
    }
    return @()
}

function Add-PreviewTarget {
    param(
        [Parameter(Mandatory = $true)]$Targets,
        [Parameter(Mandatory = $true)]$Seen,
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [Parameter(Mandatory = $true)][string]$Source,
        [string]$Name = ""
    )
    if ($ProcessId -le 0) { return }
    if ($ProcessId -eq $PID) { return }
    if ($Seen.Add($ProcessId)) {
        $Targets.Add([PSCustomObject]@{
            pid = $ProcessId
            source = $Source
            name = $Name
        }) | Out-Null
    }
}

function Get-KaitRestartPreviewTargets {
    $targets = New-Object System.Collections.Generic.List[object]
    $seen = New-Object "System.Collections.Generic.HashSet[int]"
    $previousWhatIfPreference = $WhatIfPreference
    $WhatIfPreference = $false

    try {
    if (Test-Path $stateFile) {
        try {
            $state = Get-Content -Path $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
            foreach ($p in @($state.processes)) {
                if ($p -and $p.pid) {
                    Add-PreviewTarget -Targets $targets -Seen $seen -ProcessId ([int]$p.pid) -Source "state" -Name ([string]$p.name)
                }
            }
            if ($state.run_id) {
                Write-Host ("Loaded state file run_id={0}" -f $state.run_id) -ForegroundColor Gray
            }
        } catch {
            Write-Host ("Failed to parse state file for preview: {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
        }
    }

    foreach ($port in $Ports) {
        foreach ($listenerPid in @(Get-ListeningPids -Port $port)) {
            Add-PreviewTarget -Targets $targets -Seen $seen -ProcessId ([int]$listenerPid) -Source ("port:{0}" -f $port)
        }
    }

    try {
        $rootPattern = [regex]::Escape($root)
        $processes = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and $_.CommandLine -match $rootPattern
        }

        foreach ($p in $processes) {
            $cmd = [string]$p.CommandLine
            $name = [string]$p.Name
            $processPid = [int]$p.ProcessId

            $isBackend = $cmd -match "kait_os_main\.run" -or $cmd -match "kait_os_main\.app:(app|get_app)" -or ($cmd -match "--port\s+17801")
            $isGraphWorker = $cmd -match "kait_os_main\.workers\.graph_worker\.WorkerSettings"
            $isMemoryWorker = $cmd -match "kait_os_main\.workers\.memory_worker\.WorkerSettings"
            $isFrontend = $cmd -match "kait_studio" -and $cmd -match "(npm|vite)"
            $isDesktop = $cmd -match "kait_desktop" -and $cmd -match "electron"
            $isMobilePublic = $cmd -match "Start-KAIT-Mobile(Ingress|PublicServer)\.ps1"

            if ($isBackend -or $isGraphWorker -or $isMemoryWorker -or $isFrontend -or $isDesktop -or $isMobilePublic) {
                Add-PreviewTarget -Targets $targets -Seen $seen -ProcessId $processPid -Source "cmdline" -Name $name
            }
        }
    } catch {
        Write-Host ("CommandLine preview scan failed: {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
    }

    } finally {
        $WhatIfPreference = $previousWhatIfPreference
    }

    foreach ($target in $targets) {
        Write-Output $target
    }
}

function Show-RestartPreview {
    Write-Host ""
    Write-Host "[Preview] Candidate KAIT processes/listeners that Stop-KAIT.ps1 is expected to handle:" -ForegroundColor Yellow
    $targets = @(Get-KaitRestartPreviewTargets)
    if ($targets.Count -eq 0) {
        Write-Host "  No matching KAIT process found by preview scan." -ForegroundColor DarkYellow
    } else {
        $targets | Sort-Object source, pid | Format-Table -AutoSize | Out-Host
    }

    $startArgs = @()
    if ($ReuseRunning) { $startArgs += "-ReuseRunning" }
    if ($NoHotReload) { $startArgs += "-NoHotReload" }
    if ($UseUvicornReload) { $startArgs += "-UseUvicornReload" }
    if ($EnableMobilePublic) { $startArgs += "-EnableMobilePublic" }
    if ($DisableMobilePublic) { $startArgs += "-DisableMobilePublic" }
    if ($NoDesktop) { $startArgs += "-NoDesktop" }
    if ($Ports -and $Ports.Count -eq 2 -and ($Ports[0] -ne 17801 -or $Ports[1] -ne 3001)) {
        $startArgs += "-BackendPort $([int]$Ports[0]) -FrontendPort $([int]$Ports[1])"
    }

    Write-Host "[Preview] Stop command : & '$stopScript'" -ForegroundColor Gray
    if ($startArgs.Count -gt 0) {
        Write-Host ("[Preview] Start command: & '{0}' {1}" -f $startScript, ($startArgs -join " ")) -ForegroundColor Gray
    } else {
        Write-Host "[Preview] Start command: & '$startScript'" -ForegroundColor Gray
    }

    if ($PreQuiesceCommand) {
        Write-Host "[Preview] Pre-quiesce command will run before Stop-KAIT.ps1." -ForegroundColor Gray
    } else {
        Write-Host "[Preview] Pre-quiesce command: none. Admin Runtime Control remains a separate safe prepare/intent path." -ForegroundColor Gray
    }
}

function Invoke-PreQuiesceCommand {
    if (-not $PreQuiesceCommand) { return }
    Write-Host "Running pre-quiesce command..." -ForegroundColor Yellow
    $ErrorActionPreference = "Stop"
    $global:LASTEXITCODE = 0
    # Invoke-Expression may emit a function error outside its redirected stream.
    $prepareErrors = @()
    Invoke-Expression $PreQuiesceCommand -ErrorVariable prepareErrors | Out-Host
    $prepareCallSucceeded = $?
    $prepareExitCode = [int]$LASTEXITCODE
    if (@($prepareErrors).Count -gt 0 -or -not $prepareCallSucceeded -or $prepareExitCode -ne 0) {
        throw ("Pre-quiesce command failed (success={0}, exit_code={1})." -f $prepareCallSucceeded, $prepareExitCode)
    }
}

function Invoke-KaitFullRestart {
    if (-not (Test-Path $stopScript)) {
        throw "Stop script not found: $stopScript"
    }
    if (-not (Test-Path $startScript)) {
        throw "Start script not found: $startScript"
    }

    $startParameters = @{}
    if ($ReuseRunning) { $startParameters["ReuseRunning"] = $true }
    if ($NoHotReload) { $startParameters["NoHotReload"] = $true }
    if ($UseUvicornReload) { $startParameters["UseUvicornReload"] = $true }
    if ($EnableMobilePublic) { $startParameters["EnableMobilePublic"] = $true }
    if ($DisableMobilePublic) { $startParameters["DisableMobilePublic"] = $true }
    if ($NoDesktop) { $startParameters["NoDesktop"] = $true }
    $customPorts = ($Ports -and $Ports.Count -eq 2 -and ($Ports[0] -ne 17801 -or $Ports[1] -ne 3001))
    if ($customPorts) {
        $startParameters["BackendPort"] = [int]$Ports[0]
        $startParameters["FrontendPort"] = [int]$Ports[1]
    }

    Invoke-PreQuiesceCommand

    $stopParameters = @{}
    if ($customPorts) {
        $stopParameters["Ports"] = @([int]$Ports[0], [int]$Ports[1])
    }

    Write-Host "Stopping current KAIT environment via Stop-KAIT.ps1..." -ForegroundColor Yellow
    $global:LASTEXITCODE = 0
    # Stop has its own Continue preference: a reported error must still abort restart.
    & $stopScript @stopParameters 2>&1 | ForEach-Object {
        if ($_ -is [System.Management.Automation.ErrorRecord]) { throw $_ }
        Write-Output $_
    }
    $stopCallSucceeded = $?
    $stopExitCode = [int]$LASTEXITCODE
    if (-not $stopCallSucceeded -or $stopExitCode -ne 0) {
        throw ("Stop-KAIT.ps1 failed (success={0}, exit_code={1})." -f $stopCallSucceeded, $stopExitCode)
    }

    if ($DelaySeconds -gt 0) {
        Write-Host ("Waiting {0}s before start..." -f $DelaySeconds) -ForegroundColor Gray
        Start-Sleep -Seconds $DelaySeconds
    }

    Write-Host "Starting KAIT environment via Start-KAIT.ps1..." -ForegroundColor Green
    $global:LASTEXITCODE = 0
    & $startScript @startParameters
    $startCallSucceeded = $?
    $startExitCode = [int]$global:LASTEXITCODE
    if (-not $startCallSucceeded -or $startExitCode -ne 0) {
        throw ("Start-KAIT.ps1 failed (success={0}, exit_code={1})." -f $startCallSucceeded, $startExitCode)
    }
}

Show-RestartPreview

if ($WhatIfPreference) {
    Write-Host "WhatIf complete. No stop/start action was executed." -ForegroundColor Yellow
    return
}

if ($PSCmdlet.ShouldProcess($root, "Stop-KAIT.ps1 then Start-KAIT.ps1")) {
    Invoke-KaitFullRestart
} else {
    Write-Host "Restart cancelled by ShouldProcess confirmation." -ForegroundColor DarkYellow
}
