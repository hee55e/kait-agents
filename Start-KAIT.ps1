param(
    # Development preserves the current visible-debug stack. Production uses
    # prebuilt Studio/Desktop assets, disables watchers, and stages worker boot.
    [ValidateSet("Development", "Production")][string]$LaunchProfile = "Development",
    # 기본값(false): 디버깅 편의를 위해 기존 실행 프로세스를 재시작하여
    # 가시적인 PowerShell 창으로 다시 띄웁니다.
    [switch]$ReuseRunning,
    # 기본값(false): 핫리로드를 강제로 끕니다.
    [switch]$NoHotReload,
    # 기본값(false): 실브라우저 스트리밍 E2E clock 진단을 명시 opt-in으로 켭니다.
    [switch]$StreamingE2EDiagnostics,
    # 기본값(false): Windows 안정성을 위해 Uvicorn --reload는 명시 opt-in만 허용합니다.
    # 사용 시 subprocess 재기동 경로(WinError 10038 등)가 발생할 수 있으니 필요할 때만 켭니다.
    [switch]$UseUvicornReload,
    # 모바일 공개 접속(supervisor + tunnel) 강제 활성화
    [switch]$EnableMobilePublic,
    # 모바일 공개 접속(supervisor + tunnel) 강제 비활성화
    [switch]$DisableMobilePublic,
    # 기본값(false): DB 포트가 비어 있어도 Docker PostgreSQL을 암묵적으로 만들지 않습니다.
    # 격리된 개발 DB를 의도적으로 만들 때만 명시적으로 opt-in합니다.
    [switch]$AllowDockerPostgresFallback,
    # 기본값(false): PostgreSQL/Redis/Docker 없이 로컬 단일 프로세스(client_local, SQLite,
    # in-process 실행)로 기동합니다. 데이터베이스가 전혀 구성되지 않은 새 체크아웃에서는
    # 자동으로 이 모드가 선택됩니다(README 사전 요구사항: Python 3.11+, Node 22, Git).
    [switch]$LocalOnly,
    # 로컬 포트 충돌을 피하기 위한 override입니다. 기본값은 문서화된 17801/3001입니다.
    [ValidateRange(1024, 65535)][int]$BackendPort = 17801,
    [ValidateRange(1024, 65535)][int]$FrontendPort = 3001,
    # Electron을 띄우지 않고 백엔드/Studio만 기동합니다(헤드리스·CI·격리 검증).
    [switch]$NoDesktop,
    # Default (false): install only runtime dependencies (pip install -e .).
    # Developer tooling (pytest, black, mypy, ...) is installed only when the
    # contributor explicitly asks for it, so a first run stays fast and small.
    [switch]$IncludeDevDependencies,
    # Automatic (Delayed Start) services may need a few minutes after Windows boot.
    # A normal developer launch waits for SCM instead of requiring elevation.
    [ValidateRange(10, 600)][int]$PostgresAutoStartWaitSeconds = 240,
    # Windows native에서는 Uvicorn 서버 프로세스는 1개로 유지하고 ARQ worker 수로 실행 병렬성을 확장합니다.
    [ValidateRange(1, 16)][int]$GraphWorkerCount = 2,
    [ValidateRange(1, 10000)][int]$GraphWorkerMaxJobs = 24,
    # Memory projection은 기본 활성입니다. 0으로 두면 backend/graph에도 MEMORY_ENABLED=false가 전달되어
    # .env의 MEMORY_ENABLED=true를 덮어쓰고 semantic 검색이 조용히 꺼집니다.
    [ValidateRange(0, 16)][int]$MemoryWorkerCount = 1,
    [ValidateRange(1, 10000)][int]$MemoryWorkerMaxJobs = 4,
    [ValidateRange(1, 365)][int]$TraceRetentionDays = 14,
    [ValidateRange(128, 1048576)][int]$TraceRetentionMaxMB = 2048,
    [ValidateRange(1, 1048576)][int]$TraceMaxFileMB = 256,
    [ValidateRange(0, 10000)][int]$StartupStaggerMs = 750,
    # Resume the one dispatched-but-never-completed successor cohort recorded in
    # the durable managed-restart owner. The envelope and the launch topology are
    # read from the DB row, never from filesystem projections, so an ordinary
    # refusal ("active managed-restart operation") has a contract-preserving exit.
    [switch]$ResumeManagedRestart,
    # Managed-restart v2 is an all-or-none successor launcher envelope.
    [string]$ManagedRestartOperationId = "",
    [long]$ManagedRestartAdmissionGeneration = 0,
    [string]$ManagedRestartDispatchId = "",
    [string]$ManagedRestartDispatchBindingDigest = "",
    [string]$ManagedRestartChallenge = "",
    [string]$ManagedRestartPredecessorLauncherCohortGeneration = "",
    [string]$ManagedRestartSuccessorLauncherCohortGeneration = "",
    [string]$ManagedRestartRequirementDigest = "",
    [string]$ManagedRestartExpectedSchemaRevision = "",
    [string]$ManagedRestartLauncherRunId = "",
    [string]$ManagedRestartTopologyJson = ""
)

$ErrorActionPreference = "Continue"
$managedRestartTopologyTransportName = "KAIT_MANAGED_RESTART_TOPOLOGY_JSON_ARG"
$managedRestartTopologyTransport = [Environment]::GetEnvironmentVariable(
    $managedRestartTopologyTransportName,
    [EnvironmentVariableTarget]::Process
)
if (
    [string]::IsNullOrWhiteSpace($ManagedRestartTopologyJson) -and
    -not [string]::IsNullOrWhiteSpace($managedRestartTopologyTransport)
) {
    $ManagedRestartTopologyJson = $managedRestartTopologyTransport
}
# This variable is only an argv-safe supervisor-to-launcher transport. The
# validated durable runtime variable is populated later from the exact envelope.
[Environment]::SetEnvironmentVariable(
    $managedRestartTopologyTransportName,
    $null,
    [EnvironmentVariableTarget]::Process
)

# Resolve the backend interpreter from the locations a checkout can legitimately
# have. README documents a root `.venv`; older setups keep the venv inside
# `kait_os_main\venv`. A fresh clone that followed the README previously died with
# "Backend venv Python not found" and exit 1 because only the in-package path was
# accepted. Returns $null when no candidate exists so callers can report it.
function Resolve-KaitBackendPython {
    param([string]$Root = $PSScriptRoot)
    $candidates = @(
        (Join-Path $Root "kait_os_main\venv\Scripts\python.exe")
        (Join-Path $Root ".venv\Scripts\python.exe")
        (Join-Path $Root "venv\Scripts\python.exe")
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Get-KaitManagedRestartResumeEnvelope {
    $resumePython = Resolve-KaitBackendPython
    if (-not $resumePython) {
        throw "-ResumeManagedRestart cannot read durable managed-restart authority because backend Python is missing."
    }
    $stdoutPath = [System.IO.Path]::GetTempFileName()
    $stderrPath = [System.IO.Path]::GetTempFileName()
    Push-Location $PSScriptRoot
    try {
        & $resumePython -m kait_os_main.scripts.managed_restart_runtime resume-envelope 1> $stdoutPath 2> $stderrPath
        $exitCode = [int]$LASTEXITCODE
        $stdout = [System.IO.File]::ReadAllText($stdoutPath)
        $stderr = [System.IO.File]::ReadAllText($stderrPath)
    } finally {
        Pop-Location
        Remove-Item -LiteralPath $stdoutPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $stderrPath -Force -ErrorAction SilentlyContinue
    }
    if ($exitCode -ne 0) {
        $detail = if ([string]::IsNullOrWhiteSpace($stderr)) { $stdout.Trim() } else { $stderr.Trim() }
        throw ("-ResumeManagedRestart refused because the durable owner has no resumable successor cohort: {0}" -f $detail)
    }
    try {
        $result = $stdout.Trim() | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "-ResumeManagedRestart refused because durable managed-restart authority returned invalid JSON."
    }
    if ($null -eq $result -or $result.ok -ne $true -or $result.resumable -ne $true -or $null -eq $result.envelope) {
        throw "-ResumeManagedRestart refused because a resumable successor envelope was not affirmatively granted."
    }
    return $result
}

$managedRestartResumeMode = [bool]$ResumeManagedRestart
$managedRestartResumeStatus = ""
if ($managedRestartResumeMode) {
    $explicitEnvelopeProvided = (
        -not [string]::IsNullOrWhiteSpace($ManagedRestartOperationId) -or
        $ManagedRestartAdmissionGeneration -gt 0 -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartDispatchId) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartDispatchBindingDigest) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartChallenge) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartPredecessorLauncherCohortGeneration) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartSuccessorLauncherCohortGeneration) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartRequirementDigest) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartExpectedSchemaRevision) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartLauncherRunId) -or
        -not [string]::IsNullOrWhiteSpace($ManagedRestartTopologyJson)
    )
    if ($explicitEnvelopeProvided) {
        throw "-ResumeManagedRestart derives the successor envelope from durable DB authority. Do not pass explicit Managed-restart v2 parameters with it."
    }
    if ($ReuseRunning) {
        throw "-ResumeManagedRestart rejects -ReuseRunning. A successor cohort must be newly launched."
    }
    $resumeGrant = Get-KaitManagedRestartResumeEnvelope
    $resumeEnvelope = $resumeGrant.envelope
    $managedRestartResumeStatus = [string]$resumeGrant.status
    $ManagedRestartOperationId = [string]$resumeEnvelope.operation_id
    $ManagedRestartAdmissionGeneration = [long]$resumeEnvelope.admission_generation
    $ManagedRestartDispatchId = [string]$resumeEnvelope.dispatch_id
    $ManagedRestartDispatchBindingDigest = [string]$resumeEnvelope.dispatch_binding_digest
    $ManagedRestartChallenge = [string]$resumeEnvelope.challenge
    $ManagedRestartPredecessorLauncherCohortGeneration = [string]$resumeEnvelope.predecessor_launcher_cohort_generation
    $ManagedRestartSuccessorLauncherCohortGeneration = [string]$resumeEnvelope.successor_launcher_cohort_generation
    $ManagedRestartRequirementDigest = [string]$resumeEnvelope.requirement_digest
    $ManagedRestartExpectedSchemaRevision = [string]$resumeEnvelope.expected_schema_revision
    $ManagedRestartLauncherRunId = [string]$resumeEnvelope.launcher_run_id
    $ManagedRestartTopologyJson = $resumeEnvelope.topology | ConvertTo-Json -Compress -Depth 10
    # The durable launch topology is the launch contract; launcher parameters follow it.
    $LaunchProfile = [string]$resumeEnvelope.topology.launch_profile
    $GraphWorkerCount = [int]$resumeEnvelope.topology.graph_worker.count
    $GraphWorkerMaxJobs = [int]$resumeEnvelope.topology.graph_worker.max_jobs
    $MemoryWorkerCount = [int]$resumeEnvelope.topology.memory_worker.count
    $MemoryWorkerMaxJobs = [int]$resumeEnvelope.topology.memory_worker.max_jobs
}
$productionProfileEnabled = $LaunchProfile -eq "Production"
$runtimeHotReloadEnabled = (-not $productionProfileEnabled) -and (-not $NoHotReload)
$memoryRuntimeEnabled = $MemoryWorkerCount -gt 0
$launcherProcessGeneration = [guid]::NewGuid().ToString()

$managedEnvelopeFieldNames = @(
    "ManagedRestartOperationId",
    "ManagedRestartAdmissionGeneration",
    "ManagedRestartDispatchId",
    "ManagedRestartDispatchBindingDigest",
    "ManagedRestartChallenge",
    "ManagedRestartPredecessorLauncherCohortGeneration",
    "ManagedRestartSuccessorLauncherCohortGeneration",
    "ManagedRestartRequirementDigest",
    "ManagedRestartExpectedSchemaRevision",
    "ManagedRestartLauncherRunId",
    "ManagedRestartTopologyJson"
)
$managedEnvelopeProvided = @(
    -not [string]::IsNullOrWhiteSpace($ManagedRestartOperationId)
    $ManagedRestartAdmissionGeneration -gt 0
    -not [string]::IsNullOrWhiteSpace($ManagedRestartDispatchId)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartDispatchBindingDigest)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartChallenge)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartPredecessorLauncherCohortGeneration)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartSuccessorLauncherCohortGeneration)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartRequirementDigest)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartExpectedSchemaRevision)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartLauncherRunId)
    -not [string]::IsNullOrWhiteSpace($ManagedRestartTopologyJson)
)
$managedEnvelopeProvidedCount = @($managedEnvelopeProvided | Where-Object { $_ }).Count
$managedRestartEnabled = $managedEnvelopeProvidedCount -eq $managedEnvelopeFieldNames.Count
if ($managedEnvelopeProvidedCount -gt 0 -and -not $managedRestartEnabled) {
    throw ("Managed-restart v2 envelope is partial or conflicting. Required fields: {0}." -f ($managedEnvelopeFieldNames -join ", "))
}
if ($managedRestartEnabled -and $ReuseRunning) {
    throw "Managed-restart v2 rejects -ReuseRunning. A successor cohort must be newly launched."
}

$uvicornReloadEnabled = $runtimeHotReloadEnabled -and $UseUvicornReload
$effectiveStartupStaggerMs = if ($productionProfileEnabled) { $StartupStaggerMs } else { 0 }
$workerPriorityClass = if ($productionProfileEnabled) { "BelowNormal" } else { "Normal" }
$root = $PSScriptRoot
$launchMutexHasher = [System.Security.Cryptography.SHA256]::Create()
try {
    $launchMutexBytes = $launchMutexHasher.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($root.ToLowerInvariant()))
} finally {
    $launchMutexHasher.Dispose()
}
$launchMutexKey = (($launchMutexBytes | ForEach-Object { $_.ToString("x2") }) -join "").Substring(0, 16)
$launchMutex = New-Object System.Threading.Mutex($false, ("Local\KAIT_Start_{0}" -f $launchMutexKey))
$launchMutexAcquired = $false
try {
    $launchMutexAcquired = $launchMutex.WaitOne(0)
} catch [System.Threading.AbandonedMutexException] {
    $launchMutexAcquired = $true
}
if (-not $launchMutexAcquired) {
    Write-Host "Another Start-KAIT launcher is already active for this project. Wait for it to finish instead of starting a duplicate stack." -ForegroundColor Red
    $launchMutex.Dispose()
    exit 2
}
$backendUrl = "http://127.0.0.1:$BackendPort"
$frontendUrl = if ($productionProfileEnabled) { $backendUrl } else { "http://127.0.0.1:$FrontendPort" }
$frontendDir = Join-Path $root "kait_studio"
$frontendLauncher = Join-Path $root "kait_studio\node_modules\.bin\vite.cmd"
$frontendManifest = Join-Path $root "kait_studio\node_modules\vite\package.json"
$frontendBuildIndex = Join-Path $root "kait_studio\dist\index.html"
$desktopDir = Join-Path $root "kait_desktop"
$desktopLauncher = Join-Path $desktopDir "node_modules\.bin\electron.cmd"
$desktopCompiledMain = Join-Path $desktopDir "dist-app\main.js"
$backendPython = Resolve-KaitBackendPython -Root $root
if (-not $backendPython) {
    # Keep a concrete path so downstream diagnostics name the documented location
    # instead of an empty string.
    $backendPython = Join-Path $root ".venv\Scripts\python.exe"
}
$runtimeDir = Join-Path $root ".kait-runtime"
$recoveryPostgresLockFile = Join-Path $runtimeDir "recovery-postgres-lock.json"
$pythonBytecodeCache = Join-Path $runtimeDir "generated\python-bytecode"
$logsDir = Join-Path $runtimeDir "logs"
$engineProblemTraceLatestFile = Join-Path $logsDir "engine-problems.latest.jsonl"
$engineProblemTraceLevel = "WARNING"
$stateFile = Join-Path $runtimeDir "start-kait-state.json"

$expectedShutdownMarkerDir = Join-Path $runtimeDir "expected-shutdown"
$mobileConfigFile = Join-Path $runtimeDir "mobile-public-config.json"
$mobileStateFile = Join-Path $runtimeDir "mobile-public-state.json"
$mobileSupervisorLog = Join-Path $runtimeDir "mobile-public-supervisor.log"
$mobileIngressScript = Join-Path $root "scripts\Start-KAIT-MobileIngress.ps1"
$mobilePublicServerScript = Join-Path $root "scripts\Start-KAIT-MobilePublicServer.ps1"
$mobilePublicServerLog = Join-Path $runtimeDir "mobile-public-server.log"
$adminRestartScript = Join-Path $root "scripts\Request-KAIT-Restart.ps1"
$adminRestartReceiptDir = Join-Path $runtimeDir "admin-restart\receipts"
$adminRestartStateFile = Join-Path $root "kait_os_main\terminal\restart_operations.json"
$adminRestartDispatchLockFile = Join-Path $root "kait_os_main\terminal\restart_dispatch.lock"
$adminRestartDispatchLockTtlSeconds = 900
$runIdOverride = [string]$env:KAIT_START_RUN_ID_OVERRIDE
$runId = if ($managedRestartEnabled) {
    $ManagedRestartLauncherRunId
} elseif ($runIdOverride -match '^[A-Za-z0-9._-]{1,160}$') {
    $runIdOverride
} else {
    [DateTimeOffset]::UtcNow.ToUnixTimeSeconds().ToString()
}
$launcherGeneration = if ($managedRestartEnabled) {
    $ManagedRestartSuccessorLauncherCohortGeneration
} else {
    ([Guid]::NewGuid()).ToString("D")
}
$processLauncherRoot = Join-Path $runtimeDir "generated\process-launchers"
$engineProblemTraceRunFile = Join-Path $logsDir ("engine-problems-{0}.jsonl" -f $runId)
$engineProblemTraceLatestPathFile = Join-Path $logsDir "engine-problems.latest.path"
$engineObservabilityTraceRunFile = Join-Path $logsDir ("engine-observability-{0}.jsonl" -f $runId)
$engineObservabilityTraceLatestPathFile = Join-Path $logsDir "engine-observability.latest.path"
$launchedProcesses = New-Object System.Collections.Generic.List[object]

$managedRestartPredecessorState = $null
# Resume may not be able to prove the predecessor cohort from the launcher state
# file (an earlier refused launch may have rewritten it). Termination then runs
# without expected-shutdown markers instead of failing the recovery.
$managedRestartPredecessorProofRelaxed = $false
# The launcher state file describes the cohort that owns the process slots. A
# launch refused before admission never owned them and must not rewrite it.
$launchStateOwnershipClaimed = $false

New-Item -ItemType Directory -Force -Path $runtimeDir | Out-Null
New-Item -ItemType Directory -Force -Path $pythonBytecodeCache | Out-Null
New-Item -ItemType Directory -Force -Path $logsDir | Out-Null

Write-Host "==============================" -ForegroundColor Cyan
Write-Host "   KAIT AI OS - ALL START    " -ForegroundColor Cyan
Write-Host "==============================" -ForegroundColor Cyan
Write-Host "Project Root: $root" -ForegroundColor Gray
Write-Host "Run ID: $runId" -ForegroundColor Gray
Write-Host "Launch profile: $LaunchProfile" -ForegroundColor Gray

Write-Host ("Launcher generation: {0}" -f $launcherGeneration) -ForegroundColor Gray
if ($managedRestartEnabled) {
    Write-Host ("Managed restart v2: operation={0}, admission_generation={1}, dispatch={2}" -f $ManagedRestartOperationId, $ManagedRestartAdmissionGeneration, $ManagedRestartDispatchId) -ForegroundColor Cyan
}
if ($managedRestartResumeMode) {
    Write-Host ("Managed restart v2 resume: relaunching the successor cohort of durable status '{0}' from DB authority" -f $managedRestartResumeStatus) -ForegroundColor Cyan
}
Write-Host "Engine problem trace: $engineProblemTraceLatestFile" -ForegroundColor Gray
Write-Host "Engine observability trace: $engineObservabilityTraceRunFile" -ForegroundColor Gray
Write-Host ("PostgreSQL fallback: {0}" -f $(if ($AllowDockerPostgresFallback) { "explicitly enabled" } else { "fail-closed (native endpoint required)" })) -ForegroundColor Cyan
Write-Host ("Memory projection: {0}" -f $(if ($memoryRuntimeEnabled) { "enabled" } else { "disabled (worker count 0)" })) -ForegroundColor Cyan

