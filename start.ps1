<#
.SYNOPSIS
    AutoResume on localhost. Keep this window open; use Ctrl+C to stop.
.EXAMPLE
    .\start.ps1 -Prod -NoBrowser
    .\start.ps1 -Prod -NoBrowser -SkipBuild
.EXAMPLE
    .\start.ps1 -Prod -NoBrowser -Isolated
    .\start.ps1 -StopIsolated
#>
param(
    [switch]$Prod,
    [switch]$NoBrowser,
    [switch]$SkipBuild,
    [ValidateRange(1, 65535)][int]$BackendPort = 8000,
    [ValidateRange(1, 65535)][int]$FrontendPort = 5173,
    [switch]$Isolated,
    [switch]$StopIsolated
)

$ErrorActionPreference = "Stop"
$RootDir = $PSScriptRoot
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$Index = Join-Path $FrontendDir "dist\index.html"
if ($StopIsolated) {
    # Signal only the isolated Uvicorn server, never a process found by port or PID.
    $signal = $null
    if (-not [Threading.EventWaitHandle]::TryOpenExisting("Local\AutoResumeBossIsolatedStop", [ref]$signal)) {
        throw "No isolated AutoResume server is running in this session."
    }
    try { [void]$signal.Set() } finally { $signal.Dispose() }
    return
}
if ($Isolated) {
    if (-not $Prod) { throw "Use -Isolated with -Prod." }
    if (-not $PSBoundParameters.ContainsKey("BackendPort")) { $BackendPort = 8010 }
    if ($BackendPort -in 8000, 5173) { throw "Choose a port distinct from the original workbench." }
    $Index = Join-Path $RootDir ".boss-local\frontend\dist\index.html"
}
if ($SkipBuild -and (-not $Prod -or -not (Test-Path -LiteralPath $Index -PathType Leaf))) {
    throw "Use -SkipBuild only with -Prod after frontend/dist has been built."
}
if (-not $Prod -and ($BackendPort -ne 8000 -or $FrontendPort -ne 5173)) {
    throw "The Vite development proxy uses ports 8000/5173. Use -Prod for a custom backend port."
}

# One scheduler per Windows session. Never replace or terminate an existing service.
$created = $false
$guard = [Threading.Mutex]::new($true, "Local\AutoResumeBossWorkbench", [ref]$created)
if (-not $created) {
    $guard.Dispose()
    throw "An AutoResume launcher is already running. Stop it in its original window first."
}
$backendProc = $null
$frontendProc = $null
try {
    $ports = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port
    if ($ports -contains $BackendPort -or (-not $Prod -and $ports -contains $FrontendPort)) {
        throw "A required port is in use. Existing processes were left untouched."
    }
    if (-not (Test-Path -LiteralPath $VenvPython)) {
        $uv = Get-Command uv -ErrorAction SilentlyContinue
        if (-not $uv) { throw "Install uv and Python 3.12+ or create backend\.venv first." }
        & $uv.Source venv (Join-Path $BackendDir ".venv") --python 3.12
        if ($LASTEXITCODE -ne 0) { throw "Failed to create backend\.venv" }
        & $uv.Source pip install --python $VenvPython -e "$BackendDir[dev]"
        if ($LASTEXITCODE -ne 0) { throw "Failed to install backend dependencies" }
    }

    if (-not $SkipBuild) {
        Push-Location $FrontendDir
        try {
            if (-not (Test-Path -LiteralPath "node_modules")) {
                if (Test-Path -LiteralPath "package-lock.json") { npm.cmd ci } else { npm.cmd install }
                if ($LASTEXITCODE -ne 0) { throw "Frontend dependency installation failed" }
            }
            if ($Prod) {
                if ($Isolated) {
                    npm.cmd run build -- --outDir ../.boss-local/frontend/dist
                } else {
                    npm.cmd run build
                }
                if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Index)) { throw "Frontend build failed" }
            }
        } finally {
            Pop-Location
        }
    }

    $targetUrl = "http://127.0.0.1:$BackendPort"
    $backendArgs = @("-B", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$BackendPort", "--workers", "1")
    if ($Isolated) { $backendArgs = @("-B", "boss_local.py", "$BackendPort") }
    if (-not $Prod) {
        $targetUrl = "http://127.0.0.1:$FrontendPort"
        $frontendProc = Start-Process -FilePath "node.exe" -ArgumentList @("node_modules/vite/bin/vite.js", "--strictPort") -WorkingDirectory $FrontendDir -WindowStyle Hidden -PassThru
    }
    Write-Host "AutoResume: $targetUrl  |  Ctrl+C to stop the server" -ForegroundColor Cyan
    if ($NoBrowser) {
        # Recommended unattended mode: no reload supervisor, extra window or browser.
        Push-Location $BackendDir
        try {
            & $VenvPython @backendArgs
            if ($LASTEXITCODE -ne 0) { throw "AutoResume exited with code $LASTEXITCODE." }
        } finally {
            Pop-Location
        }
    } else {
        $backendProc = Start-Process -FilePath $VenvPython -ArgumentList $backendArgs -WorkingDirectory $BackendDir -WindowStyle Hidden -PassThru
        $ready = $false
        for ($i = 0; $i -lt 60 -and -not $backendProc.HasExited; $i++) {
            if ($frontendProc -and $frontendProc.HasExited) { throw "Vite startup failed." }
            try {
                $health = Invoke-RestMethod -Uri "$targetUrl/api/health" -TimeoutSec 3
                if ($health.status -eq "ok") { $ready = $true; break }
            } catch { Start-Sleep -Milliseconds 500 }
        }
        if (-not $ready) { throw "Startup failed. Run with -NoBrowser to inspect the server log." }
        Start-Process -FilePath $targetUrl
        while (-not $backendProc.HasExited) {
            if ($frontendProc -and $frontendProc.HasExited) { throw "Vite exited." }
            Start-Sleep -Milliseconds 500
        }
    }
} finally {
    foreach ($p in @($frontendProc, $backendProc)) {
        if ($p -and -not $p.HasExited) { $p.Kill() }
    }
    $guard.ReleaseMutex()
    $guard.Dispose()
}
