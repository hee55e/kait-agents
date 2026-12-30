param(
    [Parameter(Mandatory = $true)][string]$Root,
    [string]$StartScript = "",
    [ValidateSet("Development", "Production")][string]$LaunchProfile = "Development",
    [ValidateRange(10, 600)][int]$PostgresAutoStartWaitSeconds = 240,
    [ValidateRange(1, 16)][int]$GraphWorkerCount = 2,
    [ValidateRange(1, 10000)][int]$GraphWorkerMaxJobs = 24,
    [ValidateRange(0, 16)][int]$MemoryWorkerCount = 1,
    [ValidateRange(1, 10000)][int]$MemoryWorkerMaxJobs = 4,
    [ValidateRange(1, 365)][int]$TraceRetentionDays = 14,
    [ValidateRange(128, 1048576)][int]$TraceRetentionMaxMB = 2048,
    [ValidateRange(1, 1048576)][int]$TraceMaxFileMB = 256,
    [ValidateRange(0, 10000)][int]$StartupStaggerMs = 750,
    [switch]$NoHotReload,
    [switch]$StreamingE2EDiagnostics,
    [switch]$UseUvicornReload,
    [switch]$EnableMobilePublic,
    [switch]$DisableMobilePublic,
    [switch]$AllowDockerPostgresFallback,
    [switch]$Execute,
    [switch]$AdminRestartSupervisor,
    [string]$OperationId = "",
    [string]$SupervisorClaimId = ""
)

$ErrorActionPreference = "Stop"
$Root = [System.IO.Path]::GetFullPath($Root)
$runtimeDir = Join-Path $Root ".kait-runtime"
$restartDir = Join-Path $runtimeDir "admin-restart"
$requestDir = Join-Path $restartDir "requests"
$receiptDir = Join-Path $restartDir "receipts"
$logDir = Join-Path $restartDir "logs"
$stateFile = Join-Path $runtimeDir "start-kait-state.json"
$backendPython = Join-Path $Root "kait_os_main\venv\Scripts\python.exe"
$dispatchLockPath = if ($env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_PATH) { [string]$env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_PATH } else { Join-Path $Root "kait_os_main\terminal\restart_dispatch.lock" }
$managedRuntimeModule = "kait_os_main.scripts.managed_restart_runtime"
$managedRequestSchema = "kait.managed_restart.supervisor_request.v2"
$managedReceiptSchema = "kait.managed_restart.supervisor_receipt.v2"
$managedOutcomeSchema = "kait.managed_restart.supervisor_outcome.v2"
$outcomePath = [string][Environment]::GetEnvironmentVariable("KAIT_ADMIN_RESTART_OUTCOME_PATH", "Process")
New-Item -ItemType Directory -Force -Path $requestDir, $receiptDir, $logDir | Out-Null

function Write-JsonAtomic {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][object]$Payload)
    $tempPath = "{0}.{1}.{2}.tmp" -f $Path, $PID, ([Guid]::NewGuid().ToString("N"))
    try {
        $json = $Payload | ConvertTo-Json -Depth 20
        $utf8WithoutBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllText($tempPath, $json, $utf8WithoutBom)
        # A concurrent reader (the requester polls the request projection every
        # 50 ms while it waits for supervisor acceptance) holds the destination
        # open for a few milliseconds; Move-Item -Force then fails with
        # ERROR_FILE_EXISTS ("파일이 이미 있으므로 만들 수 없습니다.") and killed the
        # supervisor before it recorded acceptance (2026-12-24, operation
        # c9f2af99). Retry the replace for a bounded window instead of treating
        # a transient sharing violation as a dispatch failure.
        $replaced = $false
        $lastReplaceError = $null
        for ($replaceAttempt = 0; $replaceAttempt -lt 40; $replaceAttempt++) {
            try {
                Move-Item -LiteralPath $tempPath -Destination $Path -Force -ErrorAction Stop
                $replaced = $true
                break
            } catch [System.IO.IOException] {
                $lastReplaceError = $_
                Start-Sleep -Milliseconds 50
            }
        }
        if (-not $replaced) { throw $lastReplaceError }
    } finally { Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue }
}

function Write-ManagedSupervisorOutcome {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("accepted", "definitive_pre_acceptance_rejection", "acceptance_unknown")][string]$Classification,
        [Parameter(Mandatory = $true)][string]$ExpectedOperationId,
        [string]$ExpectedClaimId = "",
        [Parameter(Mandatory = $true)][object]$Evidence
    )
    if ([string]::IsNullOrWhiteSpace($outcomePath)) { throw "KAIT_ADMIN_RESTART_OUTCOME_PATH is missing." }
    $payload = [ordered]@{ schema_version = $managedOutcomeSchema; classification = $Classification; operation_id = $ExpectedOperationId; evidence = $Evidence }
    if (-not [string]::IsNullOrWhiteSpace($ExpectedClaimId)) { $payload.supervisor_claim_id = $ExpectedClaimId }
    Write-JsonAtomic -Path $outcomePath -Payload $payload
}

function Quote-NativeArgument {
    param([Parameter(Mandatory = $true)][string]$Value)
    return '"' + ($Value -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
}

function ConvertTo-CanonicalNode {
    # Diagnostics legitimately carry null, empty-string and empty-array leaves.
    # A bare Mandatory parameter rejects all three and would turn a post-launcher
    # failure report into a binding error, leaving the durable fence unrecorded.
    param([Parameter(Mandatory = $true)][AllowNull()][AllowEmptyString()][AllowEmptyCollection()]$Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [string] -or $Value -is [bool] -or $Value -is [byte] -or $Value -is [int16] -or $Value -is [int32] -or $Value -is [int64] -or $Value -is [decimal] -or $Value -is [double]) { return $Value }
    if ($Value -is [System.Collections.IDictionary]) {
        $ordered = [ordered]@{}
        foreach ($key in @($Value.Keys | ForEach-Object { [string]$_ } | Sort-Object)) { $ordered[$key] = ConvertTo-CanonicalNode -Value $Value[$key] }
        return [PSCustomObject]$ordered
    }
    if ($Value -is [PSCustomObject]) {
        $ordered = [ordered]@{}
        foreach ($property in @($Value.PSObject.Properties | Sort-Object Name)) { $ordered[$property.Name] = ConvertTo-CanonicalNode -Value $property.Value }
        return [PSCustomObject]$ordered
    }
    # The unary comma keeps an empty array an array instead of unrolling it to null.
    if ($Value -is [System.Collections.IEnumerable]) { return ,@($Value | ForEach-Object { ConvertTo-CanonicalNode -Value $_ }) }
    throw ("Unsupported canonical JSON value type: {0}" -f $Value.GetType().FullName)
}

function ConvertTo-CanonicalJson {
    param([Parameter(Mandatory = $true)][AllowNull()][AllowEmptyString()][AllowEmptyCollection()]$Value)
    return (ConvertTo-CanonicalNode -Value $Value) | ConvertTo-Json -Compress -Depth 20
}

function Assert-ManagedUuid {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse($Value, [ref]$parsed) -or $parsed -eq [Guid]::Empty) { throw ("Managed-restart v2 {0} must be a non-empty UUID." -f $Name) }
    return $parsed.ToString("D")
}

function Assert-ManagedDigest {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    $normalized = $Value.Trim().ToLowerInvariant()
    if ($normalized -notmatch '^[0-9a-f]{64}$') { throw ("Managed-restart v2 {0} must be a lowercase SHA-256 digest." -f $Name) }
    return $normalized
}

function Assert-ManagedSafeId {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    if ($Value -notmatch '^[A-Za-z0-9._:-]{1,200}$') { throw ("Managed-restart v2 {0} has an unsafe format." -f $Name) }
    return $Value
}

function ConvertFrom-ManagedJsonObject {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Value)
    try { $parsed = $Value | ConvertFrom-Json -ErrorAction Stop } catch { throw ("Managed-restart v2 {0} is not valid JSON." -f $Name) }
    if ($null -eq $parsed -or -not ($parsed -is [PSCustomObject])) { throw ("Managed-restart v2 {0} must be a JSON object." -f $Name) }
    return $parsed
}