if ($ReuseRunning) {
    Write-Host "Mode: ReuseRunning (reuse existing processes)" -ForegroundColor DarkYellow
} else {
    Write-Host "Mode: RestartForVisibleDebug (restart KAIT processes for visible debug terminals)" -ForegroundColor Yellow
}
if ($StreamingE2EDiagnostics) {
    Write-Host "StreamingE2EDiagnostics: Enabled (backend llm_token timestamps + Studio recorder auto-start)" -ForegroundColor Green
} else {
    Write-Host "StreamingE2EDiagnostics: Disabled (default runtime behavior)" -ForegroundColor DarkYellow
}
if ($runtimeHotReloadEnabled) {
    if ($uvicornReloadEnabled) {
        Write-Host "HotReload: Enabled (uvicorn reload + graph worker runtime watch)" -ForegroundColor Green
        Write-Host "Backend runtime watch is disabled to avoid double-reload race." -ForegroundColor DarkYellow
        Write-Host "Warning: Windows uvicorn --reload can be unstable. Use only when process-level restart is required." -ForegroundColor DarkYellow
    } else {
        Write-Host "HotReload: Enabled (backend runtime watch + graph worker runtime watch)" -ForegroundColor Green
    }
} else {
    Write-Host "HotReload: Disabled" -ForegroundColor DarkYellow
}
Write-Host ("Scaling: Backend WORKERS=1 / WEB_CONCURRENCY=1; GraphWorkers={0} x max_jobs={1}; MemoryWorkers={2} x max_jobs={3}" -f $GraphWorkerCount, $GraphWorkerMaxJobs, $MemoryWorkerCount, $MemoryWorkerMaxJobs) -ForegroundColor Cyan
Write-Host "Scaling policy: Windows native keeps Uvicorn single-process; execution concurrency is ARQ worker/job concurrency." -ForegroundColor DarkCyan
if ($productionProfileEnabled) {
    Write-Host ("Production governor: prebuilt UI, minimal startup mode, worker priority={0}, launch stagger={1}ms" -f $workerPriorityClass, $effectiveStartupStaggerMs) -ForegroundColor Cyan
}

function Escape-SingleQuoted {
    param([Parameter(Mandatory = $true)][string]$Value)
    return $Value -replace "'", "''"
}

function Quote-ProcessArgument {
    param([Parameter(Mandatory = $true)][string]$Value)
    return '"' + ($Value -replace '"', '\"') + '"'
}


function Assert-KaitManagedUuid {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse($Value, [ref]$parsed) -or $parsed -eq [Guid]::Empty) {
        throw ("Managed-restart v2 {0} must be a non-empty UUID." -f $Name)
    }
    return $parsed.ToString("D")
}

function Assert-KaitManagedSafeId {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    if ($Value -notmatch '^[A-Za-z0-9._:-]{1,200}$') {
        throw ("Managed-restart v2 {0} has an unsafe format." -f $Name)
    }
    return $Value
}

function Assert-KaitManagedDigest {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    $normalized = $Value.Trim().ToLowerInvariant()
    if ($normalized -notmatch '^[0-9a-f]{64}$') {
        throw ("Managed-restart v2 {0} must be a lowercase SHA-256 digest." -f $Name)
    }
    return $normalized
}

function ConvertFrom-KaitManagedJsonObject {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    try {
        $parsed = $Value | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw ("Managed-restart v2 {0} is not valid JSON: {1}" -f $Name, $_.Exception.Message)
    }
    if ($null -eq $parsed -or -not ($parsed -is [PSCustomObject])) {
        throw ("Managed-restart v2 {0} must be a JSON object." -f $Name)
    }
    return $parsed
}


function Assert-KaitManagedTopologyMatchesParameters {
    param([Parameter(Mandatory = $true)]$Topology)
    $graph = $Topology.PSObject.Properties["graph_worker"].Value
    $memory = $Topology.PSObject.Properties["memory_worker"].Value
    if ($null -eq $graph -or -not ($graph -is [PSCustomObject]) -or $null -eq $memory -or -not ($memory -is [PSCustomObject])) {
        throw "Managed-restart v2 topology must contain graph_worker and memory_worker objects."
    }
    $expected = [ordered]@{
        launch_profile = $LaunchProfile
        graph_worker_count = $GraphWorkerCount
        graph_worker_max_jobs = $GraphWorkerMaxJobs
        memory_worker_count = $MemoryWorkerCount
        memory_worker_max_jobs = $MemoryWorkerMaxJobs
    }
    $observed = [ordered]@{
        launch_profile = $Topology.PSObject.Properties["launch_profile"].Value
        graph_worker_count = $graph.PSObject.Properties["count"].Value
        graph_worker_max_jobs = $graph.PSObject.Properties["max_jobs"].Value
        memory_worker_count = $memory.PSObject.Properties["count"].Value
        memory_worker_max_jobs = $memory.PSObject.Properties["max_jobs"].Value
    }
    foreach ($entry in $expected.GetEnumerator()) {
        if ([string]$observed[$entry.Key] -cne [string]$entry.Value) {
            throw ("Managed-restart v2 topology conflicts with launcher parameter {0}." -f $entry.Key)
        }
    }
    $expectedComponents = @("backend", "launcher")
    $expectedComponents += @(1..$GraphWorkerCount | ForEach-Object { "graph_worker:{0}" -f $_ })
    if ($MemoryWorkerCount -gt 0) {
        $expectedComponents += @(1..$MemoryWorkerCount | ForEach-Object { "memory_worker:{0}" -f $_ })
    }
    $expectedComponents = @($expectedComponents | Sort-Object)
    $observedComponents = @($Topology.PSObject.Properties["required_components"].Value | ForEach-Object { [string]$_ } | Sort-Object)
    if (($observedComponents -join "`n") -cne ($expectedComponents -join "`n")) {
        throw "Managed-restart v2 topology required_components conflict with launcher parameters."
    }
}

function Set-KaitManagedRestartRuntimeEnvironment {
    if (-not $managedRestartEnabled) {
        throw "Managed-restart runtime environment requires a complete v2 envelope."
    }
    $env:KAIT_MANAGED_RESTART_OPERATION_ID = $ManagedRestartOperationId
    $env:KAIT_MANAGED_RESTART_ADMISSION_GENERATION = [string]$ManagedRestartAdmissionGeneration
    $env:KAIT_MANAGED_RESTART_DISPATCH_ID = $ManagedRestartDispatchId
    $env:KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST = $ManagedRestartDispatchBindingDigest
    $env:KAIT_MANAGED_RESTART_CHALLENGE = $ManagedRestartChallenge
    $env:KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION = $ManagedRestartPredecessorLauncherCohortGeneration
    $env:KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION = $ManagedRestartSuccessorLauncherCohortGeneration
    $env:KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST = $ManagedRestartRequirementDigest
    $env:KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION = $ManagedRestartExpectedSchemaRevision
    $env:KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID = $ManagedRestartLauncherRunId
    $env:KAIT_MANAGED_RESTART_TOPOLOGY_JSON = $ManagedRestartTopologyJson
}

function Invoke-KaitManagedRestartRuntime {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("verify-operation", "verify-component", "record-component", "complete")][string]$Subcommand,
        [string]$Component = "",
        [string]$ActualProcessGeneration = "",
        [int]$ProcessId = 0
    )
    if (-not $managedRestartEnabled) {
        throw "Managed-restart runtime CLI may only be invoked for a complete v2 envelope."
    }
    Set-KaitManagedRestartRuntimeEnvironment
    $arguments = @("-m", "kait_os_main.scripts.managed_restart_runtime", $Subcommand)
    if (-not [string]::IsNullOrWhiteSpace($Component)) {
        $arguments += @("--component", $Component)
    }
    if (-not [string]::IsNullOrWhiteSpace($ActualProcessGeneration)) {
        $arguments += @("--actual-process-generation", $ActualProcessGeneration)
    }
    if ($ProcessId -gt 0) {
        $arguments += @("--pid", [string]$ProcessId)
    }
    $stdoutPath = [System.IO.Path]::GetTempFileName()
    $stderrPath = [System.IO.Path]::GetTempFileName()
    try {
        & $backendPython @arguments 1> $stdoutPath 2> $stderrPath
        $exitCode = [int]$LASTEXITCODE
        $stdout = [System.IO.File]::ReadAllText($stdoutPath)
        $stderr = [System.IO.File]::ReadAllText($stderrPath)
    } finally {
        Remove-Item -LiteralPath $stdoutPath -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $stderrPath -Force -ErrorAction SilentlyContinue
    }
    if ($exitCode -ne 0) {
        $detail = if ([string]::IsNullOrWhiteSpace($stderr)) { $stdout.Trim() } else { $stderr.Trim() }
        throw ("Managed-restart runtime {0} failed closed with exit code {1}: {2}" -f $Subcommand, $exitCode, $detail)
    }
    $text = $stdout.Trim()
    try {
        $result = $text | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw ("Managed-restart runtime {0} returned invalid JSON." -f $Subcommand)
    }
    if ($null -eq $result -or $result.ok -ne $true) {
        throw ("Managed-restart runtime {0} did not return ok=true." -f $Subcommand)
    }
    return $result
}

function Assert-KaitOrdinaryStartAdmission {
    if ($managedRestartEnabled) {
        return
    }
    if (-not (Test-Path -LiteralPath $backendPython)) {
        throw "Ordinary Start-KAIT admission cannot verify durable managed-restart authority because backend Python is missing."
    }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo.FileName = $backendPython
    $process.StartInfo.Arguments = "-m kait_os_main.scripts.managed_restart_runtime ordinary-start-admission"
    $process.StartInfo.UseShellExecute = $false
    $process.StartInfo.CreateNoWindow = $true
    $process.StartInfo.RedirectStandardOutput = $true
    $process.StartInfo.RedirectStandardError = $true
    try {
        [void]$process.Start()
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $process.WaitForExit()
        $exitCode = $process.ExitCode
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
    } finally {
        $process.Dispose()
    }
    if ($exitCode -ne 0) {
        $detail = if (-not [string]::IsNullOrWhiteSpace($stdout)) { $stdout.Trim() } else { $stderr.Trim() }
        throw ("Ordinary Start-KAIT refused because an active managed-restart operation exists or durable DB authority is ambiguous: {0}`nUse .\Start-KAIT.ps1 -ResumeManagedRestart only for an awaiting_successor operation or verification_required explicitly marked as post-launcher completion-unverified. Other verification_required states, including precommit timeout, are not resumable; keep the fence and use the Admin Runtime Control pre-dispatch recovery, which must prove the operation was never dispatched before releasing it." -f $detail)
    }
    try {
        $result = $stdout.Trim() | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "Ordinary Start-KAIT refused because durable managed-restart admission returned invalid JSON."
    }
    if ($null -eq $result -or $result.ok -ne $true -or $result.admitted -ne $true) {
        throw "Ordinary Start-KAIT refused because durable managed-restart admission was not affirmatively granted."
    }
}


function Wait-KaitManagedRestartComponents {
    param(
        [Parameter(Mandatory = $true)][string[]]$Components,
        [ValidateRange(1, 300)][int]$TimeoutSec = 180,
        [ValidateRange(25, 5000)][int]$DelayMs = 250
    )
    foreach ($component in $Components) {
        $deadline = (Get-Date).AddSeconds($TimeoutSec)
        $lastError = "component receipt is not yet observable"
        while ((Get-Date) -lt $deadline) {
            try {
                $verification = Invoke-KaitManagedRestartRuntime -Subcommand "verify-component" -Component $component
                if ([string]$verification.operation_id -cne $ManagedRestartOperationId -or
                    [string]$verification.component -cne $component -or
                    [string]::IsNullOrWhiteSpace([string]$verification.evidence_id) -or
                    [string]::IsNullOrWhiteSpace([string]$verification.evidence_digest)) {
                    throw "component receipt returned conflicting or incomplete identity"
                }
                $lastError = $null
                break
            } catch {
                $lastError = $_.Exception.Message
                Start-Sleep -Milliseconds $DelayMs
            }
        }
        if ($null -ne $lastError) {
            throw ("Managed-restart component {0} was not durably ready before timeout: {1}" -f $component, $lastError)
        }
    }
}

if ($managedRestartEnabled) {
    $ManagedRestartOperationId = Assert-KaitManagedUuid -Name "operation_id" -Value $ManagedRestartOperationId
    $ManagedRestartDispatchId = Assert-KaitManagedUuid -Name "dispatch_id" -Value $ManagedRestartDispatchId
    $ManagedRestartPredecessorLauncherCohortGeneration = Assert-KaitManagedUuid -Name "predecessor launcher generation" -Value $ManagedRestartPredecessorLauncherCohortGeneration
    $ManagedRestartSuccessorLauncherCohortGeneration = Assert-KaitManagedUuid -Name "successor launcher generation" -Value $ManagedRestartSuccessorLauncherCohortGeneration
    $ManagedRestartDispatchBindingDigest = Assert-KaitManagedDigest -Name "dispatch_binding_digest" -Value $ManagedRestartDispatchBindingDigest
    $ManagedRestartRequirementDigest = Assert-KaitManagedDigest -Name "requirement_digest" -Value $ManagedRestartRequirementDigest
    $ManagedRestartChallenge = Assert-KaitManagedSafeId -Name "challenge" -Value $ManagedRestartChallenge
    $ManagedRestartExpectedSchemaRevision = Assert-KaitManagedSafeId -Name "expected schema revision" -Value $ManagedRestartExpectedSchemaRevision
    $ManagedRestartLauncherRunId = Assert-KaitManagedSafeId -Name "launcher_run_id" -Value $ManagedRestartLauncherRunId
    $managedRestartTopology = ConvertFrom-KaitManagedJsonObject -Name "launch topology" -Value $ManagedRestartTopologyJson
    Assert-KaitManagedTopologyMatchesParameters -Topology $managedRestartTopology

    # A raw dispatch lock token is never part of the successor launcher contract.
    Remove-Item Env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN -ErrorAction SilentlyContinue
    Set-KaitManagedRestartRuntimeEnvironment
}

function Test-KaitAdminRestartSupervisorProcess {
    param($Process)
    if (-not $Process) { return $false }
    $commandLine = [string]$Process.CommandLine
    return $commandLine -match "Request-KAIT-Restart\.ps1" -and $commandLine -match "-AdminRestartSupervisor"
}

function Get-AdminProcessRestartCommand {
    if (-not (Test-Path -LiteralPath $adminRestartScript)) {
        throw "Admin restart supervisor helper not found: $adminRestartScript"
    }

    $arguments = New-Object System.Collections.Generic.List[string]
    foreach ($token in @(
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", (Quote-ProcessArgument -Value $adminRestartScript),
        "-Root", (Quote-ProcessArgument -Value $root),
        "-StartScript", (Quote-ProcessArgument -Value $PSCommandPath),
        "-LaunchProfile", $LaunchProfile,
        "-PostgresAutoStartWaitSeconds", [string]$PostgresAutoStartWaitSeconds,
        "-GraphWorkerCount", [string]$GraphWorkerCount,
        "-GraphWorkerMaxJobs", [string]$GraphWorkerMaxJobs,
        "-MemoryWorkerCount", [string]$MemoryWorkerCount,
        "-MemoryWorkerMaxJobs", [string]$MemoryWorkerMaxJobs,
        "-TraceRetentionDays", [string]$TraceRetentionDays,
        "-TraceRetentionMaxMB", [string]$TraceRetentionMaxMB,
        "-TraceMaxFileMB", [string]$TraceMaxFileMB,
        "-StartupStaggerMs", [string]$StartupStaggerMs
    )) {
        $arguments.Add([string]$token) | Out-Null
    }

    foreach ($entry in @(
        @{ Name = "NoHotReload"; Enabled = [bool]$NoHotReload },
        @{ Name = "StreamingE2EDiagnostics"; Enabled = [bool]$StreamingE2EDiagnostics },
        @{ Name = "UseUvicornReload"; Enabled = [bool]$UseUvicornReload },
        @{ Name = "EnableMobilePublic"; Enabled = [bool]$EnableMobilePublic },
        @{ Name = "DisableMobilePublic"; Enabled = [bool]$DisableMobilePublic },
        @{ Name = "AllowDockerPostgresFallback"; Enabled = [bool]$AllowDockerPostgresFallback }
    )) {
        if ($entry.Enabled) {
            $arguments.Add(("-{0}" -f $entry.Name)) | Out-Null
        }
    }

    return ($arguments -join " ")
}

function Read-KaitEnvValue {
    param([Parameter(Mandatory = $true)][string]$Key)
    $envFiles = @(
        (Join-Path $root ".env"),
        (Join-Path $root "kait_os_main\.env")
    )
    foreach ($envFile in $envFiles) {
        if (-not (Test-Path $envFile)) { continue }
        try {
            foreach ($line in [System.IO.File]::ReadLines($envFile)) {
                $trimmed = $line.Trim()
                if (-not $trimmed -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) { continue }
                $parts = $trimmed.Split("=", 2)
                if ($parts[0].Trim() -ne $Key) { continue }
                return $parts[1].Trim().Trim('"').Trim("'")
            }
        } catch {
            continue
        }
    }
    return $null
}

function Get-KaitRuntimeDbHost {
    $value = Read-KaitEnvValue -Key "DB_HOST"
    if ([string]::IsNullOrWhiteSpace($value)) { return "127.0.0.1" }
    return $value
}

function Get-KaitRuntimeDbPort {
    $value = Read-KaitEnvValue -Key "DB_PORT"
    if ($value -match '^\d+$') { return $value }
    return "5432"
}

function Initialize-EngineProblemTrace {
    $header = [ordered]@{
        timestamp = (Get-Date).ToUniversalTime().ToString("o")
        level = "INFO"
        logger = "Start-KAIT"
        message = "Start-KAIT engine problem trace initialized"
        run_id = $runId
        root = $root
        trace_file = $engineProblemTraceLatestFile
        run_trace_file = $engineProblemTraceRunFile
        observability_trace_file = $engineObservabilityTraceRunFile
        observability_run_trace_file = $engineObservabilityTraceRunFile
    }
    $headerJson = $header | ConvertTo-Json -Compress -Depth 6
    # The legacy "latest" file is shared with any predecessor process still
    # appending to it. A transient sharing violation here is not a launch
    # failure and must not surface on stderr, where a managed-restart
    # supervisor would otherwise observe it as launcher noise.
    $latestHeaderWritten = $false
    for ($attempt = 1; $attempt -le 5 -and -not $latestHeaderWritten; $attempt++) {
        try {
            Set-Content -Path $engineProblemTraceLatestFile -Value $headerJson -Encoding UTF8 -ErrorAction Stop
            $latestHeaderWritten = $true
        } catch {
            Start-Sleep -Milliseconds (100 * $attempt)
        }
    }
    if (-not $latestHeaderWritten) {
        Write-Host ("Legacy problem trace '{0}' is busy; continuing with the run trace only." -f $engineProblemTraceLatestFile) -ForegroundColor DarkYellow
    }
    Add-Content -Path $engineProblemTraceRunFile -Value $headerJson -Encoding UTF8
    Set-Content -Path $engineProblemTraceLatestPathFile -Value $engineProblemTraceLatestFile -Encoding UTF8

    $obsHeader = [ordered]@{
        timestamp = (Get-Date).ToUniversalTime().ToString("o")
        phase = "start_kait.trace_initialized"
        status = "info"
        run_id = $runId
        process_name = "start-kait"
        pid = $PID
        root = $root
        trace_file = $engineObservabilityTraceRunFile
        run_trace_file = $engineObservabilityTraceRunFile
        message = "Start-KAIT structured execution observability trace initialized"
    }
    $obsHeaderJson = $obsHeader | ConvertTo-Json -Compress -Depth 6
    Set-Content -Path $engineObservabilityTraceRunFile -Value $obsHeaderJson -Encoding UTF8
    Set-Content -Path $engineObservabilityTraceLatestPathFile -Value $engineObservabilityTraceRunFile -Encoding UTF8
}

