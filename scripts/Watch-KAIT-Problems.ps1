param(
    [string]$Root = (Split-Path -Parent $PSScriptRoot),
    [string]$TraceFile = "",
    [ValidateRange(0, 1000)][int]$InitialTailLines = 80,
    [ValidateRange(100, 10000)][int]$PollMilliseconds = 500,
    [ValidateRange(0, 86400)][int]$ExitAfterSeconds = 0,
    [string]$MutexName = "Local\KAIT_Problems_Viewer"
)

$ErrorActionPreference = "Continue"
$stateFile = Join-Path $Root ".kait-runtime\start-kait-state.json"
$fallbackTraceFile = Join-Path $Root ".kait-runtime\logs\engine-problems.latest.jsonl"
$startedAt = Get-Date
$activePath = $null
$position = [int64]0
$pendingText = ""
$mutex = New-Object System.Threading.Mutex($false, $MutexName)
$mutexAcquired = $false

try {
    try {
        $mutexAcquired = $mutex.WaitOne(0)
    } catch [System.Threading.AbandonedMutexException] {
        $mutexAcquired = $true
    }

    if (-not $mutexAcquired) {
        Write-Host "A KAIT Problems viewer is already running." -ForegroundColor DarkYellow
        exit 0
    }

    try { $Host.UI.RawUI.WindowTitle = "KAIT Problems" } catch {}

    Write-Host "========================================" -ForegroundColor Cyan
    Write-Host " KAIT Problems - aggregate WARNING/ERROR" -ForegroundColor Cyan
    Write-Host "========================================" -ForegroundColor Cyan
    Write-Host "Read-only view across backend and workers. Press Ctrl+C to close." -ForegroundColor Gray
    Write-Host ""

    function Resolve-KaitProblemTracePath {
        if (-not [string]::IsNullOrWhiteSpace($TraceFile)) {
            return [System.IO.Path]::GetFullPath($TraceFile)
        }

        if (Test-Path -LiteralPath $stateFile) {
            try {
                $state = Get-Content -LiteralPath $stateFile -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
                $runTrace = [string]$state.logs.engine_problem_trace_run
                if (-not [string]::IsNullOrWhiteSpace($runTrace)) {
                    return $runTrace
                }
            } catch {
                # The launcher can be rewriting state while a run changes. Retry on the next poll.
            }
        }

        return $fallbackTraceFile
    }

    function Write-KaitProblemRecord {
        param([Parameter(Mandatory = $true)][string]$Line)

        $cleanLine = $Line.TrimStart([char]0xFEFF)
        if ([string]::IsNullOrWhiteSpace($cleanLine)) { return }

        try {
            $record = $cleanLine | ConvertFrom-Json -ErrorAction Stop
            $level = ([string]$record.level).ToUpperInvariant()
            if ([string]::IsNullOrWhiteSpace($level)) { $level = "WARNING" }

            $stamp = [string]$record.timestamp
            try {
                $stamp = ([DateTimeOffset]::Parse($stamp)).ToLocalTime().ToString("HH:mm:ss.fff")
            } catch {}

            $processName = [string]$record.process_name
            if ([string]::IsNullOrWhiteSpace($processName)) { $processName = "unknown" }
            $loggerName = [string]$record.logger
            $message = ([string]$record.message) -replace "[\r\n]+", " | "
            $summary = "[{0}] [{1}] [{2}] {3}: {4}" -f $stamp, $level, $processName, $loggerName, $message

            $color = switch ($level) {
                "ERROR" { "Red" }
                "CRITICAL" { "Magenta" }
                "WARNING" { "Yellow" }
                default { "Gray" }
            }
            Write-Host $summary -ForegroundColor $color

            $exceptionText = [string]$record.exception
            if (-not [string]::IsNullOrWhiteSpace($exceptionText)) {
                Write-Host $exceptionText -ForegroundColor DarkRed
            }
        } catch {
            Write-Host $cleanLine -ForegroundColor DarkYellow
        }
    }

    while ($true) {
        if ($ExitAfterSeconds -gt 0 -and ((Get-Date) - $startedAt).TotalSeconds -ge $ExitAfterSeconds) {
            break
        }

        $resolvedPath = Resolve-KaitProblemTracePath
        if ([string]::IsNullOrWhiteSpace($resolvedPath) -or -not (Test-Path -LiteralPath $resolvedPath)) {
            Start-Sleep -Milliseconds $PollMilliseconds
            continue
        }

        if ($activePath -ne $resolvedPath) {
            $activePath = $resolvedPath
            $pendingText = ""
            try {
                $snapshotLength = [int64](Get-Item -LiteralPath $activePath -ErrorAction Stop).Length
                Write-Host ("[Source] {0}" -f $activePath) -ForegroundColor DarkCyan
                if ($InitialTailLines -gt 0) {
                    Get-Content -LiteralPath $activePath -Tail $InitialTailLines -ErrorAction Stop | ForEach-Object {
                        Write-KaitProblemRecord -Line ([string]$_)
                    }
                }
                $position = $snapshotLength
            } catch {
                Write-Host ("Waiting for readable problem trace: {0}" -f $activePath) -ForegroundColor DarkYellow
                $position = [int64]0
            }
        }

        try {
            $length = [int64](Get-Item -LiteralPath $activePath -ErrorAction Stop).Length
            if ($length -lt $position) {
                Write-Host "[Source reset] The trace was rotated or truncated." -ForegroundColor DarkCyan
                $position = [int64]0
                $pendingText = ""
            }

            if ($length -gt $position) {
                $stream = [System.IO.File]::Open(
                    $activePath,
                    [System.IO.FileMode]::Open,
                    [System.IO.FileAccess]::Read,
                    [System.IO.FileShare]::ReadWrite
                )
                try {
                    [void]$stream.Seek($position, [System.IO.SeekOrigin]::Begin)
                    $reader = New-Object System.IO.StreamReader($stream)
                    try {
                        $chunk = $reader.ReadToEnd()
                        $position = [int64]$stream.Position
                    } finally {
                        $reader.Dispose()
                    }
                } finally {
                    $stream.Dispose()
                }

                if (-not [string]::IsNullOrEmpty($chunk)) {
                    $combined = $pendingText + $chunk
                    $hasTrailingNewline = $combined.EndsWith("`n")
                    $lines = @($combined -split "`r?`n")
                    if ($hasTrailingNewline) {
                        $pendingText = ""
                    } elseif ($lines.Count -gt 0) {
                        $pendingText = [string]$lines[$lines.Count - 1]
                        if ($lines.Count -eq 1) {
                            $lines = @()
                        } else {
                            $lines = @($lines[0..($lines.Count - 2)])
                        }
                    }

                    foreach ($line in $lines) {
                        $lineText = [string]$line
                        if ([string]::IsNullOrWhiteSpace($lineText)) { continue }
                        Write-KaitProblemRecord -Line $lineText
                    }
                }
            }
        } catch {
            Write-Host ("[Read retry] {0}" -f $_.Exception.Message) -ForegroundColor DarkYellow
        }

        Start-Sleep -Milliseconds $PollMilliseconds
    }
} finally {
    if ($mutexAcquired) {
        try { $mutex.ReleaseMutex() } catch {}
    }
    $mutex.Dispose()
}