function Get-ManagedEnvelopeFromEnvironment {
    $names = [ordered]@{
        operation_id = "KAIT_MANAGED_RESTART_OPERATION_ID"
        admission_generation = "KAIT_MANAGED_RESTART_ADMISSION_GENERATION"
        dispatch_id = "KAIT_MANAGED_RESTART_DISPATCH_ID"
        dispatch_binding_digest = "KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST"
        challenge = "KAIT_MANAGED_RESTART_CHALLENGE"
        predecessor_launcher_cohort_generation = "KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION"
        successor_launcher_cohort_generation = "KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION"
        requirement_digest = "KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST"
        expected_schema_revision = "KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION"
        launcher_run_id = "KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID"
        topology = "KAIT_MANAGED_RESTART_TOPOLOGY_JSON"
    }
    $raw = [ordered]@{}
    $provided = 0
    foreach ($entry in $names.GetEnumerator()) {
        $value = [Environment]::GetEnvironmentVariable($entry.Value, "Process")
        if (-not [string]::IsNullOrWhiteSpace($value)) { $provided++ }
        $raw[$entry.Key] = [string]$value
    }
    if ($provided -eq 0) { throw "Managed-restart v2 envelope is absent. The supervisor helper is managed-only." }
    if ($provided -ne $names.Count) { throw ("Managed-restart v2 envelope is partial or conflicting; all {0} fields are required." -f $names.Count) }
    if ($raw.admission_generation -notmatch '^[1-9][0-9]{0,18}$') { throw "Managed-restart v2 admission_generation must be a positive integer." }
    return [ordered]@{
        operation_id = Assert-ManagedUuid -Name "operation_id" -Value $raw.operation_id
        admission_generation = [long]$raw.admission_generation
        dispatch_id = Assert-ManagedUuid -Name "dispatch_id" -Value $raw.dispatch_id
        dispatch_binding_digest = Assert-ManagedDigest -Name "dispatch_binding_digest" -Value $raw.dispatch_binding_digest
        challenge = Assert-ManagedSafeId -Name "challenge" -Value $raw.challenge
        predecessor_launcher_cohort_generation = Assert-ManagedUuid -Name "predecessor launcher generation" -Value $raw.predecessor_launcher_cohort_generation
        successor_launcher_cohort_generation = Assert-ManagedUuid -Name "successor launcher generation" -Value $raw.successor_launcher_cohort_generation
        requirement_digest = Assert-ManagedDigest -Name "requirement_digest" -Value $raw.requirement_digest
        expected_schema_revision = Assert-ManagedSafeId -Name "expected schema revision" -Value $raw.expected_schema_revision
        launcher_run_id = Assert-ManagedSafeId -Name "launcher_run_id" -Value $raw.launcher_run_id
        topology = ConvertFrom-ManagedJsonObject -Name "launch topology" -Value $raw.topology
    }
}

function Assert-LaunchTopologyMatchesParameters {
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
        if ([string]$observed[$entry.Key] -cne [string]$entry.Value) { throw ("Managed-restart v2 topology conflicts with launcher parameter {0}." -f $entry.Key) }
    }
    $expectedComponents = @("backend", "launcher")
    $expectedComponents += @(1..$GraphWorkerCount | ForEach-Object { "graph_worker:{0}" -f $_ })
    if ($MemoryWorkerCount -gt 0) { $expectedComponents += @(1..$MemoryWorkerCount | ForEach-Object { "memory_worker:{0}" -f $_ }) }
    $expectedComponents = @($expectedComponents | Sort-Object)
    $observedComponents = @($Topology.PSObject.Properties["required_components"].Value | ForEach-Object { [string]$_ } | Sort-Object)
    if ((ConvertTo-CanonicalJson -Value $observedComponents) -cne (ConvertTo-CanonicalJson -Value $expectedComponents)) {
        throw "Managed-restart v2 topology required_components conflict with launcher parameters."
    }
}

function Get-LaunchContract {
    return [ordered]@{
        start_script = $StartScript; launch_profile = $LaunchProfile; postgres_auto_start_wait_seconds = $PostgresAutoStartWaitSeconds
        graph_worker_count = $GraphWorkerCount; graph_worker_max_jobs = $GraphWorkerMaxJobs; memory_worker_count = $MemoryWorkerCount; memory_worker_max_jobs = $MemoryWorkerMaxJobs
        trace_retention_days = $TraceRetentionDays; trace_retention_max_mb = $TraceRetentionMaxMB; trace_max_file_mb = $TraceMaxFileMB
        startup_stagger_ms = $StartupStaggerMs
        no_hot_reload = [bool]$NoHotReload; streaming_e2e_diagnostics = [bool]$StreamingE2EDiagnostics; use_uvicorn_reload = [bool]$UseUvicornReload
        enable_mobile_public = [bool]$EnableMobilePublic; disable_mobile_public = [bool]$DisableMobilePublic; allow_docker_postgres_fallback = [bool]$AllowDockerPostgresFallback
    }
}

function Get-IdentityProjection {
    param([Parameter(Mandatory = $true)]$Envelope)
    return [ordered]@{
        operation_id = $Envelope.operation_id; admission_generation = $Envelope.admission_generation; dispatch_id = $Envelope.dispatch_id
        dispatch_binding_digest = $Envelope.dispatch_binding_digest; challenge = $Envelope.challenge
        predecessor_launcher_cohort_generation = $Envelope.predecessor_launcher_cohort_generation; successor_launcher_cohort_generation = $Envelope.successor_launcher_cohort_generation
        requirement_digest = $Envelope.requirement_digest; expected_schema_revision = $Envelope.expected_schema_revision
        launcher_run_id = $Envelope.launcher_run_id; topology = $Envelope.topology
    }
}

function Set-ManagedRuntimeEnvironment {
    param([Parameter(Mandatory = $true)]$Envelope)
    $env:KAIT_MANAGED_RESTART_OPERATION_ID = [string]$Envelope.operation_id
    $env:KAIT_MANAGED_RESTART_ADMISSION_GENERATION = [string]$Envelope.admission_generation
    $env:KAIT_MANAGED_RESTART_DISPATCH_ID = [string]$Envelope.dispatch_id
    $env:KAIT_MANAGED_RESTART_DISPATCH_BINDING_DIGEST = [string]$Envelope.dispatch_binding_digest
    $env:KAIT_MANAGED_RESTART_CHALLENGE = [string]$Envelope.challenge
    $env:KAIT_MANAGED_RESTART_PREDECESSOR_LAUNCHER_COHORT_GENERATION = [string]$Envelope.predecessor_launcher_cohort_generation
    $env:KAIT_MANAGED_RESTART_SUCCESSOR_LAUNCHER_COHORT_GENERATION = [string]$Envelope.successor_launcher_cohort_generation
    $env:KAIT_MANAGED_RESTART_REQUIREMENT_DIGEST = [string]$Envelope.requirement_digest
    $env:KAIT_MANAGED_RESTART_EXPECTED_SCHEMA_REVISION = [string]$Envelope.expected_schema_revision
    $env:KAIT_MANAGED_RESTART_LAUNCHER_RUN_ID = [string]$Envelope.launcher_run_id
    $env:KAIT_MANAGED_RESTART_TOPOLOGY_JSON = ConvertTo-CanonicalJson -Value $Envelope.topology
}