function Write-EngineProblemTraceRecord {
    param(
        [ValidateSet("WARNING", "ERROR", "CRITICAL", "INFO")][string]$Level = "WARNING",
        [Parameter(Mandatory = $true)][string]$Message,
        [string]$Logger = "Start-KAIT",
        [object]$Data = $null
    )

    try {
        $payload = [ordered]@{
            timestamp = (Get-Date).ToUniversalTime().ToString("o")
            level = $Level
            logger = $Logger
            message = $Message
            run_id = $runId
            process_name = "start-kait"
            pid = $PID
            root = $root
        }
        if ($null -ne $Data) {
            $payload["data"] = $Data
        }
        $json = $payload | ConvertTo-Json -Compress -Depth 8
        $failedWrites = @(
            foreach ($tracePath in @($engineProblemTraceLatestFile, $engineProblemTraceRunFile)) {
                for ($attempt = 1; $attempt -le 5; $attempt++) {
                    try {
                        Add-Content -LiteralPath $tracePath -Value $json -Encoding UTF8 -ErrorAction Stop
                        break
                    } catch {
                        if ($attempt -eq 5) {
                            "${tracePath}: $($_.Exception.Message)"
                        } else {
                            Start-Sleep -Milliseconds (100 * $attempt)
                        }
                    }
                }
            }
        )
        if ($failedWrites.Count -gt 0) {
            $fallbackPath = Join-Path $logsDir ("engine-problems-{0}.fallback-{1}.jsonl" -f $runId, $PID)
            try {
                Add-Content -LiteralPath $fallbackPath -Value $json -Encoding UTF8 -ErrorAction Stop
                Write-Host ("Problem trace append failed ({0}); record saved to {1}" -f ($failedWrites -join "; "), $fallbackPath) -ForegroundColor DarkYellow
            } catch {
                Write-Host ("Problem trace append and fallback failed ({0}; {1}): {2}" -f ($failedWrites -join "; "), $_.Exception.Message, $json) -ForegroundColor DarkYellow
            }
        }
    } catch {
        Write-Host ("Could not write problem trace [{0}/{1}]: {2} ({3})" -f $Level, $Logger, $Message, $_.Exception.Message) -ForegroundColor DarkYellow
    }
}

function Invoke-RuntimeArtifactCleanup {
    $previousTraceRetentionDays = $env:RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS
    $previousTraceRetentionMaxMB = $env:RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB
    try {
        $env:RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS = [string]$TraceRetentionDays
        $env:RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB = [string]$TraceRetentionMaxMB
        $cleanupArgs = @(
            "-m", "kait_os_main.scripts.cleanup_runtime_artifacts",
            "--apply",
            "--root", $root,
            "--family", "engine_trace",
            "--family", "staged_validate",
            "--family", "browser_use_cache",
            "--family", "python_bytecode_cache",
            "--protect-file", $engineProblemTraceRunFile,
            "--protect-file", $engineObservabilityTraceRunFile
        )
        $output = & $backendPython @cleanupArgs 2>&1
        $exitCode = $LASTEXITCODE
        if ($exitCode -ne 0) {
            Write-EngineProblemTraceRecord -Level "WARNING" -Message ("Runtime artifact cleanup failed with exit code {0}" -f $exitCode) -Logger "Start-KAIT.runtime_cleanup" -Data @{ output = ($output -join "`n") }
            return
        }
        Write-EngineProblemTraceRecord -Level "INFO" -Message "Runtime artifact cleanup completed" -Logger "Start-KAIT.runtime_cleanup" -Data @{ output = ($output -join "`n") }
    } catch {
        Write-EngineProblemTraceRecord -Level "WARNING" -Message ("Runtime artifact cleanup failed: {0}" -f $_.Exception.Message) -Logger "Start-KAIT.runtime_cleanup"
    } finally {
        if ($null -eq $previousTraceRetentionDays) {
            Remove-Item Env:RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS -ErrorAction SilentlyContinue
        } else {
            $env:RUNTIME_ARTIFACT_ENGINE_TRACE_RETENTION_DAYS = $previousTraceRetentionDays
        }
        if ($null -eq $previousTraceRetentionMaxMB) {
            Remove-Item Env:RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB -ErrorAction SilentlyContinue
        } else {
            $env:RUNTIME_ARTIFACT_ENGINE_TRACE_MAX_MB = $previousTraceRetentionMaxMB
        }
    }
}

Initialize-EngineProblemTrace
$adminProcessRestartCommand = Get-AdminProcessRestartCommand
Write-EngineProblemTraceRecord -Level "INFO" -Message "Admin process restart supervisor command configured." -Logger "Start-KAIT.admin_restart" -Data @{ helper = $adminRestartScript; receipt_dir = $adminRestartReceiptDir; graph_worker_count = $GraphWorkerCount; graph_worker_max_jobs = $GraphWorkerMaxJobs }
# Backend dependency bootstrap. The frontend already self-heals with `npm ci`
# (Ensure-FrontendDependencies), but the backend had no equivalent: a fresh clone
# with no venv hit "Backend venv Python not found" and exit 1, so `Start-KAIT.ps1`
# could never be the documented one-line entry point. Mirror the frontend contract:
# create the venv, install the package and dev requirements, then re-resolve.
function Find-KaitSystemPython {
    $candidates = @(
        @{ Command = 'py'; Args = @('-3.12') },
        @{ Command = 'py'; Args = @('-3.11') },
        @{ Command = 'py'; Args = @('-3') },
        @{ Command = 'python'; Args = @() }
    )
    foreach ($candidate in $candidates) {
        $command = Get-Command $candidate.Command -ErrorAction SilentlyContinue
        if (-not $command) { continue }
        try {
            $probe = & $command.Source @($candidate.Args) -c "import sys; print(sys.version_info[0]*100+sys.version_info[1])" 2>$null
        } catch {
            continue
        }
        $version = 0
        if ([int]::TryParse(("$probe").Trim(), [ref]$version) -and $version -ge 311) {
            return @{ Command = $command.Source; Args = $candidate.Args; Version = $version }
        }
    }
    return $null
}

# Dependency manifests change when the checkout is updated. A venv or node_modules
# that merely exists is not proof its packages match the current manifests, so each
# bootstrap records a digest of the manifests it installed from and re-installs when
# that digest changes. Without this an updated checkout kept running old packages.
function Get-KaitDependencyManifestDigest {
    param([Parameter(Mandatory = $true)][string[]]$Paths)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $parts = New-Object System.Collections.Generic.List[string]
        foreach ($path in $Paths) {
            if (-not (Test-Path -LiteralPath $path)) {
                $parts.Add(("{0}=<missing>" -f $path)) | Out-Null
                continue
            }
            $bytes = [System.IO.File]::ReadAllBytes($path)
            $hash = [System.BitConverter]::ToString($sha.ComputeHash($bytes)).Replace("-", "").ToLowerInvariant()
            $parts.Add(("{0}={1}" -f $path, $hash)) | Out-Null
        }
        $joined = ($parts -join "`n")
        return [System.BitConverter]::ToString($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($joined))).Replace("-", "").ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
}

function Get-KaitDependencyStampPath {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Name
    )
    return Join-Path $Root (".kait-runtime\dependency-stamps\{0}.sha256" -f $Name)
}

function Test-KaitDependencyStampCurrent {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Digest
    )
    $stampPath = Get-KaitDependencyStampPath -Root $Root -Name $Name
    if (-not (Test-Path -LiteralPath $stampPath)) { return $false }
    try {
        $recorded = (Get-Content -LiteralPath $stampPath -Raw).Trim()
    } catch {
        return $false
    }
    return $recorded -ceq $Digest
}

function Set-KaitDependencyStamp {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$Digest
    )
    $stampPath = Get-KaitDependencyStampPath -Root $Root -Name $Name
    try {
        $stampDir = Split-Path -Parent $stampPath
        if (-not (Test-Path -LiteralPath $stampDir)) {
            New-Item -ItemType Directory -Path $stampDir -Force | Out-Null
        }
        Set-Content -LiteralPath $stampPath -Value $Digest -Encoding ASCII
    } catch {
        Write-EngineProblemTraceRecord -Level "WARNING" -Message ("Dependency stamp write failed: {0}" -f $_.Exception.Message) -Logger "Start-KAIT.dependency_stamp"
    }
}

function Invoke-KaitBackendDependencyInstall {
    param(
        [Parameter(Mandatory = $true)][string]$Root,
        [Parameter(Mandatory = $true)][string]$Python,
        [switch]$IncludeDevDependencies
    )
    Push-Location $Root
    try {
        & $Python -m pip install --upgrade pip | Out-Host
        & $Python -m pip install -e . | Out-Host
        if ($LASTEXITCODE -ne 0) {
            throw "pip install -e . failed with exit code $LASTEXITCODE"
        }
        # Runtime dependencies are already covered by `pip install -e .` (pyproject reads
        # kait_os_main/requirements.txt). Developer tooling (pytest, black, mypy, mkdocs, ...)
        # is opt-in so a first run does not download hundreds of extra packages.
        if ($IncludeDevDependencies) {
            $devRequirements = Join-Path $Root "kait_os_main\requirements-dev.txt"
            if (Test-Path -LiteralPath $devRequirements) {
                & $Python -m pip install -r $devRequirements | Out-Host
                if ($LASTEXITCODE -ne 0) {
                    throw "pip install -r kait_os_main\requirements-dev.txt failed with exit code $LASTEXITCODE"
                }
            }
        }
    } catch {
        $message = ("Backend dependency install failed: {0}" -f $_.Exception.Message)
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.backend_dependencies"
        return $false
    } finally {
        Pop-Location
    }
    return $true
}

function Ensure-BackendDependencies {
    param([string]$Root = $PSScriptRoot)

    $manifestPaths = @(
        (Join-Path $Root "pyproject.toml"),
        (Join-Path $Root "kait_os_main\requirements.txt")
    )
    $manifestDigest = Get-KaitDependencyManifestDigest -Paths $manifestPaths

    $resolved = Resolve-KaitBackendPython -Root $Root
    if ($resolved) {
        if (Test-KaitDependencyStampCurrent -Root $Root -Name "backend" -Digest $manifestDigest) {
            return $resolved
        }
        Write-Host "Backend dependency manifests changed since the last install. Updating .venv packages..." -ForegroundColor Yellow
        if (-not (Invoke-KaitBackendDependencyInstall -Root $Root -Python $resolved -IncludeDevDependencies:$IncludeDevDependencies)) {
            return $null
        }
        Set-KaitDependencyStamp -Root $Root -Name "backend" -Digest $manifestDigest
        return $resolved
    }

    $systemPython = Find-KaitSystemPython
    if (-not $systemPython) {
        $message = @(
            "Backend Python environment is missing and no Python 3.11+ interpreter was found on PATH.",
            "Install Python 3.11 or newer (3.12 is the primary target), then re-run this script:",
            "  https://www.python.org/downloads/windows/",
            "",
            "Or create the environment manually from the repository root:",
            "  python -m venv .venv",
            "  .\.venv\Scripts\python.exe -m pip install -e .",
            "  .\.venv\Scripts\python.exe -m pip install -r kait_os_main\requirements-dev.txt   # contributors only, optional"
        ) -join [Environment]::NewLine
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.backend_dependencies"
        return $null
    }

    Write-Host "Backend Python environment is missing. Creating .venv and installing dependencies..." -ForegroundColor Yellow
    Write-Host "This runs once; it can take a few minutes." -ForegroundColor DarkGray

    $venvDir = Join-Path $Root ".venv"
    $venvPython = Join-Path $venvDir "Scripts\python.exe"

    if (-not (Test-Path -LiteralPath $venvPython)) {
        try {
            & $systemPython.Command @($systemPython.Args) -m venv $venvDir | Out-Host
        } catch {
            $message = ("Failed to create .venv: {0}" -f $_.Exception.Message)
            Write-Host $message -ForegroundColor Red
            Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.backend_dependencies"
            return $null
        }
    }

    if (-not (Test-Path -LiteralPath $venvPython)) {
        $message = "venv creation reported success but $venvPython is missing."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.backend_dependencies"
        return $null
    }

    if (-not (Invoke-KaitBackendDependencyInstall -Root $Root -Python $venvPython -IncludeDevDependencies:$IncludeDevDependencies)) {
        return $null
    }

    $resolved = Resolve-KaitBackendPython -Root $Root
    if ($resolved) {
        Set-KaitDependencyStamp -Root $Root -Name "backend" -Digest $manifestDigest
        Write-Host "Backend environment ready: $resolved" -ForegroundColor Green
    }
    return $resolved
}

if (-not (Test-Path $backendPython)) {
    $bootstrapped = Ensure-BackendDependencies -Root $root
    if (-not $bootstrapped) {
        exit 1
    }
    $backendPython = $bootstrapped
} else {
    # An existing venv still needs a refresh when the dependency manifests changed
    # since the last install (an updated checkout).
    $refreshed = Ensure-BackendDependencies -Root $root
    if (-not $refreshed) {
        exit 1
    }
    $backendPython = $refreshed
}

$predecessorLaunchContractArgs = @(
    "-m", "kait_os_main.services.runtime.predecessor_launch_contract",
    "--launcher-generation", $launcherGeneration,
    "--launch-profile", $LaunchProfile,
    "--graph-worker-count", [string]$GraphWorkerCount,
    "--graph-worker-max-jobs", [string]$GraphWorkerMaxJobs,
    "--memory-worker-count", [string]$MemoryWorkerCount,
    "--memory-worker-max-jobs", [string]$MemoryWorkerMaxJobs
)
$predecessorLaunchContractOutput = @(& $backendPython @predecessorLaunchContractArgs 2>&1)
if ([int]$LASTEXITCODE -ne 0) {
    throw ("Predecessor launch contract projection failed closed: {0}" -f ($predecessorLaunchContractOutput -join " "))
}
$predecessorLaunchContractJson = ($predecessorLaunchContractOutput -join "`n").Trim()
try {
    $predecessorLaunchContract = $predecessorLaunchContractJson | ConvertFrom-Json -ErrorAction Stop
} catch {
    throw "Predecessor launch contract projection returned invalid JSON."
}
if ([string]$predecessorLaunchContract.schema_version -cne "kait.predecessor_launch_contract.v1" -or
    [string]$predecessorLaunchContract.launcher_generation -cne $launcherGeneration -or
    [string]::IsNullOrWhiteSpace([string]$predecessorLaunchContract.expected_schema_revision)) {
    throw "Predecessor launch contract projection returned conflicting or incomplete authority."
}
if ($productionProfileEnabled) {
    $missingProductionAssets = @(
        $frontendBuildIndex,
        $desktopLauncher,
        $desktopCompiledMain
    ) | Where-Object { -not (Test-Path -LiteralPath $_) }
    if ($missingProductionAssets.Count -gt 0) {
        $message = "Production profile requires prebuilt Studio/Desktop assets. Missing: $($missingProductionAssets -join ', '). Run 'npm run build' in kait_studio and 'npm run build:ts' in kait_desktop before startup."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.production_assets"
        exit 1
    }
}
if ($managedRestartEnabled) {
    Invoke-RuntimeArtifactCleanup
}

if ($managedRestartEnabled) {
    $managedOperationVerification = Invoke-KaitManagedRestartRuntime -Subcommand "verify-operation"
    $managedRequiredComponents = @($managedOperationVerification.required_components)
    $managedDurableStatus = [string]$managedOperationVerification.status
    # The durable owner lets the successor cohort keep recording evidence after
    # the identity-bound post-launcher diagnostic; mirror exactly that state.
    $managedPostLauncherRecovery = (
        $managedDurableStatus -ceq "verification_required" -and
        $null -ne $managedOperationVerification.status_detail -and
        [string]$managedOperationVerification.status_detail.reason -ceq "managed_restart_post_launcher_completion_unverified" -and
        $managedOperationVerification.status_detail.launcher_invoked -eq $true
    )
    if ([string]$managedOperationVerification.operation_id -ne $ManagedRestartOperationId -or
        [long]$managedOperationVerification.admission_generation -ne $ManagedRestartAdmissionGeneration -or
        [string]$managedOperationVerification.dispatch_id -ne $ManagedRestartDispatchId -or
        -not ($managedDurableStatus -in @("awaiting_successor", "completed") -or $managedPostLauncherRecovery) -or
        $managedRequiredComponents.Count -eq 0 -or
        @($managedRequiredComponents | Where-Object { [string]::IsNullOrWhiteSpace([string]$_) }).Count -gt 0) {
        throw "Managed-restart verify-operation returned conflicting or incomplete durable authority."
    }

}
if ($ReuseRunning) {
    Write-EngineProblemTraceRecord -Level "WARNING" -Message "ReuseRunning keeps already-running processes; engine problem trace env is guaranteed only for processes launched by this Start-KAIT run." -Logger "Start-KAIT.trace"
}
if ($uvicornReloadEnabled) {
    Write-EngineProblemTraceRecord -Level "WARNING" -Message "Windows uvicorn --reload can be unstable. Use only when process-level restart is required." -Logger "Start-KAIT.hotreload"
}
Write-EngineProblemTraceRecord -Level "INFO" -Message "KAIT Windows scaling policy: backend stays single-process; ARQ workers carry execution concurrency." -Logger "Start-KAIT.scaling" -Data @{ backend_workers = 1; graph_worker_count = $GraphWorkerCount; graph_worker_max_jobs = $GraphWorkerMaxJobs; memory_worker_count = $MemoryWorkerCount; memory_worker_max_jobs = $MemoryWorkerMaxJobs }

function Save-LaunchState {
    $state = [PSCustomObject]@{
        run_id = $runId
        root = $root
        started_at = (Get-Date).ToString("o")
        launch_profile = $LaunchProfile
        launcher_run_id = $runId
        launcher_generation = $launcherGeneration
        managed_restart = if ($managedRestartEnabled) {
            [PSCustomObject]@{
                schema_version = "kait.managed_restart.launcher_state.v2"
                operation_id = $ManagedRestartOperationId
                admission_generation = $ManagedRestartAdmissionGeneration
                dispatch_id = $ManagedRestartDispatchId
                dispatch_binding_digest = $ManagedRestartDispatchBindingDigest

                challenge = $ManagedRestartChallenge
                predecessor_launcher_cohort_generation = $ManagedRestartPredecessorLauncherCohortGeneration
                successor_launcher_cohort_generation = $ManagedRestartSuccessorLauncherCohortGeneration
                requirement_digest = $ManagedRestartRequirementDigest
                expected_schema_revision = $ManagedRestartExpectedSchemaRevision
                launcher_run_id = $ManagedRestartLauncherRunId
                topology = (ConvertFrom-KaitManagedJsonObject -Name "launch topology" -Value $ManagedRestartTopologyJson)
            }
        } else { $null }

        startup_stagger_ms = $effectiveStartupStaggerMs
        worker_priority_class = $workerPriorityClass
        logs = [PSCustomObject]@{
            engine_problem_trace_latest = $engineProblemTraceLatestFile
            engine_problem_trace_run = $engineProblemTraceRunFile
            engine_problem_trace_level = $engineProblemTraceLevel
            engine_problem_trace_latest_path_file = $engineProblemTraceLatestPathFile
            engine_observability_trace_latest = $engineObservabilityTraceRunFile
            engine_observability_trace_run = $engineObservabilityTraceRunFile
            engine_observability_trace_latest_path_file = $engineObservabilityTraceLatestPathFile
        }
        processes = $launchedProcesses
    }
    $stateTempFile = "{0}.{1}.{2}.tmp" -f $stateFile, $runId, $PID
    try {
        $state | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $stateTempFile -Encoding UTF8
        Move-Item -LiteralPath $stateTempFile -Destination $stateFile -Force
    } finally {
        Remove-Item -LiteralPath $stateTempFile -Force -ErrorAction SilentlyContinue
    }
}

function Wait-ForUrl {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [int]$TimeoutSec = 120,
        [int]$DelayMs = 500
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400) {
                return $true
            }
        } catch {
            # ignore and retry
        }
        Start-Sleep -Milliseconds $DelayMs
    }
    return $false
}

function Load-MobilePublicConfig {
    $defaults = [ordered]@{
        enabled = $false
        local_port = 3001
        auth_email = ""
        mode = "mini"
        token_minutes = 10080
        provider = "localhost.run"
    }

    if (Test-Path $mobileConfigFile) {
        try {
            $loaded = Get-Content -Path $mobileConfigFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
            foreach ($prop in $loaded.PSObject.Properties) {
                if ($defaults.Contains($prop.Name)) {
                    $defaults[$prop.Name] = $prop.Value
                }
            }
        } catch {
            $message = ("Failed to parse mobile public config: {0}" -f $_.Exception.Message)
            Write-Host $message -ForegroundColor DarkYellow
            Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.mobile_public_config"
        }
    }

    if ($EnableMobilePublic) { $defaults['enabled'] = $true }
    if ($DisableMobilePublic) { $defaults['enabled'] = $false }

    return [PSCustomObject]$defaults
}

function Stop-MobilePublicServer {
    try {
        Get-CimInstance Win32_Process |
            Where-Object { $_.CommandLine -and $_.CommandLine.Contains('Start-KAIT-MobilePublicServer.ps1') } |
            ForEach-Object { Stop-ProcessTree -ProcessId $_.ProcessId -Label 'mobile_public_server' | Out-Null }
    } catch {
        $message = ("Failed to stop existing mobile public server cleanly: {0}" -f $_.Exception.Message)
        Write-Host $message -ForegroundColor DarkYellow
        Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.mobile_public_server"
    }
}

function Start-MobilePublicServer {
    param([Parameter(Mandatory = $true)]$Config)

    if (-not $Config.enabled) {
        Stop-MobilePublicServer
        return
    }

    $localPort = [int]$Config.local_port
    if ($localPort -ne 3010) {
        Stop-MobilePublicServer
        return
    }

    if (-not (Test-Path $mobilePublicServerScript)) {
        $message = ("Mobile public server helper not found: {0}" -f $mobilePublicServerScript)
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.mobile_public_server"
        return
    }

    if (-not $ReuseRunning) {
        Stop-MobilePublicServer
    }

    $serverAlreadyRunning = $false
    try {
        $serverAlreadyRunning = @(Get-CimInstance Win32_Process |
            Where-Object { $_.CommandLine -and $_.CommandLine.Contains('Start-KAIT-MobilePublicServer.ps1') }).Count -gt 0
    } catch {
        $serverAlreadyRunning = $false
    }
    if ($serverAlreadyRunning) {
        Write-Host ("[Reuse] mobile_public_server already running on configured path (target port {0})" -f $localPort) -ForegroundColor Yellow
        return
    }

    $proc = Start-Process -FilePath "powershell" -ArgumentList "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", $mobilePublicServerScript, "-Root", $root, "-Port", $localPort, "-BackendUrl", "http://127.0.0.1:17801" -PassThru
    Write-Host ("[Started] mobile_public_server (PID {0}) -> port {1}" -f $proc.Id, $localPort) -ForegroundColor Green
    Start-Sleep -Milliseconds 300
}

function Stop-MobilePublicSupervisor {
    if (-not (Test-Path $mobileStateFile)) {
        return
    }

    try {
        $state = Get-Content -Path $mobileStateFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        $supervisorPid = 0
        if ($state -and $state.supervisor_pid) {
            $supervisorPid = [int]$state.supervisor_pid
        }
        if ($supervisorPid -gt 0) {
            Stop-ProcessTree -ProcessId $supervisorPid -Label "mobile_public_supervisor" | Out-Null
        }
    } catch {
        $message = ("Failed to stop existing mobile public supervisor cleanly: {0}" -f $_.Exception.Message)
        Write-Host $message -ForegroundColor DarkYellow
        Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.mobile_public_supervisor"
    }
}

function Start-MobilePublicSupervisor {
    param([Parameter(Mandatory = $true)]$Config)

    if (-not $Config.enabled) {
        Stop-MobilePublicSupervisor
        return
    }

    if (-not (Test-Path $mobileIngressScript)) {
        $message = ("Mobile ingress helper not found: {0}" -f $mobileIngressScript)
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.mobile_public_supervisor"
        return
    }

    if (-not $Config.auth_email) {
        $message = "Mobile public ingress enabled but auth_email is empty. Skipping tunnel startup."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.mobile_public_supervisor"
        return
    }

    if (-not $ReuseRunning) {
        Stop-MobilePublicSupervisor
    }

    $escapedRoot = Escape-SingleQuoted -Value $root
    $escapedState = Escape-SingleQuoted -Value $mobileStateFile
    $escapedScript = Escape-SingleQuoted -Value $mobileIngressScript
    $escapedEmail = Escape-SingleQuoted -Value ([string]$Config.auth_email)
    $escapedMode = Escape-SingleQuoted -Value ([string]$Config.mode)
    $provider = Escape-SingleQuoted -Value ([string]$Config.provider)
    $localPort = [int]$Config.local_port
    $tokenMinutes = [int]$Config.token_minutes

    $mobileCommand = "& '$escapedScript' -Root '$escapedRoot' -LocalPort $localPort -AuthEmail '$escapedEmail' -Mode '$escapedMode' -TokenMinutes $tokenMinutes -StateFile '$escapedState' -Provider '$provider'"
    $proc = Start-Process -FilePath "powershell" -ArgumentList "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", $mobileIngressScript, "-Root", $root, "-LocalPort", $localPort, "-AuthEmail", [string]$Config.auth_email, "-Mode", [string]$Config.mode, "-TokenMinutes", $tokenMinutes, "-StateFile", $mobileStateFile, "-Provider", [string]$Config.provider -PassThru
    Write-Host ("[Started] mobile_public_supervisor (PID {0})" -f $proc.Id) -ForegroundColor Green
    Start-Sleep -Milliseconds 300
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

function Assert-RecoveryPostgresLock {
    if (-not (Test-Path -LiteralPath $recoveryPostgresLockFile)) {
        return $false
    }

    try {
        $lock = Get-Content -LiteralPath $recoveryPostgresLockFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw "Recovery PostgreSQL lock is unreadable: $recoveryPostgresLockFile ($($_.Exception.Message))"
    }
    if (-not $lock.enabled) {
        return $false
    }

    $runtimeDbHost = Get-KaitRuntimeDbHost
    $runtimeDbPort = [int](Get-KaitRuntimeDbPort)
    if ($runtimeDbHost -ne [string]$lock.host -or $runtimeDbPort -ne [int]$lock.port) {
        throw ("Recovery PostgreSQL lock does not match .env endpoint. Expected {0}:{1}, found {2}:{3}." -f $lock.host, $lock.port, $runtimeDbHost, $runtimeDbPort)
    }

    $escapedServiceName = ([string]$lock.service_name).Replace("'", "''")
    $service = Get-CimInstance Win32_Service -Filter ("Name='{0}'" -f $escapedServiceName) -ErrorAction Stop
    if (-not $service) {
        throw ("Required recovery PostgreSQL service is missing: {0}" -f $lock.service_name)
    }
    if ([string]$service.PathName -cne [string]$lock.expected_service_path_name) {
        throw ("Recovery PostgreSQL service path mismatch. Refusing to attach KAIT. Actual: {0}" -f $service.PathName)
    }
    if ($service.State -ne "Running") {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        $isElevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
        if ($service.State -eq "Stopped" -and $isElevated) {
            Write-Host ("Starting required PostgreSQL service with administrator rights: {0}" -f $lock.service_name) -ForegroundColor Yellow
            try {
                Start-Service -Name ([string]$lock.service_name) -ErrorAction Stop
            } catch {
                throw ("Required PostgreSQL service could not be started: {0} ({1})" -f $lock.service_name, $_.Exception.Message)
            }
        } elseif ($service.StartMode -ne "Auto") {
            throw ("Required PostgreSQL service is not running and is not configured for automatic start: {0} ({1})." -f $lock.service_name, $service.StartMode)
        } else {
            Write-Host ("Waiting up to {0}s for Windows delayed automatic PostgreSQL start: {1}" -f $PostgresAutoStartWaitSeconds, $lock.service_name) -ForegroundColor Yellow
        }

        $serviceDeadline = (Get-Date).AddSeconds($PostgresAutoStartWaitSeconds)
        do {
            Start-Sleep -Seconds 2
            $service = Get-CimInstance Win32_Service -Filter ("Name='{0}'" -f $escapedServiceName) -ErrorAction Stop
            if ($service.State -eq "Running") { break }
        } while ((Get-Date) -lt $serviceDeadline)

        if ($service.State -ne "Running") {
            throw ("Required PostgreSQL service did not reach Running within {0}s: {1} ({2}). Windows automatic start may have failed; inspect the PostgreSQL service log or start KAIT once from an elevated terminal." -f $PostgresAutoStartWaitSeconds, $lock.service_name, $service.State)
        }
    }

    $controlExecutable = [string]$lock.pg_controldata_executable
    if (-not (Test-Path -LiteralPath $controlExecutable)) {
        throw "pg_controldata is missing: $controlExecutable"
    }
    $expectedSystemIdentifier = ([string]$lock.system_identifier).Trim()
    $expectedSystemIdentifierPattern = '(?<!\d)' + [regex]::Escape($expectedSystemIdentifier) + '(?!\d)'
    $controlOutput = @()
    $controlText = ""
    $controlExitCode = -1
    $systemIdentifierVerified = $false
    for ($controlAttempt = 1; $controlAttempt -le 5; $controlAttempt++) {
        $controlOutput = @(& $controlExecutable ([string]$lock.data_directory) 2>&1)
        $controlExitCode = $LASTEXITCODE
        $controlText = $controlOutput -join "`n"
        if ($controlExitCode -eq 0 -and [regex]::IsMatch($controlText, $expectedSystemIdentifierPattern)) {
            $systemIdentifierVerified = $true
            break
        }
        if ($controlAttempt -lt 5) { Start-Sleep -Seconds 1 }
    }
    if (-not $systemIdentifierVerified) {
        $actualSystemIdentifierMatch = [regex]::Match($controlText, '(?im)^.*system\s+identifier\D+(\d+)\s*$')
        $actualSystemIdentifier = if ($actualSystemIdentifierMatch.Success) { $actualSystemIdentifierMatch.Groups[1].Value } else { "unparsed" }
        if ($controlExitCode -ne 0) {
            throw ("pg_controldata failed for recovery cluster after 5 attempts (exit {0}): {1}" -f $controlExitCode, ($controlOutput -join " "))
        }
        throw ("Recovery PostgreSQL system identifier mismatch. Expected {0}; actual {1}." -f $expectedSystemIdentifier, $actualSystemIdentifier)
    }

    $listenerRows = @(Get-NetTCPConnection -State Listen -LocalPort $runtimeDbPort -ErrorAction SilentlyContinue)
    if ($listenerRows.Count -eq 0) {
        throw ("Recovery PostgreSQL is not listening on {0}:{1}." -f $runtimeDbHost, $runtimeDbPort)
    }
    foreach ($row in $listenerRows) {
        if ([string]$row.LocalAddress -ne [string]$lock.host) {
            throw ("Recovery PostgreSQL listener is not loopback-only: {0}:{1}." -f $row.LocalAddress, $runtimeDbPort)
        }
        $listenerProcess = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $row.OwningProcess) -ErrorAction Stop
        if (-not $listenerProcess -or [int]$listenerProcess.ParentProcessId -ne [int]$service.ProcessId -or $listenerProcess.Name -ne "postgres.exe") {
            throw ("Port {0} is not owned by the locked PostgreSQL service." -f $runtimeDbPort)
        }
    }

    $readyExecutable = [string]$lock.pg_isready_executable
    if (-not (Test-Path -LiteralPath $readyExecutable)) {
        throw "pg_isready is missing: $readyExecutable"
    }
    & $readyExecutable -h ([string]$lock.host) -p ([string]$lock.port) -d ([string]$lock.database) -t 10 | Out-Host
    if ($LASTEXITCODE -ne 0) {
        throw ("Recovery PostgreSQL readiness failed for {0}:{1}/{2}." -f $lock.host, $lock.port, $lock.database)
    }

    Write-Host ("Recovery PostgreSQL lock verified: service={0}, system_id={1}, data={2}" -f $lock.service_name, $lock.system_identifier, $lock.data_directory) -ForegroundColor Green
    return $true
}

function Wait-KaitDatabaseEndpoint {
    param(
        [Parameter(Mandatory = $true)][string]$EndpointHost,
        [Parameter(Mandatory = $true)][int]$EndpointPort,
        [ValidateRange(1, 600)][int]$TimeoutSec = 60,
        [ValidateRange(25, 5000)][int]$DelayMs = 500
    )

    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $connect = $client.BeginConnect($EndpointHost, $EndpointPort, $null, $null)
            if ($connect.AsyncWaitHandle.WaitOne([Math]::Min($DelayMs, 1000), $false)) {
                $client.EndConnect($connect)
                return $true
            }
        } catch {
            # The endpoint is not ready yet.
        } finally {
            $client.Close()
        }
        if ((Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds $DelayMs
        }
    } while ((Get-Date) -lt $deadline)
    return $false
}

function Invoke-KaitOrdinaryPostDatabaseAdmission {
    param(
        [Parameter(Mandatory = $true)][string]$EndpointHost,
        [Parameter(Mandatory = $true)][int]$EndpointPort
    )

    if ($managedRestartEnabled) {
        return
    }
    if (-not (Wait-KaitDatabaseEndpoint -EndpointHost $EndpointHost -EndpointPort $EndpointPort -TimeoutSec $PostgresAutoStartWaitSeconds)) {
        throw ("Database endpoint did not become reachable before ordinary admission: {0}:{1}." -f $EndpointHost, $EndpointPort)
    }
    Assert-KaitOrdinaryStartAdmission
    Invoke-RuntimeArtifactCleanup
}

function Get-KaitManagedRestartPredecessorState {
    if (-not $managedRestartEnabled) {
        return $null
    }
    if (-not (Test-Path -LiteralPath $stateFile)) {
        throw "Managed restart cannot prove predecessor shutdown because the launcher state file is missing."
    }

    try {
        $state = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
    } catch {
        throw ("Managed restart cannot prove predecessor shutdown because launcher state is invalid JSON: {0}" -f $_.Exception.Message)
    }

    $stateRunId = [string]$state.run_id
    if ([string]$state.root -cne $root -or
        $stateRunId -notmatch '^[A-Za-z0-9._-]{1,160}$' -or
        $stateRunId -in @('.', '..') -or
        [string]$state.launcher_generation -cne $ManagedRestartPredecessorLauncherCohortGeneration) {
        throw "Managed restart cannot prove predecessor shutdown because launcher state conflicts with the durable predecessor identity."
    }
    $launcherRootFullPath = [System.IO.Path]::GetFullPath($processLauncherRoot)
    $launcherRootPrefix = $launcherRootFullPath.TrimEnd([System.IO.Path]::DirectorySeparatorChar) + [System.IO.Path]::DirectorySeparatorChar
    $predecessorLauncherDirectory = [System.IO.Path]::GetFullPath((Join-Path $launcherRootFullPath $stateRunId))
    if (-not $predecessorLauncherDirectory.StartsWith($launcherRootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Managed restart cannot prove predecessor shutdown because launcher state run identity escaped the generated launcher root."
    }

    $processes = @($state.processes)
    if ($processes.Count -eq 0) {
        throw "Managed restart cannot prove predecessor shutdown because launcher state contains no process wrappers."
    }

    $seenPids = @{}
    foreach ($entry in $processes) {
        $entryPid = 0
        if (-not [int]::TryParse([string]$entry.pid, [ref]$entryPid) -or $entryPid -le 0 -or
            [string]$entry.name -notmatch '^[A-Za-z0-9_-]{1,80}$' -or
            $seenPids.ContainsKey($entryPid)) {
            throw "Managed restart cannot prove predecessor shutdown because launcher state process identity is incomplete or duplicated."
        }
        $seenPids[$entryPid] = $true
    }

    return $state
}

function Test-KaitProcessDescendsFrom {
    param(
        [Parameter(Mandatory = $true)][int]$ChildProcessId,
        [Parameter(Mandatory = $true)][int]$AncestorProcessId
    )
    if ($ChildProcessId -eq $AncestorProcessId) {
        return $true
    }

    $currentProcessId = $ChildProcessId
    $seen = @{}
    for ($depth = 0; $depth -lt 32; $depth++) {
        if ($currentProcessId -le 0 -or $seen.ContainsKey($currentProcessId)) {
            return $false
        }
        $seen[$currentProcessId] = $true
        try {
            $current = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $currentProcessId) -ErrorAction Stop
        } catch {
            return $false
        }
        if ($null -eq $current) {
            return $false
        }
        $parentProcessId = [int]$current.ParentProcessId
        if ($parentProcessId -eq $AncestorProcessId) {
            return $true
        }
        $currentProcessId = $parentProcessId
    }
    return $false
}

function Test-KaitExpectedPredecessorTarget {
    param(
        [Parameter(Mandatory = $true)]$PredecessorState,
        [Parameter(Mandatory = $true)]$Entry,
        [Parameter(Mandatory = $true)][int]$TargetProcessId
    )

    $wrapperPid = [int]$Entry.pid
    if (-not (Test-KaitProcessDescendsFrom -ChildProcessId $TargetProcessId -AncestorProcessId $wrapperPid)) {
        return $false
    }
    try {
        $wrapper = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $wrapperPid) -ErrorAction Stop
    } catch {
        return $false
    }
    if ($null -eq $wrapper -or [string]::IsNullOrWhiteSpace([string]$wrapper.CommandLine)) {
        return $false
    }

    $launcherDirectory = [System.IO.Path]::GetFullPath((Join-Path $processLauncherRoot ([string]$PredecessorState.run_id)))
    $expectedLauncherPath = [System.IO.Path]::GetFullPath((Join-Path $launcherDirectory (([string]$Entry.name) + ".ps1")))
    return ([string]$wrapper.CommandLine).IndexOf($expectedLauncherPath, [System.StringComparison]::OrdinalIgnoreCase) -ge 0
}

function Get-KaitExpectedPredecessorShutdownEntries {
    param(
        [Parameter(Mandatory = $true)]$PredecessorState,
        [Parameter(Mandatory = $true)][string[]]$ProcessNamePatterns,
        [Parameter(Mandatory = $true)][int]$TargetProcessId
    )

    return @($PredecessorState.processes | Where-Object {
        $entry = $_
        $entryName = [string]$entry.name
        @($ProcessNamePatterns | Where-Object { $entryName -like [string]$_ }).Count -gt 0 -and
            (Test-KaitExpectedPredecessorTarget -PredecessorState $PredecessorState -Entry $entry -TargetProcessId $TargetProcessId)
    })
}