function Invoke-ManagedRuntimeCli {
    param(
        [Parameter(Mandatory = $true)]$Envelope,
        [Parameter(Mandatory = $true)][ValidateSet("verify-operation", "verify-component", "record-component", "complete", "fail-before-launcher-invocation", "mark-post-launcher-unverified", "settle-post-launcher-unverified")][string]$Subcommand,
        [string]$Component = "",
        $Diagnostics = $null,
        [int]$LauncherExitCode = -1
    )
    if (-not (Test-Path -LiteralPath $backendPython)) { throw "Managed-restart runtime Python not found." }
    Set-ManagedRuntimeEnvironment -Envelope $Envelope
    $args = @("-m", $managedRuntimeModule, $Subcommand)
    if ($Component) { $args += @("--component", $Component) }
    if ($Subcommand -ceq "mark-post-launcher-unverified") {
        if ($null -eq $Diagnostics) {
            throw "Managed-restart post-launcher diagnostics are required."
        }
        $diagnosticsJson = ConvertTo-CanonicalJson -Value $Diagnostics
    }
    $stdoutPath = $null
    $stderrPath = $null
    $diagnosticsPath = $null
    try {
        $stdoutPath = [System.IO.Path]::GetTempFileName()
        $stderrPath = [System.IO.Path]::GetTempFileName()
        if ($Subcommand -ceq "mark-post-launcher-unverified") {
            # Windows PowerShell 5.1 strips quotes from native JSON arguments.
            $diagnosticsPath = [System.IO.Path]::GetTempFileName()
            [System.IO.File]::WriteAllText($diagnosticsPath, $diagnosticsJson)
            $args += @("--launcher-exit-code", [string]$LauncherExitCode, "--diagnostics-json-file", $diagnosticsPath)
        }
        $runtimeErrorActionPreference = $ErrorActionPreference
        try {
            # PS5.1 also wraps native stderr redirected to a file. Observe the
            # settled CLI exit/JSON, not a warning line, as verification input.
            $ErrorActionPreference = "Continue"
            & $backendPython @args 1> $stdoutPath 2> $stderrPath
            $exitCode = [int]$LASTEXITCODE
        } finally {
            $ErrorActionPreference = $runtimeErrorActionPreference
        }
        $stdout = [System.IO.File]::ReadAllText($stdoutPath)
        $stderr = [System.IO.File]::ReadAllText($stderrPath)
    } finally {
        foreach ($tempPath in @($stdoutPath, $stderrPath, $diagnosticsPath)) {
            if ($tempPath) {
                Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
            }
        }
    }
    if ($exitCode -ne 0) {
        $detail = if ([string]::IsNullOrWhiteSpace($stderr)) { $stdout.Trim() } else { $stderr.Trim() }
        throw ("Managed-restart runtime {0} failed closed with exit code {1}: {2}" -f $Subcommand, $exitCode, $detail)
    }
    try { $result = ($stdout.Trim() | ConvertFrom-Json -ErrorAction Stop) } catch { throw ("Managed-restart runtime {0} returned invalid JSON." -f $Subcommand) }
    if ($null -eq $result -or $result.ok -ne $true) { throw ("Managed-restart runtime {0} did not return ok=true." -f $Subcommand) }
    return $result
}

function Assert-OperationVerification {
    param([Parameter(Mandatory = $true)]$Envelope, [Parameter(Mandatory = $true)]$Verification)
    foreach ($field in @("operation_id", "admission_generation", "dispatch_id", "dispatch_binding_digest", "challenge", "predecessor_launcher_cohort_generation", "successor_launcher_cohort_generation", "requirement_digest", "expected_schema_revision", "launcher_run_id")) {
        if ([string]$Verification.$field -cne [string]$Envelope[$field]) { throw ("Managed-restart verify-operation identity mismatch: {0}." -f $field) }
    }
    if ((ConvertTo-CanonicalJson -Value $Verification.topology) -cne (ConvertTo-CanonicalJson -Value $Envelope.topology)) { throw "Managed-restart verify-operation topology mismatch." }
    if ([string]$Verification.status -notin @("awaiting_successor", "completed")) { throw "Managed-restart verify-operation returned an invalid durable status." }
    $required = @($Verification.required_components)
    if ($required.Count -eq 0 -or @($required | Where-Object { [string]::IsNullOrWhiteSpace([string]$_) }).Count -gt 0) { throw "Managed-restart verify-operation returned invalid required components." }
}


function Wait-ForManagedOperationVerification {
    param(
        [Parameter(Mandatory = $true)]$Envelope,
        [ValidateRange(1, 120)][int]$TimeoutSec = 30,
        [ValidateRange(25, 5000)][int]$DelayMs = 100
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $lastError = "managed restart operation was not yet observable"
    while ((Get-Date) -lt $deadline) {
        try {
            $verification = Invoke-ManagedRuntimeCli -Envelope $Envelope -Subcommand "verify-operation"
            Assert-OperationVerification -Envelope $Envelope -Verification $verification
            return $verification
        } catch {
            $lastError = $_.Exception.Message
            Start-Sleep -Milliseconds $DelayMs
        }
    }
    throw ("Managed-restart durable awaiting_successor/completed state was not observed before timeout: {0}" -f $lastError)
}

function Assert-AndReleaseDispatchLock {
    param([Parameter(Mandatory = $true)][string]$ExpectedToken, [Parameter(Mandatory = $true)][string]$ExpectedOperationId)
    if ([string]::IsNullOrWhiteSpace($ExpectedToken)) { throw "KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN is missing." }
    if (-not (Test-Path -LiteralPath $dispatchLockPath)) { throw "Managed-restart dispatch lock is missing." }
    $lock = Get-Content -LiteralPath $dispatchLockPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
    if ([string]$lock.token -cne $ExpectedToken -or [string]$lock.operation_id -cne $ExpectedOperationId) { throw "Managed-restart dispatch lock identity mismatch." }
    Remove-Item -LiteralPath $dispatchLockPath -Force -ErrorAction Stop
}

function Test-ProcessAlive { param([int]$ProcessId); if ($ProcessId -le 0) { return $false }; return $null -ne (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) }
function Wait-ForUrl {
    param([Parameter(Mandatory = $true)][string]$Url, [int]$TimeoutSec = 120, [int]$DelayMs = 500)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        try { $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3; if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 400) { return [ordered]@{ ok = $true; status_code = [int]$response.StatusCode; url = $Url } } } catch { }
        Start-Sleep -Milliseconds $DelayMs
    }
    return [ordered]@{ ok = $false; status_code = 0; url = $Url; error = "timeout" }
}

function Get-ForwardedSwitchArgumentsFromContract {
    param([Parameter(Mandatory = $true)]$Contract)
    $arguments = New-Object System.Collections.Generic.List[string]
    foreach ($entry in @(@{ Name = "NoHotReload"; Enabled = [bool]$Contract.no_hot_reload }, @{ Name = "StreamingE2EDiagnostics"; Enabled = [bool]$Contract.streaming_e2e_diagnostics }, @{ Name = "UseUvicornReload"; Enabled = [bool]$Contract.use_uvicorn_reload }, @{ Name = "EnableMobilePublic"; Enabled = [bool]$Contract.enable_mobile_public }, @{ Name = "DisableMobilePublic"; Enabled = [bool]$Contract.disable_mobile_public }, @{ Name = "AllowDockerPostgresFallback"; Enabled = [bool]$Contract.allow_docker_postgres_fallback })) { if ($entry.Enabled) { $arguments.Add(("-{0}" -f $entry.Name)) | Out-Null } }
    return @($arguments)
}