function Write-KaitExpectedPredecessorShutdownMarkers {
    param(
        [Parameter(Mandatory = $true)]$PredecessorState,
        [Parameter(Mandatory = $true)][string[]]$ProcessNamePatterns,
        [Parameter(Mandatory = $true)][int]$TargetProcessId
    )
    if (-not $managedRestartEnabled) {
        return
    }

    $entries = @(Get-KaitExpectedPredecessorShutdownEntries -PredecessorState $PredecessorState -ProcessNamePatterns $ProcessNamePatterns -TargetProcessId $TargetProcessId)
    if ($entries.Count -eq 0) {
        return
    }

    $issuedAt = (Get-Date).ToUniversalTime()
    $expiresAt = $issuedAt.AddMinutes(2)
    New-Item -ItemType Directory -Force -Path $expectedShutdownMarkerDir | Out-Null

    foreach ($entry in $entries) {
        $markerPath = Join-Path $expectedShutdownMarkerDir (([string][int]$entry.pid) + ".json")
        $tempPath = "{0}.{1}.{2}.tmp" -f $markerPath, $PID, ([Guid]::NewGuid().ToString("N"))
        $marker = [ordered]@{
            schema_version = "kait.expected_shutdown.managed_restart.v1"
            classification = "managed_restart_predecessor_shutdown"
            root = $root
            issued_at = $issuedAt.ToString("o")
            expires_at = $expiresAt.ToString("o")
            predecessor = [ordered]@{
                run_id = [string]$PredecessorState.run_id
                launcher_generation = [string]$PredecessorState.launcher_generation
                process_name = [string]$entry.name
                wrapper_pid = [int]$entry.pid
            }
            managed_restart = [ordered]@{
                operation_id = $ManagedRestartOperationId
                dispatch_id = $ManagedRestartDispatchId
                predecessor_launcher_cohort_generation = $ManagedRestartPredecessorLauncherCohortGeneration
                successor_launcher_cohort_generation = $ManagedRestartSuccessorLauncherCohortGeneration
                launcher_run_id = $ManagedRestartLauncherRunId
            }
        }
        try {
            $marker | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $tempPath -Encoding UTF8 -ErrorAction Stop
            Move-Item -LiteralPath $tempPath -Destination $markerPath -Force -ErrorAction Stop
        } finally {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Remove-KaitExpectedPredecessorShutdownMarkers {
    param(
        [Parameter(Mandatory = $true)]$PredecessorState,
        [Parameter(Mandatory = $true)][string[]]$ProcessNamePatterns,
        [Parameter(Mandatory = $true)][int]$TargetProcessId
    )
    if (-not $managedRestartEnabled) {
        return
    }

    foreach ($entry in @(Get-KaitExpectedPredecessorShutdownEntries -PredecessorState $PredecessorState -ProcessNamePatterns $ProcessNamePatterns -TargetProcessId $TargetProcessId)) {
        $markerPath = Join-Path $expectedShutdownMarkerDir (([string][int]$entry.pid) + ".json")
        Remove-Item -LiteralPath $markerPath -Force -ErrorAction SilentlyContinue
    }
}

function Get-KaitChildExitObservationCommand {
    return @'
$__kaitChildExitCode = $global:LASTEXITCODE
if ($null -ne $__kaitChildExitCode -and [int]$__kaitChildExitCode -ne 0) {
    $__kaitChildProcessName = [string]$env:KAIT_PROCESS_NAME
    if ([string]::IsNullOrWhiteSpace($__kaitChildProcessName)) {
        $__kaitChildProcessName = "unknown"
    }

    $__kaitExpectedShutdown = $false
    $__kaitExpectedShutdownMarker = $null
    $__kaitExpectedShutdownMarkerPath = $null
    $__kaitExpectedShutdownMarkerDir = [string]$env:KAIT_EXPECTED_SHUTDOWN_MARKER_DIR
    if (-not [string]::IsNullOrWhiteSpace($__kaitExpectedShutdownMarkerDir)) {
        $__kaitExpectedShutdownMarkerPath = Join-Path $__kaitExpectedShutdownMarkerDir (([string]$PID) + ".json")
        if (Test-Path -LiteralPath $__kaitExpectedShutdownMarkerPath) {
            try {
                $__kaitCandidateMarker = Get-Content -LiteralPath $__kaitExpectedShutdownMarkerPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
                $__kaitMarkerExpiresAt = [DateTimeOffset]::MinValue
                $__kaitMarkerTimeValid = [DateTimeOffset]::TryParse([string]$__kaitCandidateMarker.expires_at, [ref]$__kaitMarkerExpiresAt) -and $__kaitMarkerExpiresAt -ge [DateTimeOffset]::UtcNow
                $__kaitExpectedShutdown = (
                    [string]$__kaitCandidateMarker.schema_version -ceq "kait.expected_shutdown.managed_restart.v1" -and
                    [string]$__kaitCandidateMarker.classification -ceq "managed_restart_predecessor_shutdown" -and
                    [string]$__kaitCandidateMarker.root -ceq [string]$env:KAIT_ROOT -and
                    [string]$__kaitCandidateMarker.predecessor.run_id -ceq [string]$env:KAIT_RUN_ID -and
                    [string]$__kaitCandidateMarker.predecessor.launcher_generation -ceq [string]$env:KAIT_LAUNCHER_GENERATION -and
                    [string]$__kaitCandidateMarker.predecessor.process_name -ceq $__kaitChildProcessName -and
                    [int]$__kaitCandidateMarker.predecessor.wrapper_pid -eq $PID -and
                    [string]$__kaitCandidateMarker.managed_restart.predecessor_launcher_cohort_generation -ceq [string]$env:KAIT_LAUNCHER_GENERATION -and
                    -not [string]::IsNullOrWhiteSpace([string]$__kaitCandidateMarker.managed_restart.operation_id) -and
                    -not [string]::IsNullOrWhiteSpace([string]$__kaitCandidateMarker.managed_restart.dispatch_id) -and
                    -not [string]::IsNullOrWhiteSpace([string]$__kaitCandidateMarker.managed_restart.successor_launcher_cohort_generation) -and
                    $__kaitMarkerTimeValid
                )
                if ($__kaitExpectedShutdown) {
                    $__kaitExpectedShutdownMarker = $__kaitCandidateMarker
                }
            } catch {
                $__kaitExpectedShutdown = $false
            }
        }
    }

    if ($__kaitExpectedShutdown) {
        $__kaitChildExitMessage = "KAIT process '{0}' exited with code {1} during expected managed restart predecessor shutdown." -f $__kaitChildProcessName, [int]$__kaitChildExitCode
        Write-Host $__kaitChildExitMessage -ForegroundColor DarkYellow
    } else {
        $__kaitChildExitMessage = "KAIT process '{0}' exited with code {1}." -f $__kaitChildProcessName, [int]$__kaitChildExitCode
        Write-Host $__kaitChildExitMessage -ForegroundColor Red
    }

    try {
        $__kaitChildExitPayload = [ordered]@{
            timestamp = (Get-Date).ToUniversalTime().ToString("o")
            level = if ($__kaitExpectedShutdown) { "INFO" } else { "ERROR" }
            logger = "Start-KAIT.child_process_exit"
            message = $__kaitChildExitMessage
            run_id = [string]$env:KAIT_RUN_ID
            launcher_generation = [string]$env:KAIT_LAUNCHER_GENERATION
            process_name = $__kaitChildProcessName
            pid = $PID
            root = [string]$env:KAIT_ROOT
            exit_code = [int]$__kaitChildExitCode
        }
        if ($__kaitExpectedShutdown) {
            $__kaitChildExitPayload["expected_shutdown"] = $true
            $__kaitChildExitPayload["classification"] = [string]$__kaitExpectedShutdownMarker.classification
            $__kaitChildExitPayload["managed_restart_operation_id"] = [string]$__kaitExpectedShutdownMarker.managed_restart.operation_id
            $__kaitChildExitPayload["managed_restart_dispatch_id"] = [string]$__kaitExpectedShutdownMarker.managed_restart.dispatch_id
            $__kaitChildExitPayload["successor_launcher_generation"] = [string]$__kaitExpectedShutdownMarker.managed_restart.successor_launcher_cohort_generation
            $__kaitChildExitPayload["successor_launcher_run_id"] = [string]$__kaitExpectedShutdownMarker.managed_restart.launcher_run_id
        }
        $__kaitChildExitJson = $__kaitChildExitPayload | ConvertTo-Json -Compress -Depth 4
        $__kaitChildExitTracePaths = @(
            [string]$env:KAIT_ENGINE_PROBLEM_TRACE_FILE
            [string]$env:KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE
        ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | Select-Object -Unique

        foreach ($__kaitChildExitTracePath in $__kaitChildExitTracePaths) {
            Add-Content -LiteralPath $__kaitChildExitTracePath -Value $__kaitChildExitJson -Encoding UTF8
        }
        if ($__kaitExpectedShutdown -and -not [string]::IsNullOrWhiteSpace($__kaitExpectedShutdownMarkerPath)) {
            Remove-Item -LiteralPath $__kaitExpectedShutdownMarkerPath -Force -ErrorAction SilentlyContinue
        }
    } catch {
        Write-Warning ("Failed to persist KAIT child exit record: {0}" -f $_.Exception.Message)
    }
}
$global:LASTEXITCODE = $__kaitChildExitCode
'@
}

function Get-KaitProcessLauncherPath {
    param(
        [Parameter(Mandatory = $true)]
        [ValidatePattern("^[A-Za-z0-9_-]{1,80}$")]
        [string]$Name
    )

    if ($runId -notmatch '^[A-Za-z0-9._-]{1,160}$') {
        throw "Unsafe KAIT process launcher run ID: $runId"
    }

    $launcherRootFullPath = [System.IO.Path]::GetFullPath($processLauncherRoot)
    $launcherRootPrefix = $launcherRootFullPath.TrimEnd([System.IO.Path]::DirectorySeparatorChar) + [System.IO.Path]::DirectorySeparatorChar
    $launcherRunDirectory = [System.IO.Path]::GetFullPath((Join-Path $launcherRootFullPath $runId))
    if (-not $launcherRunDirectory.StartsWith($launcherRootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "KAIT process launcher run directory escaped its generated root."
    }

    $launcherRunPrefix = $launcherRunDirectory.TrimEnd([System.IO.Path]::DirectorySeparatorChar) + [System.IO.Path]::DirectorySeparatorChar
    $launcherPath = [System.IO.Path]::GetFullPath((Join-Path $launcherRunDirectory ("{0}.ps1" -f $Name)))
    if (-not $launcherPath.StartsWith($launcherRunPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "KAIT process launcher path escaped its run directory."
    }
    return $launcherPath
}

function Write-KaitProcessLauncherScript {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [Parameter(Mandatory = $true)][string]$ScriptContent
    )

    $launcherPath = Get-KaitProcessLauncherPath -Name $Name
    $launcherDirectory = Split-Path -Parent $launcherPath
    New-Item -ItemType Directory -Force -Path $launcherDirectory | Out-Null
    $tempPath = Join-Path $launcherDirectory (".{0}.{1}.{2}.tmp" -f $Name, $PID, ([Guid]::NewGuid().ToString("N")))
    try {
        Set-Content -LiteralPath $tempPath -Value $ScriptContent -Encoding UTF8 -ErrorAction Stop
        Move-Item -LiteralPath $tempPath -Destination $launcherPath -Force -ErrorAction Stop
    } finally {
        if (Test-Path -LiteralPath $tempPath) {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
    }
    return $launcherPath
}

function Start-KaitProcess {
    param(
        [Parameter(Mandatory = $true)]
        [ValidatePattern("^[A-Za-z0-9_-]{1,80}$")]
        [string]$Name,
        [Parameter(Mandatory = $true)][string]$WorkingDirectory,
        [Parameter(Mandatory = $true)][string]$InlineCommand,
        [ValidateSet("Normal", "BelowNormal")][string]$PriorityClass = "Normal"
    )

    $safeRoot = Escape-SingleQuoted -Value $root

    $safeExpectedShutdownMarkerDir = Escape-SingleQuoted -Value $expectedShutdownMarkerDir
    $safeWorkDir = Escape-SingleQuoted -Value $WorkingDirectory
    $safeProcessName = Escape-SingleQuoted -Value $Name
    $safePythonBytecodeCache = Escape-SingleQuoted -Value $pythonBytecodeCache
    $safeProblemTraceLatest = Escape-SingleQuoted -Value $engineProblemTraceLatestFile
    $safeProblemTraceRun = Escape-SingleQuoted -Value $engineProblemTraceRunFile
    $safeProblemTraceLevel = Escape-SingleQuoted -Value $engineProblemTraceLevel
    $safeObservabilityTraceRun = Escape-SingleQuoted -Value $engineObservabilityTraceRunFile
    $safeAdminRestartCommand = Escape-SingleQuoted -Value $adminProcessRestartCommand
    $safeAdminRestartReceiptDir = Escape-SingleQuoted -Value $adminRestartReceiptDir
    $safeAdminRestartStateFile = Escape-SingleQuoted -Value $adminRestartStateFile
    $safeAdminRestartDispatchLockFile = Escape-SingleQuoted -Value $adminRestartDispatchLockFile
    $safeLauncherRunId = Escape-SingleQuoted -Value $runId
    $safeLauncherGeneration = Escape-SingleQuoted -Value $launcherGeneration
    $safePredecessorLaunchContract = Escape-SingleQuoted -Value $predecessorLaunchContractJson
    $managedIdentityEnvironment = ""
    if ($managedRestartEnabled) {
        $safeManagedOperationId = Escape-SingleQuoted -Value $ManagedRestartOperationId
        $safeManagedAdmissionGeneration = Escape-SingleQuoted -Value ([string]$ManagedRestartAdmissionGeneration)
        $safeManagedDispatchId = Escape-SingleQuoted -Value $ManagedRestartDispatchId
        $safeManagedDispatchBindingDigest = Escape-SingleQuoted -Value $ManagedRestartDispatchBindingDigest
        $safeManagedChallenge = Escape-SingleQuoted -Value $ManagedRestartChallenge
        $safeManagedPredecessorGeneration = Escape-SingleQuoted -Value $ManagedRestartPredecessorLauncherCohortGeneration
        $safeManagedSuccessorGeneration = Escape-SingleQuoted -Value $ManagedRestartSuccessorLauncherCohortGeneration
        $safeManagedRequirementDigest = Escape-SingleQuoted -Value $ManagedRestartRequirementDigest
        $safeManagedExpectedSchemaRevision = Escape-SingleQuoted -Value $ManagedRestartExpectedSchemaRevision

        $safeManagedLauncherRunId = Escape-SingleQuoted -Value $ManagedRestartLauncherRunId
        $safeManagedLaunchTopology = Escape-SingleQuoted -Value $ManagedRestartTopologyJson
        $managedIdentityEnvironment = @"
`$env:KAIT_MANAGED_RESTART_OPERATION_ID='$safeManagedOperationId'
`$env:KAIT_MANAGED_RESTART_ADMISSION_GENERATION='$safeManagedAdmissionGeneration'
`$env:KAIT_MANAGED_RESTART_DISPATCH_ID='$safeManagedDispatchId'
`$env:KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST='$safeManagedDispatchBindingDigest'
`$env:KAIT_MANAGED_RESTART_CHALLENGE='$safeManagedChallenge'
`$env:KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION='$safeManagedPredecessorGeneration'
`$env:KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION='$safeManagedSuccessorGeneration'
`$env:KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST='$safeManagedRequirementDigest'
`$env:KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION='$safeManagedExpectedSchemaRevision'

`$env:KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID='$safeManagedLauncherRunId'
`$env:KAIT_MANAGED_RESTART_TOPOLOGY_JSON='$safeManagedLaunchTopology'
"@
    }

    $traceMaxBytes = [int64]$TraceMaxFileMB * 1MB
    $childExitObservationCommand = Get-KaitChildExitObservationCommand
    if ($Name -eq "frontend") {
        $frontendLog = Join-Path $logsDir ("frontend-{0}-{1}.log" -f $runId, ([Guid]::NewGuid().ToString("N")))
        $safeFrontendLog = Escape-SingleQuoted -Value $frontendLog
        $InlineCommand = "& { $InlineCommand } 2>&1 | ForEach-Object { [string]`$_ } | Tee-Object -LiteralPath '$safeFrontendLog' | Out-Host"
        Write-Host ("Frontend log: {0}" -f $frontendLog) -ForegroundColor Gray
    }
    $launcherScriptContent = @"
Set-Location -LiteralPath '$safeWorkDir'
`$env:KAIT_RUN_ID='$runId'
`$env:KAIT_LAUNCHER_RUN_ID='$safeLauncherRunId'
`$env:KAIT_LAUNCHER_GENERATION='$safeLauncherGeneration'
`$env:KAIT_PREDECESSOR_LAUNCH_CONTRACT_JSON='$safePredecessorLaunchContract'
`$env:KAIT_ROOT='$safeRoot'

`$env:KAIT_EXPECTED_SHUTDOWN_MARKER_DIR='$safeExpectedShutdownMarkerDir'
`$env:KAIT_PROCESS_NAME='$safeProcessName'
$managedIdentityEnvironment
`$env:KAIT_RUN_PROFILE='server'
`$env:KAIT_RUNTIME_PROFILE='server'
`$env:KAIT_ADMIN_PROCESS_RESTART_COMMAND='$safeAdminRestartCommand'
`$env:KAIT_ADMIN_PROCESS_RESTART_COMMAND_MODE='supervisor_deferred'
`$env:KAIT_ADMIN_ALLOW_PROCESS_EXIT='true'
`$env:KAIT_ADMIN_RESTART_RECEIPT_DIR='$safeAdminRestartReceiptDir'
`$env:KAIT_ADMIN_RESTART_STATE_PATH='$safeAdminRestartStateFile'
`$env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_PATH='$safeAdminRestartDispatchLockFile'
`$env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_TTL_SECONDS='$adminRestartDispatchLockTtlSeconds'
`$env:KAIT_ENGINE_PROBLEM_TRACE_FILE='$safeProblemTraceLatest'
`$env:KAIT_ENGINE_PROBLEM_TRACE_RUN_FILE='$safeProblemTraceRun'
`$env:KAIT_ENGINE_PROBLEM_TRACE_LEVEL='$safeProblemTraceLevel'
`$env:KAIT_ENGINE_OBSERVABILITY_TRACE_ENABLED='true'
`$env:KAIT_ENGINE_OBSERVABILITY_TRACE_FILE='$safeObservabilityTraceRun'
`$env:KAIT_ENGINE_OBSERVABILITY_TRACE_RUN_FILE='$safeObservabilityTraceRun'
`$env:KAIT_ENGINE_OBSERVABILITY_TRACE_MAX_FILE_BYTES='$traceMaxBytes'
`$env:KAIT_ENGINE_OBSERVABILITY_TRACE_SEGMENTED_RUN='true'
`$env:PYTHONPYCACHEPREFIX='$safePythonBytecodeCache'
`$env:PYTHONWARNINGS='default'
`$env:PYTHONUNBUFFERED='1'
`$env:PYTHONFAULTHANDLER='1'
$InlineCommand
$childExitObservationCommand
"@
    $launcherScriptPath = Write-KaitProcessLauncherScript -Name $Name -ScriptContent $launcherScriptContent
    $launcherScriptArgument = Quote-ProcessArgument -Value $launcherScriptPath

    # Keep the console visible while the owned child is running, but let the
    # wrapper and its console close when the child command terminates. -NoExit
    # would retain an idle PowerShell/conhost pair after every restart.
    $proc = Start-Process `
        -FilePath "powershell" `
        -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $launcherScriptArgument `
        -PassThru

    try {
        $proc.PriorityClass = $PriorityClass
    } catch {
        Write-EngineProblemTraceRecord -Level "WARNING" -Message ("Could not set {0} priority to {1}: {2}" -f $Name, $PriorityClass, $_.Exception.Message) -Logger "Start-KAIT.resource_governor"
    }

    $entry = [PSCustomObject]@{
        name = $Name
        pid = $proc.Id
        started_at = (Get-Date).ToString("o")
        working_dir = $WorkingDirectory
        priority_class = $PriorityClass
    }
    $launchedProcesses.Add($entry) | Out-Null
    Save-LaunchState
    Write-Host ("[Started] {0} (PID {1})" -f $Name, $proc.Id) -ForegroundColor Green
}

function Get-KaitRuntimeRedisUrl {
    if ($env:REDIS_URL) { return $env:REDIS_URL }
    $value = Read-KaitEnvValue -Key "REDIS_URL"
    if (-not [string]::IsNullOrWhiteSpace($value)) { return $value }
    return "redis://127.0.0.1:6380/0"
}

function Wait-KaitRedisReady {
    param(
        [Parameter(Mandatory = $true)][string]$RedisUrl,
        [ValidateRange(1, 300)][int]$TimeoutSec = 90
    )

    # Pass credentials through the child environment, never argv or trace text.
    $hadRedisEnvironment = Test-Path Env:\REDIS_URL
    $previousRedisEnvironment = [string]$env:REDIS_URL
    $probeExitCode = 1
    Push-Location -LiteralPath $root
    try {
        $env:REDIS_URL = $RedisUrl
        & $backendPython -m kait_os_main.startup.redis_readiness `
            --timeout-seconds $TimeoutSec `
            --probe-timeout-seconds 2 `
            --retry-interval-seconds 0.5 | Out-Host
        $probeExitCode = $LASTEXITCODE
    } finally {
        if ($hadRedisEnvironment) {
            $env:REDIS_URL = $previousRedisEnvironment
        } else {
            Remove-Item Env:\REDIS_URL -ErrorAction SilentlyContinue
        }
        Pop-Location
    }
    return $probeExitCode -eq 0
}

function New-KaitRuntimeInstanceId {
    param([Parameter(Mandatory = $true)][string]$Role)
    return ("{0}-{1}-{2}" -f $Role, $runId, $PID)
}

function Wait-StartupStagger {
    if ($effectiveStartupStaggerMs -gt 0) {
        Start-Sleep -Milliseconds $effectiveStartupStaggerMs
    }
}

function Get-KaitTrustedRoleEnvironment {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("backend", "graph_worker", "memory_worker", "frontend", "desktop")][string]$Role,
        [Parameter(Mandatory = $true)][int]$Index,
        [Parameter(Mandatory = $true)][int]$Count
    )
    return "`$env:KAIT_LAUNCH_ROLE='$Role'; `$env:KAIT_LAUNCH_ROLE_INDEX='$Index'; `$env:KAIT_LAUNCH_ROLE_COUNT='$Count'; "
}

function Get-BackendCommand {
    $trustedRoleEnv = Get-KaitTrustedRoleEnvironment -Role "backend" -Index 1 -Count 1
    $reloadArgs = if ($uvicornReloadEnabled) { " --reload" } else { "" }
    $reloadEnv = if ($uvicornReloadEnabled) { "true" } else { "false" }
    $runtimeWatch = if ($runtimeHotReloadEnabled -and -not $uvicornReloadEnabled) { "true" } else { "false" }
    $diagnosticEnv = if ($StreamingE2EDiagnostics) { "`$env:KAIT_STREAMING_E2E_DIAGNOSTICS='true'; " } else { "" }
    $safeBackendPython = Escape-SingleQuoted -Value $backendPython
    $safeDbHost = Escape-SingleQuoted -Value $runtimeDbHost
    $safeDbPort = Escape-SingleQuoted -Value ([string]$runtimeDbPort)
    $safeRedisUrl = Escape-SingleQuoted -Value (Get-KaitRuntimeRedisUrl)
    $safeViewportOwnerApiBaseUrl = Escape-SingleQuoted -Value "$backendUrl/api/v1/viewport"
    $safeViewportOwnerInstanceId = Escape-SingleQuoted -Value (New-KaitRuntimeInstanceId -Role "backend")
    $startupMode = if ($productionProfileEnabled) { "minimal" } else { "full" }
    $deferredStartupGraceSeconds = if ($productionProfileEnabled) { "3" } else { "0" }
    $prewarmLlmProviderRegistry = if ($productionProfileEnabled) { "true" } else { "false" }
    $memoryEnabledEnv = if ($memoryRuntimeEnabled) { "true" } else { "false" }
    if ($localModeEnabled) {
        $safeLocalDataDir = Escape-SingleQuoted -Value $localDataDir
        $safeLocalDatabaseUrl = Escape-SingleQuoted -Value ("sqlite+aiosqlite:///" + ($localDataDir -replace '\\', '/') + "/db/kait.db")
        $safeLocalAllowedOrigins = Escape-SingleQuoted -Value ("http://127.0.0.1:$FrontendPort,http://localhost:$FrontendPort,http://127.0.0.1:$BackendPort,http://localhost:$BackendPort,http://127.0.0.1:5173,http://localhost:5173")
        return "$trustedRoleEnv`$env:KAIT_RUN_PROFILE='client_local'; `$env:KAIT_RUNTIME_PROFILE='client_local'; `$env:KAIT_EXECUTION_BACKEND='inprocess'; `$env:MEMORY_ENABLED='false'; `$env:KAIT_DATA_DIR='$safeLocalDataDir'; `$env:DATABASE_URL='$safeLocalDatabaseUrl'; `$env:REDIS_URL='redis://127.0.0.1:1/0'; `$env:ALLOWED_ORIGINS='$safeLocalAllowedOrigins'; `$env:KAIT_AUTO_OPEN_UI='false'; `$env:RELOAD='$reloadEnv'; `$env:KAIT_ALLOW_WINDOWS_UVICORN_RELOAD='$reloadEnv'; `$env:WORKERS='1'; `$env:WEB_CONCURRENCY='1'; & '$safeBackendPython' -m kait_os_main.run --profile client_local --host 127.0.0.1 --port $BackendPort$reloadArgs"
    }
    return "$trustedRoleEnv`$env:MEMORY_ENABLED='$memoryEnabledEnv'; `$env:KAIT_EXECUTION_BACKEND='arq'; $diagnosticEnv`$env:DB_HOST='$safeDbHost'; `$env:DB_PORT='$safeDbPort'; `$env:REDIS_URL='$safeRedisUrl'; `$env:KAIT_VIEWPORT_OWNER_API_BASE_URL='$safeViewportOwnerApiBaseUrl'; `$env:KAIT_RUNTIME_INSTANCE_ID='$safeViewportOwnerInstanceId'; `$env:KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL='$safeViewportOwnerApiBaseUrl'; `$env:KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID='$safeViewportOwnerInstanceId'; `$env:RELOAD='$reloadEnv'; `$env:KAIT_ALLOW_WINDOWS_UVICORN_RELOAD='$reloadEnv'; `$env:WORKERS='1'; `$env:WEB_CONCURRENCY='1'; `$env:KAIT_STARTUP_MODE='$startupMode'; `$env:KAIT_DEFERRED_STARTUP_GRACE_SECONDS='$deferredStartupGraceSeconds'; `$env:KAIT_PREWARM_LLM_PROVIDER_REGISTRY='$prewarmLlmProviderRegistry'; `$env:KAIT_RUNTIME_PLUGIN_WATCH='$runtimeWatch'; `$env:WATCHFILES_FORCE_POLLING='true'; & '$safeBackendPython' -m kait_os_main.run --profile server --host 0.0.0.0 --port 17801$reloadArgs"
}

function Get-GraphWorkerCommand {
    param(
        [Parameter(Mandatory = $true)][int]$Index,
        [Parameter(Mandatory = $true)][int]$Total
    )
    $workerHotReload = if ($runtimeHotReloadEnabled) { "true" } else { "false" }
    $trustedRoleEnv = Get-KaitTrustedRoleEnvironment -Role "graph_worker" -Index $Index -Count $Total
    $safeBackendPython = Escape-SingleQuoted -Value $backendPython
    $safeDbHost = Escape-SingleQuoted -Value $runtimeDbHost
    $safeDbPort = Escape-SingleQuoted -Value ([string]$runtimeDbPort)
    $safeRedisUrl = Escape-SingleQuoted -Value (Get-KaitRuntimeRedisUrl)
    $safeViewportControlPlaneApiBaseUrl = Escape-SingleQuoted -Value "$backendUrl/api/v1/viewport"
    $safeViewportControlPlaneInstanceId = Escape-SingleQuoted -Value (New-KaitRuntimeInstanceId -Role "backend")
    $memoryEnabledEnv = if ($memoryRuntimeEnabled) { "true" } else { "false" }
    return "$trustedRoleEnv`$env:MEMORY_ENABLED='$memoryEnabledEnv'; `$env:KAIT_EXECUTION_BACKEND='arq'; `$env:DB_HOST='$safeDbHost'; `$env:DB_PORT='$safeDbPort'; `$env:REDIS_URL='$safeRedisUrl'; `$env:KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL='$safeViewportControlPlaneApiBaseUrl'; `$env:KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID='$safeViewportControlPlaneInstanceId'; `$env:KAIT_WORKER_HOT_RELOAD='$workerHotReload'; `$env:GRAPH_WORKER_MAX_JOBS='$GraphWorkerMaxJobs'; `$env:KAIT_WORKER_INSTANCE_INDEX='$Index'; `$env:KAIT_WORKER_PROCESS_COUNT='$Total'; & '$safeBackendPython' -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.graph_worker.WorkerSettings"
}

function Get-MemoryWorkerCommand {
    param(
        [Parameter(Mandatory = $true)][int]$Index,
        [Parameter(Mandatory = $true)][int]$Total
    )
    $safeBackendPython = Escape-SingleQuoted -Value $backendPython
    $trustedRoleEnv = Get-KaitTrustedRoleEnvironment -Role "memory_worker" -Index $Index -Count $Total
    $safeDbHost = Escape-SingleQuoted -Value $runtimeDbHost
    $safeDbPort = Escape-SingleQuoted -Value ([string]$runtimeDbPort)
    $safeRedisUrl = Escape-SingleQuoted -Value (Get-KaitRuntimeRedisUrl)
    $safeViewportControlPlaneApiBaseUrl = Escape-SingleQuoted -Value "$backendUrl/api/v1/viewport"
    $safeViewportControlPlaneInstanceId = Escape-SingleQuoted -Value (New-KaitRuntimeInstanceId -Role "backend")
    return "$trustedRoleEnv`$env:MEMORY_ENABLED='true'; `$env:KAIT_EXECUTION_BACKEND='arq'; `$env:DB_HOST='$safeDbHost'; `$env:DB_PORT='$safeDbPort'; `$env:REDIS_URL='$safeRedisUrl'; `$env:KAIT_VIEWPORT_CONTROL_PLANE_API_BASE_URL='$safeViewportControlPlaneApiBaseUrl'; `$env:KAIT_VIEWPORT_CONTROL_PLANE_RUNTIME_INSTANCE_ID='$safeViewportControlPlaneInstanceId'; `$env:MEMORY_WORKER_MAX_JOBS='$MemoryWorkerMaxJobs'; `$env:KAIT_WORKER_INSTANCE_INDEX='$Index'; `$env:KAIT_WORKER_PROCESS_COUNT='$Total'; & '$safeBackendPython' -m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.memory_worker.WorkerSettings"
}

function Get-FrontendCommand {
    $trustedRoleEnv = Get-KaitTrustedRoleEnvironment -Role "frontend" -Index 1 -Count 1
    $diagnosticEnv = if ($StreamingE2EDiagnostics) { "`$env:VITE_KAIT_STREAMING_E2E_DIAGNOSTICS='true'; " } else { "" }
    if (Test-Path $frontendLauncher) {
        $safeFrontendLauncher = Escape-SingleQuoted -Value $frontendLauncher
        return "$trustedRoleEnv`$env:VITE_BACKEND_URL='$backendUrl'; $diagnosticEnv& '$safeFrontendLauncher' --host 127.0.0.1 --port $FrontendPort --strictPort"
    }
    return "$trustedRoleEnv`$env:VITE_BACKEND_URL='$backendUrl'; ${diagnosticEnv}npm run dev -- --host 127.0.0.1 --port $FrontendPort --strictPort"
}

function Retry-KaitFrontendReadiness {
    $listeners = @(Get-ListeningPids -Port $FrontendPort)
    if ($ReuseRunning -and $listeners.Count -gt 0) {
        Write-Host ("Frontend retry cannot clear port {0} in -ReuseRunning mode." -f $FrontendPort) -ForegroundColor DarkYellow
        return $false
    }
    foreach ($targetPid in $listeners) {
        Stop-ProcessTree -ProcessId ([int]$targetPid) -Label "frontend(port)" -ExpectedManagedWrapperNamePatterns @("frontend") | Out-Null
    }
    if ($listeners.Count -gt 0) {
        Start-Sleep -Milliseconds 300
    }
    if (@(Get-ListeningPids -Port $FrontendPort).Count -gt 0) {
        Write-Host ("Frontend retry could not clear port {0}." -f $FrontendPort) -ForegroundColor DarkYellow
        return $false
    }
    Write-Host "Retrying Frontend (Kait Studio) once after readiness timeout..." -ForegroundColor Yellow
    Start-KaitProcess -Name "frontend" -WorkingDirectory $frontendDir -InlineCommand (Get-FrontendCommand)
    return (Wait-ForUrl -Url $frontendUrl -TimeoutSec 180)
}

function Get-DesktopCommand {
    $trustedRoleEnv = Get-KaitTrustedRoleEnvironment -Role "desktop" -Index 1 -Count 1
    $desktopDevTools = if ($null -ne $env:KAIT_DESKTOP_DEVTOOLS -and $env:KAIT_DESKTOP_DEVTOOLS -ne "") { $env:KAIT_DESKTOP_DEVTOOLS } else { "false" }
    if ($productionProfileEnabled) {
        $safeDesktopLauncher = Escape-SingleQuoted -Value $desktopLauncher
        return "$trustedRoleEnv`$env:KAIT_ENGINE_PORT='$BackendPort'; `$env:KAIT_DESKTOP_DEVTOOLS='$desktopDevTools'; `$env:KAIT_DESKTOP_UNCAP_FPS='false'; & '$safeDesktopLauncher' ."
    }
    return "$trustedRoleEnv`$env:KAIT_ENGINE_PORT='$BackendPort'; `$env:VITE_DEV_URL='$frontendUrl'; `$env:KAIT_DESKTOP_DEVTOOLS='$desktopDevTools'; `$env:KAIT_DESKTOP_UNCAP_FPS='false'; npm run dev"
}

function Ensure-FrontendDependencies {
    $manifestPaths = @(
        (Join-Path $frontendDir "package.json"),
        (Join-Path $frontendDir "package-lock.json")
    )
    $manifestDigest = Get-KaitDependencyManifestDigest -Paths $manifestPaths
    $installed = (Test-Path $frontendLauncher) -and (Test-Path $frontendManifest)
    if ($installed -and (Test-KaitDependencyStampCurrent -Root $root -Name "frontend" -Digest $manifestDigest)) {
        return $true
    }

    if ($installed) {
        Write-Host "Frontend dependency manifests changed since the last install. Restoring kait_studio with npm ci..." -ForegroundColor Yellow
    } else {
        Write-Host "Frontend dependencies are incomplete. Restoring kait_studio with npm ci..." -ForegroundColor Yellow
    }
    Push-Location $frontendDir
    try {
        npm ci | Out-Host
        if ($LASTEXITCODE -ne 0) {
            throw "npm ci failed with exit code $LASTEXITCODE"
        }
    } catch {
        $message = ("npm ci failed while restoring kait_studio: {0}" -f $_.Exception.Message)
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.frontend_dependencies"
        return $false
    } finally {
        Pop-Location
    }

    if ((Test-Path $frontendLauncher) -and (Test-Path $frontendManifest)) {
        Set-KaitDependencyStamp -Root $root -Name "frontend" -Digest $manifestDigest
        Write-Host "Frontend dependencies restored." -ForegroundColor Green
        return $true
    }

    $message = "Frontend dependency restore completed, but Vite is still missing. Check kait_studio/node_modules."
    Write-Host $message -ForegroundColor Red
    Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.frontend_dependencies"
    return $false
}

# Desktop dependency bootstrap. `npm ci` installs the electron package, but that
# package ships no postinstall script, so the runtime binary is fetched lazily by
# electron's own install.js. A fresh checkout therefore reached `npm run dev` and
# failed with a missing electron.exe. Mirror the backend/frontend contract: restore
# node_modules, then run the bundled installer when the binary is absent.
function Ensure-DesktopDependencies {
    if (-not (Test-Path -LiteralPath (Join-Path $desktopDir "package.json"))) {
        return $false
    }
    $manifestPaths = @(
        (Join-Path $desktopDir "package.json"),
        (Join-Path $desktopDir "package-lock.json")
    )
    $manifestDigest = Get-KaitDependencyManifestDigest -Paths $manifestPaths
    $installed = Test-Path -LiteralPath $desktopLauncher
    if ((-not $installed) -or (-not (Test-KaitDependencyStampCurrent -Root $root -Name "desktop" -Digest $manifestDigest))) {
        if ($installed) {
            Write-Host "Desktop dependency manifests changed since the last install. Restoring kait_desktop with npm ci..." -ForegroundColor Yellow
        } else {
            Write-Host "Desktop dependencies are incomplete. Restoring kait_desktop with npm ci..." -ForegroundColor Yellow
        }
        Push-Location $desktopDir
        try {
            npm ci | Out-Host
            if ($LASTEXITCODE -ne 0) {
                throw "npm ci failed with exit code $LASTEXITCODE"
            }
        } catch {
            $message = ("npm ci failed while restoring kait_desktop: {0}" -f $_.Exception.Message)
            Write-Host $message -ForegroundColor Red
            Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.desktop_dependencies"
            return $false
        } finally {
            Pop-Location
        }
        if (Test-Path -LiteralPath $desktopLauncher) {
            Set-KaitDependencyStamp -Root $root -Name "desktop" -Digest $manifestDigest
        }
    }
    $electronBinary = Join-Path $desktopDir "node_modules\electron\dist\electron.exe"
    $electronInstaller = Join-Path $desktopDir "node_modules\electron\install.js"
    if (-not (Test-Path -LiteralPath $electronBinary) -and (Test-Path -LiteralPath $electronInstaller)) {
        Write-Host "Electron runtime binary is missing. Downloading with the bundled installer..." -ForegroundColor Yellow
        Push-Location $desktopDir
        try {
            & node $electronInstaller | Out-Host
        } catch {
            $message = ("Electron binary download failed: {0}" -f $_.Exception.Message)
            Write-Host $message -ForegroundColor Red
            Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.desktop_dependencies"
            return $false
        } finally {
            Pop-Location
        }
    }
    if (-not (Test-Path -LiteralPath $electronBinary)) {
        $message = "Desktop dependency restore completed, but the Electron binary is still missing. Check kait_desktop/node_modules/electron."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.desktop_dependencies"
        return $false
    }
    return $true
}

function Get-DesktopDevProcess {
    try {
        $escapedRoot = [regex]::Escape($root)
        return Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and
            $_.CommandLine -match $escapedRoot -and
            $_.CommandLine -match "kait_desktop" -and
            $_.CommandLine -match "electron"
        }
    } catch {
        return @()
    }
}

function Find-KaitProcessByPattern {
    param([Parameter(Mandatory = $true)][string[]]$Patterns)
    try {
        $escapedRoot = [regex]::Escape($root)
        return Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            if (-not $_.CommandLine) { return $false }
            if (Test-KaitAdminRestartSupervisorProcess -Process $_) { return $false }
            if ($_.CommandLine -notmatch $escapedRoot) { return $false }
            foreach ($pattern in $Patterns) {
                if ($_.CommandLine -notmatch $pattern) { return $false }
            }
            return $true
        }
    } catch {
        return @()
    }
}

function Get-KaitWorkerInstanceIndexes {
    param(
        [Parameter(Mandatory = $true)][object[]]$Processes,
        [Parameter(Mandatory = $true)][string]$WorkerName
    )

    $indexes = New-Object System.Collections.Generic.List[int]
    $escapedWorkerName = [regex]::Escape($WorkerName)
    foreach ($process in $Processes) {
        $commandLine = [string]$process.CommandLine
        if (-not $commandLine) {
            continue
        }

        $patterns = @(
            "KAIT_WORKER_INSTANCE_INDEX\s*=\s*'?(?<index>\d+)'?",
            "KAIT_PROCESS_NAME\s*=\s*'?${escapedWorkerName}_(?<index>\d+)'?",
            "${escapedWorkerName}_(?<index>\d+)"
        )
        foreach ($pattern in $patterns) {
            $match = [regex]::Match($commandLine, $pattern)
            if ($match.Success) {
                $indexes.Add([int]$match.Groups["index"].Value) | Out-Null
                break
            }
        }
    }

    return @($indexes | Sort-Object -Unique)
}

function Get-MissingKaitWorkerIndexes {
    param(
        [Parameter(Mandatory = $true)][int]$TargetCount,
        [Parameter(Mandatory = $true)][int[]]$ExistingIndexes
    )

    $existing = @{}
    foreach ($index in $ExistingIndexes) {
        if ($index -ge 1 -and $index -le $TargetCount) {
            $existing[$index] = $true
        }
    }

    $missing = New-Object System.Collections.Generic.List[int]
    for ($i = 1; $i -le $TargetCount; $i++) {
        if (-not $existing.ContainsKey($i)) {
            $missing.Add($i) | Out-Null
        }
    }
    return @($missing)
}