function ConvertFrom-WindowsCommandLine {
    param([Parameter(Mandatory = $true)][string]$CommandLine)
    if (-not ("KaitManagedRestart.NativeCommandLine" -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;

namespace KaitManagedRestart {
    public static class NativeCommandLine {
        [DllImport("shell32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern IntPtr CommandLineToArgvW(string commandLine, out int argumentCount);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr LocalFree(IntPtr memory);

        public static string[] Split(string commandLine) {
            int argumentCount;
            IntPtr argv = CommandLineToArgvW(commandLine, out argumentCount);
            if (argv == IntPtr.Zero) {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            try {
                string[] arguments = new string[argumentCount];
                for (int index = 0; index < argumentCount; index++) {
                    IntPtr value = Marshal.ReadIntPtr(argv, index * IntPtr.Size);
                    arguments[index] = Marshal.PtrToStringUni(value);
                }
                return arguments;
            } finally {
                LocalFree(argv);
            }
        }
    }
}
'@ -ErrorAction Stop
    }
    return @([KaitManagedRestart.NativeCommandLine]::Split($CommandLine))
}

function Test-ExactPositiveProcessIdValue {
    param(
        [AllowNull()]$Value,
        [int]$ExpectedProcessId = 0
    )
    if ($null -eq $Value -or $Value.GetType() -ne [int32]) { return $false }
    $processIdValue = [int]$Value
    if ($processIdValue -le 0) { return $false }
    return ($ExpectedProcessId -le 0 -or $processIdValue -eq $ExpectedProcessId)
}

function Test-ExactSupervisorProcessOwnership {
    param(
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [Parameter(Mandatory = $true)][string]$ExpectedOperationId,
        [Parameter(Mandatory = $true)][string]$ExpectedClaimId,
        [Parameter(Mandatory = $true)][string]$ExpectedScriptPath
    )
    if ($ProcessId -le 0) { return $false }
    try {
        $process = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $ProcessId) -ErrorAction Stop
        if ($null -eq $process) { return $false }
        $arguments = @(ConvertFrom-WindowsCommandLine -CommandLine ([string]$process.CommandLine))
        if ($arguments.Count -lt 8) { return $false }
        $executableName = [System.IO.Path]::GetFileName([string]$arguments[0])
        if ($executableName -ine "powershell.exe") { return $false }

        $fileCount = 0; $executeCount = 0; $supervisorCount = 0; $operationCount = 0; $claimCount = 0
        $fileIndex = -1; $executeIndex = -1; $supervisorIndex = -1; $operationIndex = -1; $claimIndex = -1
        for ($index = 1; $index -lt $arguments.Count; $index++) {
            $token = [string]$arguments[$index]
            if ($token -ieq "--%" -or $token -ieq "-Command" -or $token -ieq "-EncodedCommand" -or $token -ieq "-EncodedArguments") { return $false }
            if ($token -ieq "-File") { $fileCount++; $fileIndex = $index; continue }
            if ($token -ieq "-Execute") { $executeCount++; $executeIndex = $index; continue }
            if ($token -ieq "-AdminRestartSupervisor") { $supervisorCount++; $supervisorIndex = $index; continue }
            if ($token -ieq "-OperationId") { $operationCount++; $operationIndex = $index; continue }
            if ($token -ieq "-SupervisorClaimId") { $claimCount++; $claimIndex = $index; continue }
        }
        if ($fileCount -ne 1 -or $executeCount -ne 1 -or $supervisorCount -ne 1 -or $operationCount -ne 1 -or $claimCount -ne 1) { return $false }
        $scriptIndex = $fileIndex + 1
        if (
            $fileIndex -lt 1 -or
            $scriptIndex -ge $arguments.Count -or
            $executeIndex -le $scriptIndex -or
            $supervisorIndex -le $scriptIndex -or
            $operationIndex -le $scriptIndex -or
            $claimIndex -le $scriptIndex -or
            $operationIndex + 1 -ge $arguments.Count -or
            $claimIndex + 1 -ge $arguments.Count
        ) { return $false }
        $observedScriptPath = [string]$arguments[$scriptIndex]
        $observedOperationId = [string]$arguments[$operationIndex + 1]
        $observedClaimId = [string]$arguments[$claimIndex + 1]
        $expectedFullPath = [System.IO.Path]::GetFullPath($ExpectedScriptPath)
        $observedFullPath = [System.IO.Path]::GetFullPath($observedScriptPath)
        return (
            $observedFullPath -ieq $expectedFullPath -and
            $observedOperationId -ceq $ExpectedOperationId -and
            $observedClaimId -ceq $ExpectedClaimId
        )
    } catch { return $false }
}

function Test-ExactCompletedSupervisorReceipt {
    param(
        [Parameter(Mandatory = $true)]$Request,
        [Parameter(Mandatory = $true)]$ExpectedIdentity,
        [Parameter(Mandatory = $true)][string]$ExpectedReceiptPath
    )
    if (-not (Test-Path -LiteralPath $ExpectedReceiptPath)) { return $false }
    try {
        $receipt = Get-Content -LiteralPath $ExpectedReceiptPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        return (
            [string]$receipt.schema_version -ceq $managedReceiptSchema -and
            [string]$receipt.status -ceq "completed" -and
            $receipt.success -eq $true -and
            (Test-ExactPositiveProcessIdValue -Value $Request.supervisor_pid) -and
            (Test-ExactPositiveProcessIdValue -Value $receipt.supervisor_pid -ExpectedProcessId ([int]$Request.supervisor_pid)) -and
            (ConvertTo-CanonicalJson -Value $receipt.identity) -ceq (ConvertTo-CanonicalJson -Value $ExpectedIdentity)
        )
    } catch { return $false }
}

function Test-ExactSupervisorAcceptance {
    param(
        [Parameter(Mandatory = $true)]$Request,
        [Parameter(Mandatory = $true)]$ExpectedIdentity,
        [Parameter(Mandatory = $true)][string]$ExpectedReceiptPath
    )
    $claim = [string]$Request.supervisor_claim_id
    $claimGuid = [Guid]::Empty
    $acceptedAt = [DateTimeOffset]::MinValue
    $pidValue = 0
    if (-not [Guid]::TryParse($claim, [ref]$claimGuid) -or $claimGuid -eq [Guid]::Empty) { return $false }
    if (-not (Test-ExactPositiveProcessIdValue -Value $Request.supervisor_pid)) { return $false }
    $pidValue = [int]$Request.supervisor_pid
    if (-not [DateTimeOffset]::TryParse([string]$Request.supervisor_accepted_at, [ref]$acceptedAt)) { return $false }
    $acceptance = $Request.supervisor_acceptance
    if (
        $null -eq $acceptance -or
        [string]$acceptance.operation_id -cne [string]$ExpectedIdentity.operation_id -or
        [string]$acceptance.supervisor_claim_id -cne $claim -or
        -not (Test-ExactPositiveProcessIdValue -Value $acceptance.supervisor_pid -ExpectedProcessId $pidValue) -or
        $acceptance.owner_verified -ne $true -or
        $acceptance.child_authored -ne $true
    ) { return $false }
    $status = [string]$Request.status
    if ($status -ceq "completed") {
        return Test-ExactCompletedSupervisorReceipt -Request $Request -ExpectedIdentity $ExpectedIdentity -ExpectedReceiptPath $ExpectedReceiptPath
    }
    if ($status -cnotin @("dispatched", "waiting_for_requester_exit", "launching")) { return $false }
    return Test-ExactSupervisorProcessOwnership -ProcessId $pidValue -ExpectedOperationId ([string]$ExpectedIdentity.operation_id) -ExpectedClaimId $claim -ExpectedScriptPath $PSCommandPath
}

function Get-ManagedRequestReplayDecision {
    param(
        [Parameter(Mandatory = $true)]$Request,
        [Parameter(Mandatory = $true)]$ExpectedIdentity,
        [Parameter(Mandatory = $true)][string]$ExpectedReceiptPath
    )
    $status = [string]$Request.status
    if ($status -cin @("dispatch_failed", "failed")) {
        throw ("Managed-restart replay rejects terminal failure status: {0}." -f $status)
    }
    if ($status -ceq "accepted") { return "claim" }
    if ($status -ceq "dispatching") {
        throw "Managed-restart replay is ambiguous while supervisor dispatch ownership is being claimed."
    }
    if ($status -cin @("dispatched", "waiting_for_requester_exit", "launching", "completed")) {
        if (-not (Test-ExactSupervisorAcceptance -Request $Request -ExpectedIdentity $ExpectedIdentity -ExpectedReceiptPath $ExpectedReceiptPath)) {
            throw "Managed-restart replay lacks exact supervisor acceptance evidence."
        }
        return "accept"
    }
    throw ("Managed-restart replay rejects unknown request status: {0}." -f $status)
}

function Claim-ManagedSupervisorDispatch {
    param(
        [Parameter(Mandatory = $true)]$Request,
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ClaimPath
    )
    if ([string]$Request.status -cne "accepted") {
        throw "Managed-restart accepted request changed before supervisor dispatch claim."
    }
    $claimId = [Guid]::NewGuid().ToString("D")
    $claimedAt = (Get-Date).ToUniversalTime().ToString("o")
    $claimStream = $null
    try {
        try {
            $claimStream = [System.IO.File]::Open($ClaimPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
        } catch [System.IO.IOException] {
            throw "Managed-restart accepted request dispatch claim is ambiguous."
        }
        $claimPayload = [ordered]@{ operation_id = [string]$Request.identity.operation_id; supervisor_claim_id = $claimId; claimed_at = $claimedAt; claimant_pid = $PID }
        $claimBytes = [System.Text.Encoding]::UTF8.GetBytes(($claimPayload | ConvertTo-Json -Compress -Depth 5))
        $claimStream.Write($claimBytes, 0, $claimBytes.Length)
        $claimStream.Flush($true)
        $claimStream.Dispose(); $claimStream = $null

        $Request.status = "dispatching"
        $Request | Add-Member -NotePropertyName supervisor_claim_id -NotePropertyValue $claimId -Force
        $Request | Add-Member -NotePropertyName dispatch_claimed_at -NotePropertyValue $claimedAt -Force
        Write-JsonAtomic -Path $Path -Payload $Request
        $claimed = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        if ([string]$claimed.status -cne "dispatching" -or [string]$claimed.supervisor_claim_id -cne $claimId) {
            throw "Managed-restart supervisor dispatch claim is ambiguous."
        }
        return $claimed
    } catch {
        if ($null -ne $claimStream) { $claimStream.Dispose() }
        if (Test-Path -LiteralPath $ClaimPath) {
            try {
                $observedClaim = Get-Content -LiteralPath $ClaimPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
                if ([string]$observedClaim.supervisor_claim_id -ceq $claimId) { Remove-Item -LiteralPath $ClaimPath -Force -ErrorAction SilentlyContinue }
            } catch { }
        }
        throw
    }
}

function Test-ExactObservedSupervisorAcceptance {
    param(
        [Parameter(Mandatory = $true)]$Observed,
        [Parameter(Mandatory = $true)][string]$ExpectedOperationId,
        [Parameter(Mandatory = $true)][string]$ExpectedClaimId,
        [Parameter(Mandatory = $true)][int]$ExpectedProcessId
    )
    $acceptedAt = [DateTimeOffset]::MinValue
    $acceptance = $Observed.supervisor_acceptance
    if ($ExpectedProcessId -le 0) { return $false }
    if ([string]$Observed.identity.operation_id -cne $ExpectedOperationId) { return $false }
    if ([string]$Observed.supervisor_claim_id -cne $ExpectedClaimId) { return $false }
    if (-not (Test-ExactPositiveProcessIdValue -Value $Observed.supervisor_pid -ExpectedProcessId $ExpectedProcessId)) { return $false }
    if (-not [DateTimeOffset]::TryParse([string]$Observed.supervisor_accepted_at, [ref]$acceptedAt)) { return $false }
    if ($null -eq $acceptance) { return $false }
    if ([string]$acceptance.operation_id -cne $ExpectedOperationId) { return $false }
    if ([string]$acceptance.supervisor_claim_id -cne $ExpectedClaimId) { return $false }
    if (-not (Test-ExactPositiveProcessIdValue -Value $acceptance.supervisor_pid -ExpectedProcessId $ExpectedProcessId)) { return $false }
    if ($acceptance.owner_verified -ne $true -or $acceptance.child_authored -ne $true) { return $false }
    return ([string]$Observed.status -cin @("dispatched", "waiting_for_requester_exit", "launching", "completed"))
}

function Test-ExactObservedSupervisorRejection {
    param(
        [Parameter(Mandatory = $true)]$Observed,
        [Parameter(Mandatory = $true)][string]$ExpectedOperationId,
        [Parameter(Mandatory = $true)][string]$ExpectedClaimId,
        [Parameter(Mandatory = $true)][int]$ExpectedProcessId
    )
    $rejection = $Observed.supervisor_rejection
    if ($ExpectedProcessId -le 0) { return $false }
    if ([string]$Observed.identity.operation_id -cne $ExpectedOperationId) { return $false }
    if ([string]$Observed.status -cne "dispatch_failed") { return $false }
    if ([string]$Observed.supervisor_claim_id -cne $ExpectedClaimId) { return $false }
    if (-not (Test-ExactPositiveProcessIdValue -Value $Observed.supervisor_pid -ExpectedProcessId $ExpectedProcessId)) { return $false }
    if ($null -eq $rejection) { return $false }
    if ([string]$rejection.operation_id -cne $ExpectedOperationId) { return $false }
    if ([string]$rejection.supervisor_claim_id -cne $ExpectedClaimId) { return $false }
    if (-not (Test-ExactPositiveProcessIdValue -Value $rejection.supervisor_pid -ExpectedProcessId $ExpectedProcessId)) { return $false }
    if ([string]$rejection.reason -cne "exact_process_ownership_unproven") { return $false }
    return ($rejection.child_authored -eq $true -and $rejection.pre_acceptance -eq $true)
}

function Get-ExactObservedSupervisorDecision {
    param(
        [Parameter(Mandatory = $true)]$Observed,
        [Parameter(Mandatory = $true)][string]$ExpectedOperationId,
        [Parameter(Mandatory = $true)][string]$ExpectedClaimId,
        [Parameter(Mandatory = $true)][int]$ExpectedProcessId
    )
    if (Test-ExactObservedSupervisorAcceptance -Observed $Observed -ExpectedOperationId $ExpectedOperationId -ExpectedClaimId $ExpectedClaimId -ExpectedProcessId $ExpectedProcessId) {
        return [ordered]@{ classification = "accepted"; request = $Observed }
    }
    if (Test-ExactObservedSupervisorRejection -Observed $Observed -ExpectedOperationId $ExpectedOperationId -ExpectedClaimId $ExpectedClaimId -ExpectedProcessId $ExpectedProcessId) {
        return [ordered]@{ classification = "definitive_pre_acceptance_rejection"; request = $Observed }
    }
    return $null
}

function Get-SupervisorAcceptanceOutcomeEvidence {
    param([Parameter(Mandatory = $true)]$Request, [Parameter(Mandatory = $true)][bool]$Replay)
    $rawRequest = ConvertTo-CanonicalNode -Value $Request
    return [ordered]@{
        raw_request = $rawRequest
        child_authored = [bool]$rawRequest.supervisor_acceptance.child_authored
        owner_verified = [bool]$rawRequest.supervisor_acceptance.owner_verified
        request_status = [string]$rawRequest.status
        request_operation_id = [string]$rawRequest.identity.operation_id
        request_supervisor_claim_id = [string]$rawRequest.supervisor_claim_id
        supervisor_pid = [int]$rawRequest.supervisor_pid
        supervisor_accepted_at = [string]$rawRequest.supervisor_accepted_at
        acceptance = [ordered]@{
            operation_id = [string]$rawRequest.supervisor_acceptance.operation_id
            supervisor_claim_id = [string]$rawRequest.supervisor_acceptance.supervisor_claim_id
            supervisor_pid = [int]$rawRequest.supervisor_acceptance.supervisor_pid
            owner_verified = [bool]$rawRequest.supervisor_acceptance.owner_verified
            child_authored = [bool]$rawRequest.supervisor_acceptance.child_authored
        }
        replay = $Replay
    }
}

function Get-SupervisorRejectionOutcomeEvidence {
    param([Parameter(Mandatory = $true)]$Request)
    $rawRequest = ConvertTo-CanonicalNode -Value $Request
    return [ordered]@{
        raw_request = $rawRequest
        child_authored = [bool]$rawRequest.supervisor_rejection.child_authored
        pre_acceptance = [bool]$rawRequest.supervisor_rejection.pre_acceptance
        request_status = [string]$rawRequest.status
        request_operation_id = [string]$rawRequest.identity.operation_id
        request_supervisor_claim_id = [string]$rawRequest.supervisor_claim_id
        supervisor_pid = [int]$rawRequest.supervisor_pid
        reason = [string]$rawRequest.supervisor_rejection.reason
        rejection = [ordered]@{
            operation_id = [string]$rawRequest.supervisor_rejection.operation_id
            supervisor_claim_id = [string]$rawRequest.supervisor_rejection.supervisor_claim_id
            supervisor_pid = [int]$rawRequest.supervisor_rejection.supervisor_pid
            child_authored = [bool]$rawRequest.supervisor_rejection.child_authored
            pre_acceptance = [bool]$rawRequest.supervisor_rejection.pre_acceptance
            reason = [string]$rawRequest.supervisor_rejection.reason
        }
    }
}

function Start-ManagedRestartSupervisor {
    param([string]$ExpectedOperationId, [string]$ExpectedClaimId)
    $bridge = Join-Path $Root "kait_os_main\scripts\managed_restart_windows_launch.py"
    if (-not (Test-Path -LiteralPath $bridge)) { throw "Managed-restart launch bridge is missing." }
    $stderrPath = Join-Path $logDir ("{0}.{1}.bridge.stderr" -f $ExpectedOperationId, $ExpectedClaimId)
    $savedPreference = $ErrorActionPreference
    try {
        # The bridge's PID transport is NOT supervisor acceptance. The exact
        # child-authored request below is still the only accepted dispatch proof.
        $ErrorActionPreference = "Continue"
        $raw = & $backendPython -I $bridge dispatch --operation $ExpectedOperationId --claim $ExpectedClaimId --lock-path $dispatchLockPath 2> $stderrPath
        $bridgeExit = [int]$LASTEXITCODE
    } finally { $ErrorActionPreference = $savedPreference }
    if ($bridgeExit -ne 0) { throw "Managed-restart bridge dispatch is unproven; no replay." }
    $spawn = ($raw -join "`n") | ConvertFrom-Json -ErrorAction Stop
    if (-not (Test-ExactPositiveProcessIdValue -Value $spawn.supervisor_pid)) { throw "Managed-restart final supervisor PID is unproven." }
    return [pscustomobject]@{ Id = [int]$spawn.supervisor_pid }
}

function Test-ManagedSupervisorJobIsolation {
    if ($env:KAIT_ADMIN_RESTART_REQUIRE_JOB_ISOLATION -cne "1") { return $true }
    if (-not ("KaitManagedRestart.JobIsolation" -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace KaitManagedRestart {
    public static class JobIsolation {
        [DllImport("kernel32.dll")] public static extern IntPtr GetCurrentProcess();
        [DllImport("kernel32.dll", SetLastError=true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        public static extern bool IsProcessInJob(IntPtr process, IntPtr job,
            [MarshalAs(UnmanagedType.Bool)] out bool inJob);
        public static bool Outside() {
            bool inJob;
            return IsProcessInJob(GetCurrentProcess(), IntPtr.Zero, out inJob) && !inJob;
        }
    }
}
'@
    }
    return [KaitManagedRestart.JobIsolation]::Outside()
}

function Wait-ForExactSupervisorAcceptance {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$ExpectedOperationId,
        [Parameter(Mandatory = $true)][string]$ExpectedClaimId,
        [Parameter(Mandatory = $true)][int]$ExpectedProcessId,
        [ValidateRange(1, 30)][int]$TimeoutSec = 10
    )
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    $lastReadError = $null
    while ((Get-Date) -lt $deadline) {
        if (Test-Path -LiteralPath $Path) {
            try {
                $observed = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
                $lastReadError = $null
                $decision = Get-ExactObservedSupervisorDecision -Observed $observed -ExpectedOperationId $ExpectedOperationId -ExpectedClaimId $ExpectedClaimId -ExpectedProcessId $ExpectedProcessId
                if ($null -ne $decision) { return $decision }
            } catch { $lastReadError = $_.Exception.GetType().Name }
        }
        Start-Sleep -Milliseconds 50
    }
    # One final read closes the deadline race through the same exact predicates.
    if (Test-Path -LiteralPath $Path) {
        try {
            $observed = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
            $decision = Get-ExactObservedSupervisorDecision -Observed $observed -ExpectedOperationId $ExpectedOperationId -ExpectedClaimId $ExpectedClaimId -ExpectedProcessId $ExpectedProcessId
            if ($null -ne $decision) { return $decision }
        } catch { $lastReadError = $_.Exception.GetType().Name }
    }
    return [ordered]@{ classification = "acceptance_unknown"; request = $null; last_read_error = $lastReadError }
}

if (-not $Execute) {
    $envelope = Get-ManagedEnvelopeFromEnvironment
    if ($OperationId -and $OperationId -cne $envelope.operation_id) { throw "Conflicting managed-restart operation IDs." }
    $OperationId = $envelope.operation_id
    if ([string]::IsNullOrWhiteSpace($StartScript)) { $StartScript = Join-Path $Root "Start-KAIT.ps1" }
    $StartScript = [System.IO.Path]::GetFullPath($StartScript)
    if (-not (Test-Path -LiteralPath $StartScript)) { throw "Start-KAIT supervisor script not found." }
    Assert-LaunchTopologyMatchesParameters -Topology $envelope.topology
    $launchContract = Get-LaunchContract
    if ([string]::IsNullOrWhiteSpace($outcomePath)) { throw "KAIT_ADMIN_RESTART_OUTCOME_PATH is required for managed supervisor dispatch." }
    $requesterPidText = [string][Environment]::GetEnvironmentVariable("KAIT_ADMIN_RESTART_REQUESTER_PID", "Process")
    if ($requesterPidText -notmatch '^[1-9][0-9]{0,9}$') { throw "KAIT_ADMIN_RESTART_REQUESTER_PID must be a positive process ID." }
    $requesterPid = [int]$requesterPidText
    $requestIdentity = Get-IdentityProjection -Envelope $envelope
    $requestPath = Join-Path $requestDir ("{0}.json" -f $OperationId)
    $receiptPath = Join-Path $receiptDir ("{0}.json" -f $OperationId)
    $claimPath = Join-Path $requestDir ("{0}.dispatch.claim" -f $OperationId)
    $request = [ordered]@{ schema_version = $managedRequestSchema; identity = $requestIdentity; launch = $launchContract; requested_at = (Get-Date).ToUniversalTime().ToString("o"); status = "accepted" }
    if (Test-Path -LiteralPath $requestPath) {
        $request = Get-Content -LiteralPath $requestPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
        if ([string]$request.schema_version -cne $managedRequestSchema -or (ConvertTo-CanonicalJson -Value $request.identity) -cne (ConvertTo-CanonicalJson -Value $requestIdentity) -or (ConvertTo-CanonicalJson -Value $request.launch) -cne (ConvertTo-CanonicalJson -Value $launchContract)) { throw "Conflicting managed-restart request already exists for this operation." }
        $replayDecision = Get-ManagedRequestReplayDecision -Request $request -ExpectedIdentity $requestIdentity -ExpectedReceiptPath $receiptPath
        if ($replayDecision -ceq "accept") {
            Write-ManagedSupervisorOutcome -Classification "accepted" -ExpectedOperationId $OperationId -ExpectedClaimId ([string]$request.supervisor_claim_id) -Evidence (Get-SupervisorAcceptanceOutcomeEvidence -Request $request -Replay $true)
            exit 0
        }
    } else {
        Write-JsonAtomic -Path $requestPath -Payload $request
    }
    $request = Claim-ManagedSupervisorDispatch -Request $request -Path $requestPath -ClaimPath $claimPath
    $claimId = [string]$request.supervisor_claim_id
    $worker = $null
    try {
        $worker = Start-ManagedRestartSupervisor -ExpectedOperationId $OperationId -ExpectedClaimId $claimId
        $acceptance = Wait-ForExactSupervisorAcceptance -Path $requestPath -ExpectedOperationId $OperationId -ExpectedClaimId $claimId -ExpectedProcessId ([int]$worker.Id)
        if ([string]$acceptance.classification -ceq "accepted") {
            $acceptedRequest = $acceptance.request
            Write-ManagedSupervisorOutcome -Classification "accepted" -ExpectedOperationId $OperationId -ExpectedClaimId $claimId -Evidence (Get-SupervisorAcceptanceOutcomeEvidence -Request $acceptedRequest -Replay $false)
            Remove-Item Env:KAIT_ADMIN_RESTART_REQUESTER_PID -ErrorAction SilentlyContinue
            exit 0
        }
        if ([string]$acceptance.classification -ceq "definitive_pre_acceptance_rejection") {
            $rejectedRequest = $acceptance.request
            Write-ManagedSupervisorOutcome -Classification "definitive_pre_acceptance_rejection" -ExpectedOperationId $OperationId -ExpectedClaimId $claimId -Evidence (Get-SupervisorRejectionOutcomeEvidence -Request $rejectedRequest)
            Remove-Item Env:KAIT_ADMIN_RESTART_REQUESTER_PID -ErrorAction SilentlyContinue
            exit 21
        }
        Write-ManagedSupervisorOutcome -Classification "acceptance_unknown" -ExpectedOperationId $OperationId -ExpectedClaimId $claimId -Evidence ([ordered]@{ child_authored = $false; request_status = "unknown"; supervisor_pid = [int]$worker.Id; reason = "acceptance_timeout_or_read_race"; last_read_error = $acceptance.last_read_error })
        Remove-Item Env:KAIT_ADMIN_RESTART_REQUESTER_PID -ErrorAction SilentlyContinue
        exit 22
    } catch {
        $exceptionType = $_.Exception.GetType().Name
        $workerPid = if ($null -ne $worker) { [int]$worker.Id } else { 0 }
        Write-ManagedSupervisorOutcome -Classification "acceptance_unknown" -ExpectedOperationId $OperationId -ExpectedClaimId $claimId -Evidence ([ordered]@{ child_authored = $false; request_status = "unknown"; supervisor_pid = $workerPid; reason = "parent_dispatch_exception_without_exact_rejection_proof"; exception_type = $exceptionType })
        Remove-Item Env:KAIT_ADMIN_RESTART_REQUESTER_PID -ErrorAction SilentlyContinue
        exit 23
    }
}

$OperationId = Assert-ManagedUuid -Name "operation_id" -Value $OperationId
$SupervisorClaimId = Assert-ManagedUuid -Name "supervisor_claim_id" -Value $SupervisorClaimId
$requesterPidText = [string][Environment]::GetEnvironmentVariable("KAIT_ADMIN_RESTART_REQUESTER_PID", "Process")
if ($requesterPidText -notmatch '^[1-9][0-9]{0,9}$') { throw "Managed-restart detached supervisor requires KAIT_ADMIN_RESTART_REQUESTER_PID." }
$requesterPid = [int]$requesterPidText
Remove-Item Env:KAIT_ADMIN_RESTART_REQUESTER_PID -ErrorAction SilentlyContinue
$requestPath = Join-Path $requestDir ("{0}.json" -f $OperationId)
Remove-Item Env:KAIT_ADMIN_RESTART_OUTCOME_PATH -ErrorAction SilentlyContinue
$receiptPath = Join-Path $receiptDir ("{0}.json" -f $OperationId)
$logPath = Join-Path $logDir ("{0}.log" -f $OperationId)
$launcherExitCode = -1; $readiness = [ordered]@{}; $success = $false; $errorCode = $null; $durableFailureProjection = $null; $durableUncertaintyProjection = $null; $postLauncherDiagnostics = [ordered]@{}; $nativeLauncherInvoked = $false; $lockToken = [string]$env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN; $envelope = $null
# Retain the inherited secret only in supervisor-local memory. No verifier or launcher child inherits it.
Remove-Item Env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN -ErrorAction SilentlyContinue
try {
    if (-not (Test-Path -LiteralPath $requestPath)) { throw "Managed-restart request projection is missing." }
    $request = Get-Content -LiteralPath $requestPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
    if ([string]$request.schema_version -cne $managedRequestSchema) { throw "Managed-restart request schema mismatch." }
    $envelope = [ordered]@{}; foreach ($property in $request.identity.PSObject.Properties) { $envelope[$property.Name] = $property.Value }
    if ([string]$envelope.operation_id -cne $OperationId) { throw "Managed-restart request operation mismatch." }
    if ([string]$request.status -cne "dispatching" -or [string]$request.supervisor_claim_id -cne $SupervisorClaimId) { throw "Managed-restart supervisor dispatch claim mismatch." }
    if (-not (Test-ManagedSupervisorJobIsolation) -or -not (Test-ExactSupervisorProcessOwnership -ProcessId $PID -ExpectedOperationId $OperationId -ExpectedClaimId $SupervisorClaimId -ExpectedScriptPath $PSCommandPath)) {
        $request.status = "dispatch_failed"
        $request | Add-Member -NotePropertyName supervisor_pid -NotePropertyValue $PID -Force
        $request | Add-Member -NotePropertyName supervisor_rejection -NotePropertyValue ([ordered]@{ operation_id = $OperationId; supervisor_claim_id = $SupervisorClaimId; supervisor_pid = $PID; child_authored = $true; pre_acceptance = $true; reason = "exact_process_ownership_unproven" }) -Force
        $request | Add-Member -NotePropertyName completed_at -NotePropertyValue ((Get-Date).ToUniversalTime().ToString("o")) -Force
        Write-JsonAtomic -Path $requestPath -Payload $request
        exit 31
    }
    $request.status = "dispatched"
    $request | Add-Member -NotePropertyName supervisor_pid -NotePropertyValue $PID -Force
    $request | Add-Member -NotePropertyName supervisor_accepted_at -NotePropertyValue ((Get-Date).ToUniversalTime().ToString("o")) -Force
    $request | Add-Member -NotePropertyName supervisor_acceptance -NotePropertyValue ([ordered]@{ operation_id = $OperationId; supervisor_claim_id = $SupervisorClaimId; supervisor_pid = $PID; owner_verified = $true; child_authored = $true }) -Force
    Write-JsonAtomic -Path $requestPath -Payload $request
    $launchContract = $request.launch
    # The detached supervisor may start before the request process finishes the
    # authoritative dispatching→dispatched→awaiting_successor DB transitions.
    # Wait for that durable state; never authorize launch from dispatching or a
    # filesystem/request projection.
    $verification = Wait-ForManagedOperationVerification -Envelope $envelope
    Assert-AndReleaseDispatchLock -ExpectedToken $lockToken -ExpectedOperationId $OperationId
    Remove-Item Env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN -ErrorAction SilentlyContinue; $lockToken = ""

    $request.status = "waiting_for_requester_exit"; Write-JsonAtomic -Path $requestPath -Payload $request
    $requesterDeadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $requesterDeadline -and (Test-ProcessAlive -ProcessId $requesterPid)) { Start-Sleep -Milliseconds 250 }
    if (Test-ProcessAlive -ProcessId $requesterPid) { throw "Requesting KAIT process did not terminate before the supervisor launch boundary." }

    $startScript = [System.IO.Path]::GetFullPath([string]$launchContract.start_script)
    if (-not (Test-Path -LiteralPath $startScript)) { throw "Start-KAIT script is missing at execution time." }
    $launchTopologyJson = ConvertTo-CanonicalJson -Value $envelope.topology
    $launchArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $startScript, "-LaunchProfile", [string]$launchContract.launch_profile, "-PostgresAutoStartWaitSeconds", [string]$launchContract.postgres_auto_start_wait_seconds, "-GraphWorkerCount", [string]$launchContract.graph_worker_count, "-GraphWorkerMaxJobs", [string]$launchContract.graph_worker_max_jobs, "-MemoryWorkerCount", [string]$launchContract.memory_worker_count, "-MemoryWorkerMaxJobs", [string]$launchContract.memory_worker_max_jobs, "-TraceRetentionDays", [string]$launchContract.trace_retention_days, "-TraceRetentionMaxMB", [string]$launchContract.trace_retention_max_mb, "-TraceMaxFileMB", [string]$launchContract.trace_max_file_mb, "-StartupStaggerMs", [string]$launchContract.startup_stagger_ms, "-ManagedRestartOperationId", [string]$envelope.operation_id, "-ManagedRestartAdmissionGeneration", [string]$envelope.admission_generation, "-ManagedRestartDispatchId", [string]$envelope.dispatch_id, "-ManagedRestartDispatchBindingDigest", [string]$envelope.dispatch_binding_digest, "-ManagedRestartChallenge", [string]$envelope.challenge, "-ManagedRestartPredecessorLauncherCohortGeneration", [string]$envelope.predecessor_launcher_cohort_generation, "-ManagedRestartSuccessorLauncherCohortGeneration", [string]$envelope.successor_launcher_cohort_generation, "-ManagedRestartRequirementDigest", [string]$envelope.requirement_digest, "-ManagedRestartExpectedSchemaRevision", [string]$envelope.expected_schema_revision, "-ManagedRestartLauncherRunId", [string]$envelope.launcher_run_id) + @(Get-ForwardedSwitchArgumentsFromContract -Contract $launchContract)
    $request.status = "launching"
    $request | Add-Member -NotePropertyName launch_started_at -NotePropertyValue ((Get-Date).ToUniversalTime().ToString("o")) -Force
    Write-JsonAtomic -Path $requestPath -Payload $request
    # Timestamp and invocation marker are adjacent to the native boundary. Every
    # earlier catch path therefore proves powershell.exe/Start-KAIT was not invoked.
    $env:KAIT_MANAGED_RESTART_TOPOLOGY_JSON_ARG = $launchTopologyJson
    $launcherErrorActionPreference = $ErrorActionPreference
    try {
        $nativeLauncherInvoked = $true
        # Windows PowerShell 5.1 wraps every redirected native stderr line in a
        # NativeCommandError record. Under the supervisor's Stop preference the
        # first stderr line of the child launcher would terminate this pipeline
        # before its exit code is observed and abandon the successor cohort.
        # Launcher stderr is diagnostics for the log, never durable authority.
        $ErrorActionPreference = "Continue"
        & powershell.exe @launchArgs 2>&1 | ForEach-Object {
            if ($_ -is [System.Management.Automation.ErrorRecord]) { [string]$_.Exception.Message } else { [string]$_ }
        } | Tee-Object -FilePath $logPath | Out-Null
        $launcherExitCode = [int]$LASTEXITCODE
    } finally {
        $ErrorActionPreference = $launcherErrorActionPreference
        Remove-Item Env:KAIT_MANAGED_RESTART_TOPOLOGY_JSON_ARG -ErrorAction SilentlyContinue
    }
    $healthUrl = if ([string]::IsNullOrWhiteSpace([string]$launchContract.healthcheck_url)) { "http://127.0.0.1:17801/health" } else { [string]$launchContract.healthcheck_url }
    $health = Wait-ForUrl -Url $healthUrl -TimeoutSec 120
    $stateMatches = $false
    if (Test-Path -LiteralPath $stateFile) {
        try { $state = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop; $stateMatches = ([string]$state.launcher_run_id -ceq [string]$envelope.launcher_run_id -and [string]$state.launcher_generation -ceq [string]$envelope.successor_launcher_cohort_generation -and [string]$state.managed_restart.operation_id -ceq $OperationId) } catch { $stateMatches = $false }
    }
    $completion = Invoke-ManagedRuntimeCli -Envelope $envelope -Subcommand "verify-operation"
    Assert-OperationVerification -Envelope $envelope -Verification $completion
    $durableCompleted = ([string]$completion.status -ceq "completed" -and $completion.durable_complete -eq $true -and $completion.aggregate_ready -eq $true)
    $readiness = [ordered]@{ backend_health = $health; state_projection_matches = $stateMatches; durable_operation_completed = $durableCompleted; durable_status = [string]$completion.status; durable_complete = [bool]$completion.durable_complete; aggregate_ready = [bool]$completion.aggregate_ready; required_components = @($completion.required_components) }
    $postLauncherDiagnostics = [ordered]@{
        health = [ordered]@{ observed = $true; ok = [bool]$health.ok; status_code = $health.status_code; error = $health.error }
        state_projection = [ordered]@{ observed = (Test-Path -LiteralPath $stateFile); matches = $stateMatches }
        completion_projection = [ordered]@{ observed = $true; status = [string]$completion.status; durable_complete = [bool]$completion.durable_complete; aggregate_ready = [bool]$completion.aggregate_ready; required_components = @($completion.required_components) }
    }
    $success = $launcherExitCode -eq 0 -and [bool]$health.ok -and $stateMatches -and $durableCompleted
    if (-not $success) { throw "Managed-restart launcher finished without durable DB completion and exact successor projections." }
} catch {
    $errorCode = $_.Exception.Message
    if (-not $nativeLauncherInvoked -and $null -ne $envelope) {
        try {
            $durableFailureProjection = Invoke-ManagedRuntimeCli -Envelope $envelope -Subcommand "fail-before-launcher-invocation"
        } catch {
            # A DB/proof failure is not evidence that the durable operation
            # terminalized. Preserve it separately and leave durable success
            # false rather than projecting the filesystem receipt as authority.
            $durableFailureProjection = [ordered]@{
                ok = $false
                error = $_.Exception.Message
            }
        }
    } elseif ($nativeLauncherInvoked -and $null -ne $envelope) {
        try {
            if ($postLauncherDiagnostics.Count -eq 0) {
                $postLauncherDiagnostics = [ordered]@{
                    health = [ordered]@{ observed = ($readiness.Contains("backend_health")); ok = [bool]$readiness.backend_health.ok; status_code = $readiness.backend_health.status_code; error = $readiness.backend_health.error }
                    state_projection = [ordered]@{ observed = (Test-Path -LiteralPath $stateFile); matches = [bool]$readiness.state_projection_matches }
                    completion_projection = [ordered]@{ observed = $readiness.Contains("durable_status"); status = [string]$readiness.durable_status; durable_complete = [bool]$readiness.durable_complete; aggregate_ready = [bool]$readiness.aggregate_ready; required_components = @($readiness.required_components) }
                    supervisor_error = $errorCode
                }
            }
            $durableUncertaintyProjection = Invoke-ManagedRuntimeCli -Envelope $envelope -Subcommand "mark-post-launcher-unverified" -Diagnostics $postLauncherDiagnostics -LauncherExitCode $launcherExitCode
            # Release the fence immediately when durable evidence already settles it
            # (complete cohort or a partial cohort bound to exact observed PIDs).
            # Settlement failure never changes this receipt: the fence stays and the
            # next ordinary start retries the same proof-constrained settlement.
            try {
                $postLauncherSettlement = Invoke-ManagedRuntimeCli -Envelope $envelope -Subcommand "settle-post-launcher-unverified"
            } catch {
                $postLauncherSettlement = [ordered]@{ ok = $false; error = $_.Exception.Message }
            }
        } catch {
            $durableUncertaintyProjection = [ordered]@{ ok = $false; error = $_.Exception.Message }
        }
    }
} finally {
    Remove-Item Env:KAIT_ADMIN_RESTART_DISPATCH_LOCK_TOKEN -ErrorAction SilentlyContinue; $lockToken = ""
    $completedAt = (Get-Date).ToUniversalTime().ToString("o")
    $receiptIdentity = if ($null -ne $envelope) { Get-IdentityProjection -Envelope $envelope } else { [ordered]@{ operation_id = $OperationId } }
    $durableTerminalFailure = (
        $null -ne $durableFailureProjection -and
        $durableFailureProjection.ok -eq $true -and
        [string]$durableFailureProjection.status -ceq "failed"
    )
    $receiptStatus = if ($success) { "completed" } elseif ($durableTerminalFailure) { "failed" } else { "failure_unverified" }
    $receipt = [ordered]@{ schema_version = $managedReceiptSchema; identity = $receiptIdentity; status = $receiptStatus; success = $success; completed_at = $completedAt; launcher_exit_code = $launcherExitCode; launcher_invoked = $nativeLauncherInvoked; durable_operation_failed = $durableTerminalFailure; durable_failure_projection = $durableFailureProjection; durable_uncertainty_projection = $durableUncertaintyProjection; supervisor_pid = $PID; readiness = $readiness; error = $errorCode; log_path = $logPath }
    Write-JsonAtomic -Path $receiptPath -Payload $receipt
    if (Test-Path -LiteralPath $requestPath) {
        try { $request = Get-Content -LiteralPath $requestPath -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop; $request.status = $receiptStatus; $request | Add-Member -NotePropertyName completed_at -NotePropertyValue $completedAt -Force; $request | Add-Member -NotePropertyName receipt_path -NotePropertyValue $receiptPath -Force; $request | Add-Member -NotePropertyName launcher_invoked -NotePropertyValue $nativeLauncherInvoked -Force; $request | Add-Member -NotePropertyName durable_operation_failed -NotePropertyValue $durableTerminalFailure -Force; if ($errorCode) { $request | Add-Member -NotePropertyName error -NotePropertyValue $errorCode -Force }; Write-JsonAtomic -Path $requestPath -Payload $request } catch { }
    }
}
if (-not $success) { exit 1 }
exit 0