# A managed restart owns the Python role, not the tools it launched. On Windows
# venv/python.exe is a redirector: its direct child runs the identical module.
# Return a pinned Process handle, never an open-ended list of descendants.
function Get-KaitManagedRuntimeProcess {
    param([int]$ProcessId, $Entry)
    $role = [string]$Entry.name
    if ($role -eq 'backend') {
        $arguments = '-m kait_os_main.run --profile server --host 0.0.0.0 --port 17801'
    } elseif ($role -match '^(graph_worker|memory_worker)_[0-9]+$') {
        $arguments = '-m kait_os_main.workers.arq_worker_entrypoint kait_os_main.workers.' + $Matches[1] + '.WorkerSettings'
    } else { throw 'Unexpected managed runtime role.' }
    $launcher = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $ProcessId) -ErrorAction Stop
    if (-not $launcher -or [int]$launcher.ParentProcessId -ne [int]$Entry.pid -or
        [string]$launcher.ExecutablePath -ine $backendPython) { throw 'Managed Python launcher identity changed.' }
    $pattern = '^(?:"[^"]+"|\S+)\s+' + [regex]::Escape($arguments) + '\s*$'
    if ([string]$launcher.CommandLine -cnotmatch $pattern) { throw 'Unexpected managed runtime command.' }
    $children = @(Get-CimInstance Win32_Process -Filter ("ParentProcessId={0}" -f $ProcessId) -ErrorAction Stop |
        Where-Object { $_.Name -ieq 'python.exe' -and [string]$_.CommandLine -cmatch $pattern })
    if ($children.Count -ne 1) { throw 'Expected exactly one managed Python runtime behind the venv launcher.' }
    $child = $children[0]
    $runtime = Get-Process -Id $child.ProcessId -ErrorAction Stop
    # Retain the OS handle across the identity check and termination to avoid PID reuse.
    $null = $runtime.Handle
    if ($runtime.HasExited -or $child.CreationDate -lt $launcher.CreationDate -or
        $runtime.Path -ine $child.ExecutablePath -or
        [Math]::Abs(($runtime.StartTime.ToUniversalTime() - $child.CreationDate.ToUniversalTime()).TotalMilliseconds) -gt 1) {
        $runtime.Dispose()
        throw 'Managed Python runtime identity changed.'
    }
    return $runtime
}
function Stop-ProcessTree {
    param(
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [string]$Label = "",
        [string[]]$ExpectedManagedWrapperNamePatterns = @()
    )
    try {
        $proc = Get-Process -Id $ProcessId -ErrorAction Stop
    } catch {
        # 이미 종료된 PID는 정상 상황으로 간주
        return $true
    }

    $managedTargetIsExpectedPredecessor = $false
    if ($managedRestartEnabled -and $ExpectedManagedWrapperNamePatterns.Count -gt 0 -and -not $managedRestartPredecessorProofRelaxed) {
        if ($null -eq $managedRestartPredecessorState) {
            throw "Managed predecessor termination requires captured launcher state."
        }
        $matchedEntries = @(
            Get-KaitExpectedPredecessorShutdownEntries -PredecessorState $managedRestartPredecessorState -ProcessNamePatterns $ExpectedManagedWrapperNamePatterns -TargetProcessId $ProcessId
        )
        $managedTargetIsExpectedPredecessor = $matchedEntries.Count -eq 1
        if (-not $managedTargetIsExpectedPredecessor) { throw 'No unique managed predecessor; refusing process-tree termination.' }
        $null = $proc.Handle
        $runtime = Get-KaitManagedRuntimeProcess -ProcessId $ProcessId -Entry $matchedEntries[0]
        try {
            Write-KaitExpectedPredecessorShutdownMarkers -PredecessorState $managedRestartPredecessorState -ProcessNamePatterns $ExpectedManagedWrapperNamePatterns -TargetProcessId $ProcessId
            if (-not $runtime.HasExited) { $runtime.Kill() }
            if (-not $runtime.WaitForExit(5000) -or -not $proc.WaitForExit(5000)) {
                throw 'Managed Python predecessor did not exit; no recursive fallback.'
            }
            return $true
        } finally {
            $runtime.Dispose()
            $proc.Dispose()
        }
    }

    $suffix = if ($Label) { " [$Label]" } else { "" }
    Write-Host ("[Stopping] PID {0} ({1}){2}" -f $ProcessId, $proc.ProcessName, $suffix) -ForegroundColor DarkYellow

    # /T로 먼저 프로세스 트리 종료 시도
    # 이미 앞 단계에서 종료되었을 때 나오는 "프로세스를 찾을 수 없습니다" stderr는 숨김
    $null = & taskkill /PID $ProcessId /T /F 2>$null
    Start-Sleep -Milliseconds 120

    if (-not (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) {
        return $true
    }

    # 남아있으면 PowerShell 강제 종료 폴백
    try {
        Stop-Process -Id $ProcessId -Force -ErrorAction Stop
        Start-Sleep -Milliseconds 100
        if (-not (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) {
            return $true
        }
        if ($managedTargetIsExpectedPredecessor) {
            Remove-KaitExpectedPredecessorShutdownMarkers -PredecessorState $managedRestartPredecessorState -ProcessNamePatterns $ExpectedManagedWrapperNamePatterns -TargetProcessId $ProcessId
        }
        $message = ("Failed to stop PID {0}: process still alive after fallback." -f $ProcessId)
        Write-Host $message -ForegroundColor DarkYellow
        Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.process_tree" -Data @{ process_id = $ProcessId; label = $Label }
        return $false
    } catch {
        if ($managedTargetIsExpectedPredecessor) {
            Remove-KaitExpectedPredecessorShutdownMarkers -PredecessorState $managedRestartPredecessorState -ProcessNamePatterns $ExpectedManagedWrapperNamePatterns -TargetProcessId $ProcessId
        }
        $message = ("Failed to stop PID {0}: {1}" -f $ProcessId, $_.Exception.Message)
        Write-Host $message -ForegroundColor DarkYellow
        Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.process_tree" -Data @{ process_id = $ProcessId; label = $Label }
        return $false
    }
}


# A managed restart replaces exactly the recorded predecessor cohort. Discovery
# patterns are broad (a shell command may mention the port), so a match is only
# a stop target when it is a proven predecessor descendant, or when its command
# line is the exact managed role command (an orphan from an older cohort).
# Anything else is left alone and recorded: one unclassified match used to throw
# out of the whole launcher and leave the durable operation fenced
# (2026-12-18, operation e5710e45, admission_generation 175).
function Stop-KaitManagedRoleProcesses {
    param(
        [Parameter(Mandatory = $true)][int[]]$ProcessIds,
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string[]]$WrapperNamePatterns,
        [string]$ExactManagedCommandPattern = ""
    )
    if (-not $managedRestartEnabled -or $managedRestartPredecessorProofRelaxed) {
        foreach ($targetPid in @($ProcessIds | Sort-Object -Unique)) {
            if ([int]$targetPid -le 0) { continue }
            Stop-ProcessTree -ProcessId ([int]$targetPid) -Label $Label | Out-Null
        }
        return @($ProcessIds)
    }
    if ($null -eq $managedRestartPredecessorState) {
        throw "Managed predecessor termination requires captured launcher state."
    }

    $stopped = New-Object System.Collections.Generic.List[int]
    foreach ($targetPid in @($ProcessIds | Sort-Object -Unique)) {
        if ([int]$targetPid -le 0) { continue }
        $matchedEntries = @(
            Get-KaitExpectedPredecessorShutdownEntries -PredecessorState $managedRestartPredecessorState -ProcessNamePatterns $WrapperNamePatterns -TargetProcessId ([int]$targetPid)
        )
        if ($matchedEntries.Count -eq 1) {
            Stop-ProcessTree -ProcessId ([int]$targetPid) -Label $Label -ExpectedManagedWrapperNamePatterns $WrapperNamePatterns | Out-Null
            $stopped.Add([int]$targetPid) | Out-Null
            continue
        }

        $commandLine = ""
        try {
            $process = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $targetPid) -ErrorAction Stop
            if ($null -ne $process) { $commandLine = [string]$process.CommandLine }
        } catch {
            $commandLine = ""
        }
        if ($ExactManagedCommandPattern -and $commandLine -match $ExactManagedCommandPattern) {
            $orphanMessage = ("Stopping KAIT {0} process outside the recorded predecessor cohort (PID {1})." -f $Label, $targetPid)
            Write-Host $orphanMessage -ForegroundColor DarkYellow
            Write-EngineProblemTraceRecord -Level "WARNING" -Message $orphanMessage -Logger "Start-KAIT.managed_restart_predecessor" -Data @{ process_id = [int]$targetPid; label = $Label; command_line = $commandLine }
            Stop-ProcessTree -ProcessId ([int]$targetPid) -Label ("{0}(orphan)" -f $Label) | Out-Null
            $stopped.Add([int]$targetPid) | Out-Null
            continue
        }

        $ignoredMessage = ("Leaving PID {0} running: it matches the {1} discovery pattern but is neither a recorded predecessor nor a managed {1} command." -f $targetPid, $Label)
        Write-Host $ignoredMessage -ForegroundColor DarkYellow
        Write-EngineProblemTraceRecord -Level "WARNING" -Message $ignoredMessage -Logger "Start-KAIT.managed_restart_predecessor" -Data @{ process_id = [int]$targetPid; label = $Label; command_line = $commandLine }
    }
    return @($stopped)
}

# Local single-process mode: when no database is configured anywhere (no DATABASE_URL /
# DB_HOST / DB_NAME in the environment or .env), no recovery PostgreSQL lock exists and
# nothing listens on the configured DB port, a fresh checkout has no PostgreSQL or Redis.
# The packaged launcher (native_windows/Lifecycle.cs LaunchMode.LocalNoDocker) and the
# source client_local entrypoint already define that SQLite + in-process contract; the
# one-line Windows entry point must reach it instead of refusing to start.
# KAIT_LOCAL_MODE_DECISION_BEGIN
$localModeEnabled = $false
if (-not $managedRestartEnabled -and -not $productionProfileEnabled) {
    $hasDatabaseConfig = -not [string]::IsNullOrWhiteSpace($env:DATABASE_URL) -or
        -not [string]::IsNullOrWhiteSpace($env:DB_HOST) -or
        -not [string]::IsNullOrWhiteSpace($env:DB_NAME) -or
        -not [string]::IsNullOrWhiteSpace((Read-KaitEnvValue -Key "DATABASE_URL")) -or
        -not [string]::IsNullOrWhiteSpace((Read-KaitEnvValue -Key "DB_HOST")) -or
        -not [string]::IsNullOrWhiteSpace((Read-KaitEnvValue -Key "DB_NAME"))
    if ($LocalOnly) {
        $localModeEnabled = $true
    } elseif (-not $hasDatabaseConfig) {
        $defaultDbListeners = @(Get-ListeningPids -Port ([int](Get-KaitRuntimeDbPort)))
        if ($defaultDbListeners.Count -eq 0 -and -not (Test-Path -LiteralPath $recoveryPostgresLockFile)) {
            $localModeEnabled = $true
        }
    } else {
        # A database variable can exist while nothing is actually listening on its
        # endpoint: an inherited DB_HOST/DB_NAME from another shell, or a stale
        # .env. A fresh checkout must not refuse to start in that case (2027-01-02:
        # an inherited DB_HOST/DB_NAME made the one-line Windows entry point throw
        # "Database port 5432 is free" after a full dependency install). Fall back
        # to SQLite only when the configured endpoint is a loopback address with no
        # listener and no recovery lock; a remote or named host is never replaced.
        $configuredDbHost = Get-KaitRuntimeDbHost
        $configuredDbPort = [int](Get-KaitRuntimeDbPort)
        $isLoopbackDbHost = $configuredDbHost -in @("127.0.0.1", "localhost", "::1", "[::1]")
        if ($isLoopbackDbHost) {
            $configuredDbListeners = @(Get-ListeningPids -Port $configuredDbPort)
            if ($configuredDbListeners.Count -eq 0 -and -not (Test-Path -LiteralPath $recoveryPostgresLockFile)) {
                $localModeEnabled = $true
                Write-Host ("Database variables are set (host {0}, port {1}) but nothing listens there; starting local mode instead of refusing to start." -f $configuredDbHost, $configuredDbPort) -ForegroundColor Yellow
            }
        }
    }
}
# KAIT_LOCAL_MODE_DECISION_END
$localDataDir = Join-Path $runtimeDir "local-data"
if ($localModeEnabled) {
    New-Item -ItemType Directory -Force -Path (Join-Path $localDataDir "db") | Out-Null
    Write-Host "Local mode: no database configured; starting client_local (SQLite, in-process execution)." -ForegroundColor Cyan
    Write-Host "Server mode needs PostgreSQL + Redis (see README Configuration); pass -AllowDockerPostgresFallback for an isolated Docker DB." -ForegroundColor DarkGray
}

if (-not $managedRestartEnabled) {
    $mobilePublicConfig = Load-MobilePublicConfig
    if ($mobilePublicConfig.enabled) {
        Write-Host ("MobilePublic: Enabled -> local port {0}, auth {1}" -f $mobilePublicConfig.local_port, $mobilePublicConfig.auth_email) -ForegroundColor Green
    } else {
        Write-Host "MobilePublic: Disabled" -ForegroundColor DarkYellow
    }
}

try {
    # 0. Infrastructure (Docker)
    if ($localModeEnabled) {
        $runtimeDbHost = "127.0.0.1"
        $runtimeDbPort = [int](Get-KaitRuntimeDbPort)
        Write-Host "Local mode: skipping PostgreSQL/Redis/Docker infrastructure." -ForegroundColor Cyan
    } else {
    Write-Host "Starting Database & Redis..." -ForegroundColor Yellow
    $runtimeDbHost = Get-KaitRuntimeDbHost
    $runtimeDbPort = [int](Get-KaitRuntimeDbPort)
    $recoveryPostgresLockActive = Assert-RecoveryPostgresLock
    Push-Location (Join-Path $root "kait_os_main")
    try {
        $servicesToStart = New-Object System.Collections.Generic.List[string]
        $existingDbListeners = @(Get-ListeningPids -Port ([int]$runtimeDbPort))
        if ($existingDbListeners.Count -gt 0) {
            Write-Host ("Database port {0} already has an owner (PID: {1}); skipping Docker postgres." -f $runtimeDbPort, ($existingDbListeners -join ", ")) -ForegroundColor DarkYellow
        } elseif ($recoveryPostgresLockActive) {
            throw "The locked recovery PostgreSQL endpoint disappeared after verification. Refusing Docker fallback."
        } elseif ($AllowDockerPostgresFallback) {
            Write-Host "Database port is free; explicit -AllowDockerPostgresFallback permits the compose PostgreSQL service." -ForegroundColor Yellow
            $servicesToStart.Add("postgres")
        } else {
            throw ("Database port {0} is free. Refusing to create a Docker PostgreSQL fallback. Start the intended native PostgreSQL service, or explicitly pass -AllowDockerPostgresFallback for an isolated development DB." -f $runtimeDbPort)
        }

        $runtimeRedisUrl = Get-KaitRuntimeRedisUrl
        try {
            $redisUri = [Uri]$runtimeRedisUrl
        } catch {
            $redisUri = $null
        }
        if ($null -eq $redisUri -or $redisUri.Scheme -notin @("redis", "rediss")) {
            Write-Host "Redis URL is not a local docker-compatible endpoint; skipping Docker redis (endpoint omitted)." -ForegroundColor DarkYellow
        } elseif ($redisUri.Host -notin @("127.0.0.1", "localhost", "::1")) {
            Write-Host "Redis endpoint is remote; skipping Docker redis (credentials and query omitted)." -ForegroundColor DarkYellow
        } else {
            $runtimeRedisPort = if ($redisUri.IsDefaultPort) { 6379 } else { $redisUri.Port }
            $existingRedisListeners = @(Get-ListeningPids -Port ([int]$runtimeRedisPort))
            if ($existingRedisListeners.Count -gt 0) {
                Write-Host ("Redis port {0} already has an owner (PID: {1}); skipping Docker redis." -f $runtimeRedisPort, ($existingRedisListeners -join ", ")) -ForegroundColor DarkYellow
            } elseif ($runtimeRedisPort -eq 6380) {
                $servicesToStart.Add("redis")
            } else {
                Write-Host ("Redis port {0} is not the Windows compose port 6380; skipping Docker redis." -f $runtimeRedisPort) -ForegroundColor DarkYellow
            }
        }

        $composeOverrideFile = Join-Path $runtimeDir "docker-compose.windows.override.yml"
        @"
services:
  postgres:
    ports:
      - "127.0.0.1:${runtimeDbPort}:5432"
"@ | Set-Content -Path $composeOverrideFile -Encoding UTF8
        if ($servicesToStart.Count -eq 0) {
            Write-Host "Database and Redis endpoints already have owners; Docker infra startup skipped." -ForegroundColor Green
        } elseif (Get-Command docker-compose -ErrorAction SilentlyContinue) {
            docker-compose -f docker-compose.yml -f $composeOverrideFile up -d @servicesToStart | Out-Host
        } elseif (Get-Command docker -ErrorAction SilentlyContinue) {
            docker compose -f docker-compose.yml -f $composeOverrideFile up -d @servicesToStart | Out-Host
        } else {
            $message = "Docker command not found. Skipping infra startup."
            Write-Host $message -ForegroundColor DarkYellow
            Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.infra"
        }
    } finally {
        Pop-Location
    }

    Invoke-KaitOrdinaryPostDatabaseAdmission -EndpointHost $runtimeDbHost -EndpointPort $runtimeDbPort
    }

    if ($managedRestartEnabled) {
        try {
            $managedRestartPredecessorState = Get-KaitManagedRestartPredecessorState
        } catch {
            if (-not $managedRestartResumeMode) {
                throw
            }
            $managedRestartPredecessorState = $null
            $managedRestartPredecessorProofRelaxed = $true
            $message = ("Resume cannot prove the predecessor cohort from the launcher state file ({0}). Surviving KAIT processes will be stopped without expected-shutdown markers." -f $_.Exception.Message)
            Write-Host $message -ForegroundColor DarkYellow
            Write-EngineProblemTraceRecord -Level "WARNING" -Message $message -Logger "Start-KAIT.managed_restart_resume"
        }
    }
    # Admission (ordinary) or durable verification plus predecessor capture
    # (managed) succeeded: this launcher now owns the process slots and the
    # state file that describes them.
    $launchStateOwnershipClaimed = $true

    # 1. Backend (Uvicorn)
    $backendPort = $BackendPort
    $existingBackend = @(Find-KaitProcessByPattern -Patterns @("(kait_os_main\.run|kait_os_main\.app:(app|get_app)|--port\s+$backendPort)"))
    if ($existingBackend.Count -gt 0) {
        $backendPids = @($existingBackend | Select-Object -ExpandProperty ProcessId -Unique)
        if ($ReuseRunning) {
            Write-Host ("Backend already running (PID: {0})" -f ($backendPids -join ", ")) -ForegroundColor DarkYellow
        } else {
            Write-Host ("Restarting backend for visible debug terminals (PID: {0})" -f ($backendPids -join ", ")) -ForegroundColor Yellow
            $backendExactPattern = '^(?:"[^"]+"|\S+)\s+-m kait_os_main\.run --profile server --host 0\.0\.0\.0 --port ' + [regex]::Escape([string]$backendPort) + '( --reload)?\s*$'
            Stop-KaitManagedRoleProcesses -ProcessIds @($backendPids) -Label "backend" -WrapperNamePatterns @("backend") -ExactManagedCommandPattern $backendExactPattern | Out-Null
            Start-Sleep -Milliseconds 500
            Write-Host "Starting Backend..." -ForegroundColor Green
            $backendCmd = Get-BackendCommand
            Start-KaitProcess -Name "backend" -WorkingDirectory $root -InlineCommand $backendCmd
        }
    } else {
        $backendListeners = Get-ListeningPids -Port $backendPort
        if ($backendListeners.Count -gt 0) {
            if ($ReuseRunning) {
                Write-Host ("Port {0} already in use (PID: {1}). Reuse mode keeps it running." -f $backendPort, ($backendListeners -join ", ")) -ForegroundColor DarkYellow
            } else {
                Write-Host ("Port {0} in use. Restarting listener(s) for visible debug terminal (PID: {1})" -f $backendPort, ($backendListeners -join ", ")) -ForegroundColor Yellow
                $backendListenerExactPattern = '^(?:"[^"]+"|\S+)\s+-m kait_os_main\.run --profile server --host 0\.0\.0\.0 --port ' + [regex]::Escape([string]$backendPort) + '( --reload)?\s*$'
                Stop-KaitManagedRoleProcesses -ProcessIds @($backendListeners) -Label "backend(port)" -WrapperNamePatterns @("backend") -ExactManagedCommandPattern $backendListenerExactPattern | Out-Null
                Start-Sleep -Milliseconds 500
                Write-Host "Starting Backend..." -ForegroundColor Green
                $backendCmd = Get-BackendCommand
                Start-KaitProcess -Name "backend" -WorkingDirectory $root -InlineCommand $backendCmd
            }
        } else {
            Write-Host "Starting Backend..." -ForegroundColor Green
            $backendCmd = Get-BackendCommand
            Start-KaitProcess -Name "backend" -WorkingDirectory $root -InlineCommand $backendCmd
        }
    }

    # Preserve non-managed Development ordering. Managed successors in BOTH profiles,
    # and ordinary Production, must prove backend first-ready before any graph worker.
    if ($managedRestartEnabled -or $productionProfileEnabled) {
        $startupGateLabel = if ($managedRestartEnabled) { "Managed restart" } else { "Production startup" }
        Write-Host ("{0}: waiting for backend first-ready before workers..." -f $startupGateLabel) -ForegroundColor Yellow
        if (-not (Wait-ForUrl -Url "$backendUrl/health" -TimeoutSec 180)) {
            $message = ("{0} backend health gate failed. Workers were not started." -f $startupGateLabel)
            Write-Host $message -ForegroundColor Red
            Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.worker_startup_gate"
            return
        }
        if ($managedRestartEnabled) {
            try {
                $backendVerification = Invoke-KaitManagedRestartRuntime -Subcommand "verify-component" -Component "backend"
                if ([string]$backendVerification.operation_id -ne $ManagedRestartOperationId -or
                    [string]$backendVerification.component -ne "backend" -or
                    [string]::IsNullOrWhiteSpace([string]$backendVerification.evidence_id) -or
                    [string]::IsNullOrWhiteSpace([string]$backendVerification.evidence_digest)) {
                    throw "backend runtime verifier/schema evidence returned conflicting or incomplete authority"
                }
            } catch {
                $message = ("Managed restart backend verifier/schema gate failed. Workers were not started: {0}" -f $_.Exception.Message)
                Write-Host $message -ForegroundColor Red
                Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.worker_startup_gate"
                return
            }
        }
        Wait-StartupStagger
    }

    # docker compose up -d only schedules the container. Prove that the exact
    # host endpoint used by ARQ workers can answer PING before launching them.
    Write-Host "Worker startup: waiting for Redis PING readiness..." -ForegroundColor Yellow
    if (-not $localModeEnabled -and -not (Wait-KaitRedisReady -RedisUrl $runtimeRedisUrl -TimeoutSec 90)) {
        $message = "Redis readiness gate failed. Workers were not started."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.worker_startup_gate"
        throw $message
    }

    # 2. Graph Worker(s)
    if (-not $localModeEnabled) {
    $existingGraphWorker = @(Find-KaitProcessByPattern -Patterns @("kait_os_main\.workers\.graph_worker\.WorkerSettings"))
    $graphIndexesToStart = @(1..$GraphWorkerCount)
    if ($existingGraphWorker.Count -gt 0) {
        $graphPids = @($existingGraphWorker | Select-Object -ExpandProperty ProcessId -Unique)
        if ($ReuseRunning) {
            Write-Host ("Graph Worker already running ({0}/{1}, PID: {2})" -f $graphPids.Count, $GraphWorkerCount, ($graphPids -join ", ")) -ForegroundColor DarkYellow
            $existingGraphIndexes = @(Get-KaitWorkerInstanceIndexes -Processes $existingGraphWorker -WorkerName "graph_worker")
            if ($existingGraphIndexes.Count -gt 0) {
                $graphIndexesToStart = @(Get-MissingKaitWorkerIndexes -TargetCount $GraphWorkerCount -ExistingIndexes $existingGraphIndexes)
                Write-Host ("Graph Worker indexed reuse: existing=[{0}], missing=[{1}]" -f ($existingGraphIndexes -join ", "), ($graphIndexesToStart -join ", ")) -ForegroundColor DarkYellow
            } elseif ($graphPids.Count -ge $GraphWorkerCount) {
                $graphIndexesToStart = @()
            } else {
                Write-Host "Graph Worker reuse state is ambiguous; not topping up indexed workers. Restart without -ReuseRunning to repair worker indices." -ForegroundColor Red
                $graphIndexesToStart = @()
            }
        } else {
            Write-Host ("Restarting Graph Worker(s) for visible debug terminal (PID: {0})" -f ($graphPids -join ", ")) -ForegroundColor Yellow
            $graphWorkerExactPattern = '^(?:"[^"]+"|\S+)\s+-m kait_os_main\.workers\.arq_worker_entrypoint kait_os_main\.workers\.graph_worker\.WorkerSettings\s*$'
            Stop-KaitManagedRoleProcesses -ProcessIds @($graphPids) -Label "graph_worker" -WrapperNamePatterns @("graph_worker_*") -ExactManagedCommandPattern $graphWorkerExactPattern | Out-Null
            Start-Sleep -Milliseconds 300
        }
    }
    foreach ($i in $graphIndexesToStart) {
        Write-Host ("Starting Graph Worker {0}/{1}..." -f $i, $GraphWorkerCount) -ForegroundColor Yellow
        $graphCmd = Get-GraphWorkerCommand -Index $i -Total $GraphWorkerCount
        Start-KaitProcess -Name ("graph_worker_{0}" -f $i) -WorkingDirectory $root -InlineCommand $graphCmd -PriorityClass $workerPriorityClass
        Wait-StartupStagger
    }
    } else {
        Write-Host "Local mode: graph workers skipped (in-process execution)." -ForegroundColor DarkYellow
    }

    # 3. Memory Worker(s)
    if (-not $localModeEnabled) {
    $existingMemoryWorker = @(Find-KaitProcessByPattern -Patterns @("kait_os_main\.workers\.memory_worker\.WorkerSettings"))
    if (-not $memoryRuntimeEnabled) {
        if ($existingMemoryWorker.Count -gt 0) {
            $memoryPids = @($existingMemoryWorker | Select-Object -ExpandProperty ProcessId -Unique)
            Write-Host ("Memory projection is disabled; stopping existing Memory Worker(s) (PID: {0})." -f ($memoryPids -join ", ")) -ForegroundColor Yellow
            $memoryWorkerExactPattern = '^(?:"[^"]+"|\S+)\s+-m kait_os_main\.workers\.arq_worker_entrypoint kait_os_main\.workers\.memory_worker\.WorkerSettings\s*$'
            Stop-KaitManagedRoleProcesses -ProcessIds @($memoryPids) -Label "memory_worker" -WrapperNamePatterns @("memory_worker_*") -ExactManagedCommandPattern $memoryWorkerExactPattern | Out-Null
        }
        Write-Host "Memory Worker: skipped (MemoryWorkerCount=0)." -ForegroundColor DarkYellow
    } else {
        $memoryIndexesToStart = @(1..$MemoryWorkerCount)
        if ($existingMemoryWorker.Count -gt 0) {
            $memoryPids = @($existingMemoryWorker | Select-Object -ExpandProperty ProcessId -Unique)
            if ($ReuseRunning) {
                Write-Host ("Memory Worker already running ({0}/{1}, PID: {2})" -f $memoryPids.Count, $MemoryWorkerCount, ($memoryPids -join ", ")) -ForegroundColor DarkYellow
                $existingMemoryIndexes = @(Get-KaitWorkerInstanceIndexes -Processes $existingMemoryWorker -WorkerName "memory_worker")
                if ($existingMemoryIndexes.Count -gt 0) {
                    $memoryIndexesToStart = @(Get-MissingKaitWorkerIndexes -TargetCount $MemoryWorkerCount -ExistingIndexes $existingMemoryIndexes)
                    Write-Host ("Memory Worker indexed reuse: existing=[{0}], missing=[{1}]" -f ($existingMemoryIndexes -join ", "), ($memoryIndexesToStart -join ", ")) -ForegroundColor DarkYellow
                } elseif ($memoryPids.Count -ge $MemoryWorkerCount) {
                    $memoryIndexesToStart = @()
                } else {
                    Write-Host "Memory Worker reuse state is ambiguous; not topping up indexed workers. Restart without -ReuseRunning to repair worker indices." -ForegroundColor Red
                    $memoryIndexesToStart = @()
                }
            } else {
                Write-Host ("Restarting Memory Worker(s) for visible debug terminal (PID: {0})" -f ($memoryPids -join ", ")) -ForegroundColor Yellow
                $memoryWorkerExactPattern = '^(?:"[^"]+"|\S+)\s+-m kait_os_main\.workers\.arq_worker_entrypoint kait_os_main\.workers\.memory_worker\.WorkerSettings\s*$'
                Stop-KaitManagedRoleProcesses -ProcessIds @($memoryPids) -Label "memory_worker" -WrapperNamePatterns @("memory_worker_*") -ExactManagedCommandPattern $memoryWorkerExactPattern | Out-Null
                Start-Sleep -Milliseconds 300
            }
        }
        foreach ($i in $memoryIndexesToStart) {
            Write-Host ("Starting Memory Worker {0}/{1}..." -f $i, $MemoryWorkerCount) -ForegroundColor Magenta
            $memoryCmd = Get-MemoryWorkerCommand -Index $i -Total $MemoryWorkerCount
            Start-KaitProcess -Name ("memory_worker_{0}" -f $i) -WorkingDirectory $root -InlineCommand $memoryCmd -PriorityClass $workerPriorityClass
            Wait-StartupStagger
        }
    }
    } else {
        Write-Host "Local mode: memory workers skipped (in-process execution)." -ForegroundColor DarkYellow
    }

    # Durable managed-restart completion belongs to the required successor cohort,
    # not to the optional desktop surfaces. Committing it here means a frontend or
    # Electron readiness failure can no longer leave the operation in
    # awaiting_successor while every required component is already durably ready.
    # That combination used to fence all new executions and had no contract path
    # out: ordinary start refused an active operation, and -ResumeManagedRestart
    # refused because successor evidence already existed (2026-12-08, op
    # e46b4d74 / admission_generation 145).
    if ($managedRestartEnabled) {
        $runtimeComponents = @("backend")
        $runtimeComponents += @(1..$GraphWorkerCount | ForEach-Object { "graph_worker:{0}" -f $_ })
        if ($MemoryWorkerCount -gt 0) {
            $runtimeComponents += @(1..$MemoryWorkerCount | ForEach-Object { "memory_worker:{0}" -f $_ })
        }
        Wait-KaitManagedRestartComponents -Components $runtimeComponents
        $launcherRecord = Invoke-KaitManagedRestartRuntime -Subcommand "record-component" -Component "launcher" -ActualProcessGeneration $launcherProcessGeneration -ProcessId $PID
        if ([string]$launcherRecord.operation_id -ne $ManagedRestartOperationId -or [string]$launcherRecord.component -ne "launcher") {
            throw "Managed-restart launcher component record returned conflicting identity."
        }
        $completion = Invoke-KaitManagedRestartRuntime -Subcommand "complete"
        if ([string]$completion.operation_id -ne $ManagedRestartOperationId -or
            [long]$completion.admission_generation -ne $ManagedRestartAdmissionGeneration -or
            [string]$completion.status -ne "completed" -or
            [string]::IsNullOrWhiteSpace([string]$completion.successor_evidence_digest)) {
            throw "Managed-restart completion was not durably completed with an authoritative successor aggregate."
        }
        # The backend handoff neither owns nor replaces optional surfaces.
        # The enclosing finally still saves only this run's slots and releases the mutex.
        Write-Host "Managed backend handoff completed. Studio, Desktop and mobile processes left in place." -ForegroundColor Green
        return
    }

    # 4. Frontend (Kait Studio)
    if ($productionProfileEnabled) {
        Write-Host "Production Studio: using prebuilt assets served by the backend; Vite is not started." -ForegroundColor Cyan
    } elseif (-not (Ensure-FrontendDependencies)) {
        $message = "Frontend dependencies are not ready. Skipping Frontend/Desktop startup."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.frontend_dependencies"
        return
    } else {
        $frontendPort = $FrontendPort
        $existingFrontend = @(Find-KaitProcessByPattern -Patterns @("kait_studio", "(npm|vite)"))
        if ($existingFrontend.Count -gt 0) {
        $frontendPids = @($existingFrontend | Select-Object -ExpandProperty ProcessId -Unique)
        if ($ReuseRunning) {
            Write-Host ("Frontend already running (PID: {0})" -f ($frontendPids -join ", ")) -ForegroundColor DarkYellow
        } else {
            Write-Host ("Restarting Frontend for visible debug terminal (PID: {0})" -f ($frontendPids -join ", ")) -ForegroundColor Yellow
            foreach ($targetPid in $frontendPids) {
                Stop-ProcessTree -ProcessId ([int]$targetPid) -Label "frontend" -ExpectedManagedWrapperNamePatterns @("frontend") | Out-Null
            }
            Start-Sleep -Milliseconds 300
            Write-Host "Starting Frontend (Kait Studio)..." -ForegroundColor Cyan
            $frontendCmd = Get-FrontendCommand
            Start-KaitProcess -Name "frontend" -WorkingDirectory $frontendDir -InlineCommand $frontendCmd
        }
        } else {
            $frontendListeners = Get-ListeningPids -Port $frontendPort
            if ($frontendListeners.Count -gt 0) {
                if ($ReuseRunning) {
                    Write-Host ("Port {0} already in use (PID: {1}). Reuse mode keeps it running." -f $frontendPort, ($frontendListeners -join ", ")) -ForegroundColor DarkYellow
                } else {
                    Write-Host ("Port {0} in use. Restarting listener(s) for visible debug terminal (PID: {1})" -f $frontendPort, ($frontendListeners -join ", ")) -ForegroundColor Yellow
                    foreach ($targetPid in $frontendListeners) {
                        Stop-ProcessTree -ProcessId ([int]$targetPid) -Label "frontend(port)" -ExpectedManagedWrapperNamePatterns @("frontend") | Out-Null
                    }
                    Start-Sleep -Milliseconds 300
                    Write-Host "Starting Frontend (Kait Studio)..." -ForegroundColor Cyan
                    $frontendCmd = Get-FrontendCommand
                    Start-KaitProcess -Name "frontend" -WorkingDirectory $frontendDir -InlineCommand $frontendCmd
                }
            } else {
                Write-Host "Starting Frontend (Kait Studio)..." -ForegroundColor Cyan
                $frontendCmd = Get-FrontendCommand
                Start-KaitProcess -Name "frontend" -WorkingDirectory $frontendDir -InlineCommand $frontendCmd
            }
        }
    }

    # 5. Desktop App (Electron)
    Write-Host "Waiting for Backend/Frontend..." -ForegroundColor Yellow
    $backendReady = Wait-ForUrl -Url "$backendUrl/health" -TimeoutSec 180
    $frontendReady = Wait-ForUrl -Url $frontendUrl -TimeoutSec 180

    if (-not $backendReady) {
        $message = "Backend not ready (timeout). Skipping Electron start."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.readiness"
        return
    }
    if (-not $frontendReady -and -not $productionProfileEnabled) {
        $frontendReady = Retry-KaitFrontendReadiness
    }
    if (-not $frontendReady) {
        $message = "Frontend not ready. Skipping Electron start."
        Write-Host $message -ForegroundColor Red
        Write-EngineProblemTraceRecord -Level "ERROR" -Message $message -Logger "Start-KAIT.readiness"
        return
    }

    Start-MobilePublicServer -Config $mobilePublicConfig
    Start-MobilePublicSupervisor -Config $mobilePublicConfig
    if ($mobilePublicConfig.enabled) {
        Write-Host ("Mobile public state: {0}" -f $mobileStateFile) -ForegroundColor Gray
        Write-Host ("Mobile public log: {0}" -f $mobileSupervisorLog) -ForegroundColor Gray
    }

    if ($NoDesktop) {
        Write-Host "Desktop startup skipped (-NoDesktop)." -ForegroundColor DarkYellow
    } else {
    $existingDesktop = @(Get-DesktopDevProcess)
    $desktopPids = @($existingDesktop | Select-Object -ExpandProperty ProcessId -Unique)
    if ($existingDesktop.Count -gt 0 -and $ReuseRunning) {
        Write-Host ("Desktop already running (PID: {0}). Skip duplicate start." -f ($desktopPids -join ", ")) -ForegroundColor DarkYellow
    } else {
        if ($existingDesktop.Count -gt 0) {
            # Stop the running Electron before `npm ci` restores kait_desktop: a live
            # Electron holds electron\dist DLLs open, so npm ci's unlink fails with
            # EPERM (-4048) after it has already deleted node_modules.
            Write-Host ("Restarting Desktop for visible debug terminal (PID: {0})" -f ($desktopPids -join ", ")) -ForegroundColor Yellow
            foreach ($targetPid in $desktopPids) {
                Stop-ProcessTree -ProcessId ([int]$targetPid) -Label "desktop" -ExpectedManagedWrapperNamePatterns @("desktop") | Out-Null
            }
            Start-Sleep -Milliseconds 300
        }
        if (-not (Ensure-DesktopDependencies)) {
            Write-Host "Desktop dependencies are not ready. Skipping Desktop startup." -ForegroundColor Red
        } else {
            Write-Host "Starting Desktop App..." -ForegroundColor Blue
            $desktopCmd = Get-DesktopCommand
            Start-KaitProcess -Name "desktop" -WorkingDirectory $desktopDir -InlineCommand $desktopCmd
        }
    }
    }

    Write-Host "All systems initiated." -ForegroundColor White
    Write-Host "Backend: $backendUrl"
    Write-Host "Frontend: $frontendUrl"
    Write-Host "Desktop: Running in tray/window"
    Write-Host ("State file: {0}" -f $stateFile) -ForegroundColor Gray
} finally {
    if ($launchStateOwnershipClaimed) {
        Save-LaunchState
    } else {
        Write-Host ("Launcher state file left untouched: this launch was refused before it owned any process slot ({0})." -f $stateFile) -ForegroundColor DarkYellow
    }
    if ($launchMutexAcquired) {
        try { $launchMutex.ReleaseMutex() } catch { }
    }
    $launchMutex.Dispose()
}
