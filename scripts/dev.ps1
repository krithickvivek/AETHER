<#
.SYNOPSIS
  Start AETHER for development with one command: the FastAPI backend and the React (Vite) frontend.

.DESCRIPTION
  .\scripts\dev.ps1                 start whatever is not already running, wait until both answer, then keep running
  .\scripts\dev.ps1 -Check          report the state of both services and exit (starts nothing)
  .\scripts\dev.ps1 -Stop           stop only the processes a previous run of this script recorded (verified by start time)
  .\scripts\dev.ps1 -ReadOnly       start the API read-only (every write is refused)
  .\scripts\dev.ps1 -Streamlit      also start the legacy Streamlit interface (http://localhost:8501)

  Rules it keeps:
    * A service that already answers on its port is reused, never started twice.
    * A port held by something that is not AETHER is reported and nothing is started on it.
    * It ends ONLY the process trees it started itself (recorded with their start time, so a reused process id is never hit).
    * It never installs anything. It tells you what is missing.
  Exit codes: 0 normal stop, 1 a service failed, 2 cannot start (missing tool, busy port, already supervised), 3 not ready in time.
#>
[CmdletBinding()]
param(
    [switch]$Check,
    [switch]$Stop,
    [switch]$ReadOnly,
    [switch]$Streamlit,
    [int]$ApiPort = 8765,
    [int]$UiPort = 5173,
    [int]$StreamlitPort = 8501,
    [int]$StartupTimeoutSec = 60,
    [string]$ViteArgs = ''      # advanced: extra arguments for Vite, e.g. --bypass-lock to run beside another Vite of this project
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Root = Split-Path -Parent $PSScriptRoot
$FrontendDir = Join-Path $Root 'frontend'
$ViteBin = Join-Path $FrontendDir 'node_modules\vite\bin\vite.js'
$StateDir = Join-Path $Root '.aether'
$LogDir = Join-Path $StateDir 'logs'
$StateFile = Join-Path $StateDir ("dev-{0}-{1}.json" -f $ApiPort, $UiPort)
$ApiUrl = "http://127.0.0.1:$ApiPort/api/v1/health"
$UiUrl = "http://localhost:$UiPort/"
$ProxyUrl = "http://localhost:$UiPort/api/v1/health"

$script:Owned = @()      # processes this run started: Role, Process, Start (stamp), Port, Out, Err
$script:Cleaned = $false

function Say($text, $color = 'Gray') { Write-Host $text -ForegroundColor $color }
function Fail($text, $code) { Say "ERROR: $text" 'Red'; exit $code }

# ------------------------------------------------------------------ small helpers

function Test-PortBusy([int]$Port) {
    # Fast, no admin needed: is anything listening on this port (any address, IPv4 or IPv6)?
    foreach ($ep in [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()) {
        if ($ep.Port -eq $Port) { return $true }
    }
    return $false
}

function Get-Listener([int]$Port) {
    # Who listens on this port? Returns $null when nobody does. The slower process lookup runs only for a busy port.
    if (-not (Test-PortBusy $Port)) { return $null }
    $c = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -First 1
    $name = 'unknown process'; $procId = 0
    if ($c) {
        $procId = $c.OwningProcess
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($p) { $name = $p.ProcessName }
    }
    return [pscustomobject]@{ Pid = $procId; Name = $name }
}

function Invoke-Probe([string]$Url, [hashtable]$Headers = @{}) {
    # One HTTP GET with no system proxy. Status 0 means the connection itself failed. HTTP errors (403, 502...) are returned, not thrown.
    $resp = $null
    try {
        $req = [System.Net.HttpWebRequest]::Create($Url)
        $req.Method = 'GET'; $req.Timeout = 4000; $req.ReadWriteTimeout = 4000; $req.Proxy = $null
        foreach ($k in $Headers.Keys) { $req.Headers.Add($k, [string]$Headers[$k]) }
        $resp = $req.GetResponse()
    } catch [System.Net.WebException] {
        $resp = $_.Exception.Response
        if (-not $resp) { return [pscustomobject]@{ Status = 0; Body = '' } }
    } catch {
        return [pscustomobject]@{ Status = 0; Body = '' }
    }
    $body = ''
    try { $body = (New-Object System.IO.StreamReader($resp.GetResponseStream())).ReadToEnd() } catch { }
    $code = [int]$resp.StatusCode
    $resp.Close()
    return [pscustomobject]@{ Status = $code; Body = $body }
}

function Test-ApiReady {
    # An Origin the API does not accept is refused with 403 on every method, so asking WITH the Vite origin tells us
    # whether the API was started with --dev for our Vite port.
    $r = Invoke-Probe $ApiUrl @{ Origin = "http://localhost:$UiPort" }
    return ($r.Status -eq 200 -and $r.Body -match '"api_version"')
}

function Test-UiReady {
    $r = Invoke-Probe $UiUrl
    return ($r.Status -eq 200 -and $r.Body -match '/@vite/client')
}

function Get-ApiState {
    # free | ok | no-dev (an AETHER API that refuses the Vite origin) | foreign (something else holds the port)
    $owner = Get-Listener $ApiPort
    if (-not $owner) { return [pscustomobject]@{ State = 'free'; Owner = $null } }
    if (Test-ApiReady) { return [pscustomobject]@{ State = 'ok'; Owner = $owner } }
    $plain = Invoke-Probe $ApiUrl
    if ($plain.Status -eq 200 -and $plain.Body -match '"api_version"') { return [pscustomobject]@{ State = 'no-dev'; Owner = $owner } }
    return [pscustomobject]@{ State = 'foreign'; Owner = $owner }
}

function Get-UiState {
    # free | ok (a Vite dev server) | foreign
    $owner = Get-Listener $UiPort
    if (-not $owner) { return [pscustomobject]@{ State = 'free'; Owner = $null } }
    if (Test-UiReady) { return [pscustomobject]@{ State = 'ok'; Owner = $owner } }
    return [pscustomobject]@{ State = 'foreign'; Owner = $owner }
}

function Get-StartStamp($Process) {
    try { return $Process.StartTime.ToUniversalTime().ToString('o') } catch { return '' }
}

# NOTE: the next functions use only .NET calls, no cmdlets. After Ctrl+C, PowerShell refuses to run further cmdlets
# (the pipeline is stopping), but a finally block still runs; cleanup therefore must not depend on any cmdlet.
function Test-SameProcess([int]$ProcessId, [string]$Stamp) {
    # True only if that id is alive AND started at the recorded moment (a recycled id is a different process).
    if (-not $Stamp) { return $false }
    try {
        $p = [System.Diagnostics.Process]::GetProcessById($ProcessId)
        return ((Get-StartStamp $p) -eq $Stamp)
    } catch { return $false }
}

function Stop-Tree([int]$ProcessId, [string]$Stamp) {
    if (-not (Test-SameProcess $ProcessId $Stamp)) { return $false }
    try {
        $psi = [System.Diagnostics.ProcessStartInfo]::new('taskkill.exe', "/PID $ProcessId /T /F")
        $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
        $k = [System.Diagnostics.Process]::Start($psi)
        [void]$k.StandardOutput.ReadToEnd(); [void]$k.WaitForExit(15000)
    } catch { return $false }
    return $true
}

function Read-State {
    if (-not (Test-Path $StateFile)) { return $null }
    try { return (Get-Content $StateFile -Raw | ConvertFrom-Json) } catch { return $null }
}

function Write-State {
    $services = @()
    foreach ($o in $script:Owned) {
        $services += @{ role = $o.Role; pid = $o.Process.Id; start = $o.Start; port = $o.Port }
    }
    $body = @{ supervisor = @{ pid = $PID; start = (Get-StartStamp (Get-Process -Id $PID)) }; services = $services }
    if (-not (Test-Path $StateDir)) { New-Item -ItemType Directory -Path $StateDir -Force | Out-Null }
    ($body | ConvertTo-Json -Depth 5) | Set-Content -Path $StateFile -Encoding ASCII
}

function Show-LogTail($Owned) {
    foreach ($f in @($Owned.Err, $Owned.Out)) {
        if ($f -and (Test-Path $f)) {
            $lines = @(Get-Content $f -Tail 15 -ErrorAction SilentlyContinue)
            if ($lines.Count -gt 0) { Say "  --- last lines of $f" 'DarkGray'; $lines | ForEach-Object { Say "  $_" 'DarkGray' } }
        }
    }
}

function Stop-Owned {
    # Called once from the finally block: ends only what THIS run started (.NET calls only, see the note above).
    if ($script:Cleaned) { return }
    $script:Cleaned = $true
    foreach ($o in $script:Owned) {
        if (Stop-Tree $o.Process.Id $o.Start) { [Console]::WriteLine(("Stopped {0} (pid {1})." -f $o.Role, $o.Process.Id)) }
    }
    try { [System.IO.File]::Delete($StateFile) } catch { }
}

function New-LogPaths([string]$Name) {
    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
    $out = Join-Path $LogDir "$Name.out.log"
    $err = Join-Path $LogDir "$Name.err.log"
    foreach ($f in @($out, $err)) {
        try { Set-Content -Path $f -Value '' -Encoding ASCII } catch {
            # OneDrive or an antivirus can hold a file briefly: fall back to a unique name next to it
            $stamp = Get-Date -Format 'HHmmss'
            if ($f -eq $out) { $out = Join-Path $LogDir "$Name.$stamp.out.log" } else { $err = Join-Path $LogDir "$Name.$stamp.err.log" }
        }
    }
    return @($out, $err)
}

function Start-Child([string]$Role, [string]$File, [string]$ArgLine, [string]$WorkDir, [int]$Port, [hashtable]$Env) {
    $logs = New-LogPaths $Role.ToLower()
    $saved = @{}
    foreach ($k in $Env.Keys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k); [Environment]::SetEnvironmentVariable($k, $Env[$k]) }
    try {
        $p = Start-Process -FilePath $File -ArgumentList $ArgLine -WorkingDirectory $WorkDir -PassThru -NoNewWindow `
            -RedirectStandardOutput $logs[0] -RedirectStandardError $logs[1]
    } finally {
        foreach ($k in $saved.Keys) { [Environment]::SetEnvironmentVariable($k, $saved[$k]) }
    }
    $null = $p.Handle   # keeps the handle so ExitCode is readable after exit
    $entry = [pscustomobject]@{ Role = $Role; Process = $p; Start = (Get-StartStamp $p); Port = $Port; Out = $logs[0]; Err = $logs[1] }
    $script:Owned += $entry
    Write-State
    return $entry
}

function Find-Python {
    foreach ($rel in @('.venv\Scripts\python.exe', 'venv\Scripts\python.exe')) {
        $p = Join-Path $Root $rel
        if (Test-Path $p) { return $p }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

function Test-PythonModules([string]$Python, [string[]]$Modules) {
    $code = ($Modules | ForEach-Object { "import $_" }) -join '; '
    & $Python -c $code 2>&1 | Out-Null
    return ($LASTEXITCODE -eq 0)
}

# ------------------------------------------------------------------ -Stop

if ($Stop) {
    $state = Read-State
    if (-not $state) { Say "Nothing recorded in $StateFile; nothing to stop." 'Yellow'; exit 0 }
    $sup = $state.supervisor
    if ($sup -and (Test-SameProcess ([int]$sup.pid) $sup.start)) {
        Say "A dev.ps1 (pid $($sup.pid)) is still supervising these services. Press Ctrl+C in its window instead." 'Yellow'
        exit 2
    }
    foreach ($s in @($state.services)) {
        if (Stop-Tree ([int]$s.pid) $s.start) { Say "Stopped $($s.role) (pid $($s.pid))." 'Gray' }
        else { Say "$($s.role) (pid $($s.pid)) is no longer running (or the id was reused: left alone)." 'DarkGray' }
    }
    Remove-Item $StateFile -Force -ErrorAction SilentlyContinue
    exit 0
}

# ------------------------------------------------------------------ state of the world

$api = Get-ApiState
$ui = Get-UiState

function Describe($name, $svc, $url) {
    switch ($svc.State) {
        'free'    { return ("{0,-9} not running" -f $name) }
        'ok'      { return ("{0,-9} running (pid {1}), {2}" -f $name, $svc.Owner.Pid, $url) }
        'no-dev'  { return ("{0,-9} AETHER API on the port but started WITHOUT --dev (pid {1}): the browser's writes would be refused" -f $name, $svc.Owner.Pid) }
        default   { return ("{0,-9} port held by something else: {1} (pid {2})" -f $name, $svc.Owner.Name, $svc.Owner.Pid) }
    }
}

if ($Check) {
    Say (Describe 'API' $api $ApiUrl)
    Say (Describe 'Frontend' $ui $UiUrl)
    if ($api.State -eq 'ok' -and $ui.State -eq 'ok') {
        $proxy = Invoke-Probe $ProxyUrl
        if ($proxy.Status -eq 200) { Say "Dashboard to backend through the proxy: OK ($ProxyUrl)" 'Green'; exit 0 }
        Say "Dashboard to backend through the proxy: HTTP $($proxy.Status). The frontend may point at another API port (AETHER_API_TARGET)." 'Red'
        exit 1
    }
    exit 1
}

# ------------------------------------------------------------------ refuse unsafe situations before starting anything

if ($api.State -eq 'foreign') { Fail ("API port {0} is held by {1} (pid {2}), which is not the AETHER API. Nothing was started. Free the port or pass -ApiPort." -f $ApiPort, $api.Owner.Name, $api.Owner.Pid) 2 }
if ($api.State -eq 'no-dev') { Fail ("An AETHER API (pid {0}) already listens on {1} but was started without --dev, so the browser cannot write through it. It was not started by this run, so it is left alone. Stop it yourself, or pass -ApiPort." -f $api.Owner.Pid, $ApiPort) 2 }
if ($ui.State -eq 'foreign') { Fail ("Frontend port {0} is held by {1} (pid {2}), which is not a Vite dev server. Nothing was started. Free the port or pass -UiPort." -f $UiPort, $ui.Owner.Name, $ui.Owner.Pid) 2 }

$state = Read-State
if ($state -and $state.supervisor -and (Test-SameProcess ([int]$state.supervisor.pid) $state.supervisor.start) -and ([int]$state.supervisor.pid -ne $PID)) {
    Fail ("Another dev.ps1 (pid {0}) is already supervising these ports. Use its window, or run: .\scripts\dev.ps1 -Check" -f $state.supervisor.pid) 2
}

$needApi = ($api.State -eq 'free')
$needUi = ($ui.State -eq 'free')

if ($Streamlit) {
    $stOwner = Get-Listener $StreamlitPort
    if ($stOwner) { Fail ("Streamlit port {0} is held by {1} (pid {2}). Free it or pass -StreamlitPort." -f $StreamlitPort, $stOwner.Name, $stOwner.Pid) 2 }
}

# ------------------------------------------------------------------ preflight: only for what has to be started (never installs)

$python = $null
if ($needApi -or $Streamlit) {
    $python = Find-Python
    if (-not $python) { Fail 'Python was not found (looked for .venv, venv, then PATH). Install Python 3.11 and run: python -m pip install -r requirements-api.txt' 2 }
}
if ($needApi -and -not (Test-PythonModules $python @('fastapi', 'uvicorn'))) {
    Fail "The API's packages are missing for $python. Run: python -m pip install -r requirements-api.txt   (this script does not install anything)" 2
}
if ($Streamlit -and -not (Test-PythonModules $python @('streamlit'))) {
    Fail "Streamlit is not installed for $python. Run: python -m pip install -r requirements.txt   (or start without -Streamlit)" 2
}
$node = $null
if ($needUi) {
    $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
    if (-not $nodeCmd) { Fail 'Node.js was not found. Install Node 20 or newer from https://nodejs.org' 2 }
    $node = $nodeCmd.Source
    if (-not (Test-Path $ViteBin)) { Fail "frontend\node_modules is missing. Run: cd frontend; npm install   (this script does not install anything)" 2 }
}

# ------------------------------------------------------------------ start, wait, supervise

$exitCode = 0
try {
    Write-State
    Say 'AETHER development startup' 'Cyan'
    Say (Describe 'API' $api $ApiUrl)
    Say (Describe 'Frontend' $ui $UiUrl)

    if ($needApi) {
        $apiArgs = "-m aether_api --dev --port $ApiPort --dev-port $UiPort"
        if ($ReadOnly) { $apiArgs += ' --read-only' }
        $apiProc = Start-Child 'API' $python $apiArgs $Root $ApiPort @{ PYTHONUNBUFFERED = '1' }
        Say ("Starting API (pid {0}): python {1}" -f $apiProc.Process.Id, $apiArgs)
    } elseif ($ReadOnly) {
        Say 'Note: -ReadOnly only applies to an API this script starts; the running one is left as it is.' 'Yellow'
    }
    if ($needUi) {
        $uiArgs = '"{0}"' -f $ViteBin
        if ($ViteArgs) { $uiArgs += ' ' + $ViteArgs }
        $uiProc = Start-Child 'Frontend' $node $uiArgs $FrontendDir $UiPort @{ AETHER_UI_PORT = "$UiPort"; AETHER_API_TARGET = "http://127.0.0.1:$ApiPort" }
        Say ("Starting frontend (pid {0}): vite on port {1}" -f $uiProc.Process.Id, $UiPort)
    }
    if ($Streamlit) {
        $stArgs = "-m streamlit run app.py --server.port $StreamlitPort --server.headless true"
        $stProc = Start-Child 'Streamlit' $python $stArgs $Root $StreamlitPort @{ PYTHONUNBUFFERED = '1' }
        Say ("Starting Streamlit (pid {0}) on port {1}" -f $stProc.Process.Id, $StreamlitPort)
    }

    # wait until everything answers; a service that exits meanwhile is reported at once
    $deadline = (Get-Date).AddSeconds($StartupTimeoutSec)
    $apiReady = -not $needApi; $uiReady = -not $needUi; $stReady = -not $Streamlit
    while (-not ($apiReady -and $uiReady -and $stReady)) {
        foreach ($o in $script:Owned) {
            if ($o.Process.HasExited) {
                Say ("ERROR: {0} exited during startup with code {1}." -f $o.Role, $o.Process.ExitCode) 'Red'
                Show-LogTail $o
                $exitCode = 1; throw 'startup-failed'
            }
        }
        if (-not $apiReady -and (Test-ApiReady)) { $apiReady = $true; Say "API ready:      $ApiUrl" 'Green' }
        if (-not $uiReady -and (Test-UiReady)) { $uiReady = $true; Say "Frontend ready: $UiUrl" 'Green' }
        if (-not $stReady -and (Invoke-Probe "http://localhost:$StreamlitPort/").Status -eq 200) { $stReady = $true; Say "Streamlit ready: http://localhost:$StreamlitPort/" 'Green' }
        if ($apiReady -and $uiReady -and $stReady) { break }
        if ((Get-Date) -gt $deadline) {
            $late = @()
            if (-not $apiReady) { $late += 'API' }
            if (-not $uiReady) { $late += 'frontend' }
            if (-not $stReady) { $late += 'Streamlit' }
            Say ("ERROR: not ready after {0} s: {1}. Stopping what this run started." -f $StartupTimeoutSec, ($late -join ', ')) 'Red'
            foreach ($o in $script:Owned) { Show-LogTail $o }
            $exitCode = 3; throw 'startup-timeout'
        }
        Start-Sleep -Milliseconds 400
    }

    # the real question: can the dashboard reach the backend through the Vite proxy?
    $proxy = Invoke-Probe $ProxyUrl
    if ($proxy.Status -ne 200) {
        Say ("ERROR: the frontend answers but its proxy to the API returned HTTP {0} ({1}). The frontend probably targets another API port (set AETHER_API_TARGET)." -f $proxy.Status, $ProxyUrl) 'Red'
        $exitCode = 1; throw 'proxy-failed'
    }
    Say "Dashboard to backend through the proxy: OK ($ProxyUrl)" 'Green'
    Say ''
    Say "  Open:  http://localhost:$UiPort/" 'Cyan'
    Say "  API:   http://127.0.0.1:$ApiPort/api/v1/health" 'Cyan'
    if ($script:Owned.Count -eq 0) {
        Say 'Both services were already running; this run started nothing and has nothing to supervise.' 'Yellow'
    } else {
        Say '  Logs:  .aether\logs\   (Ctrl+C stops what this run started)' 'DarkGray'
        Say ''
        while ($true) {
            foreach ($o in $script:Owned) {
                if ($o.Process.HasExited) {
                    Say ("ERROR: {0} stopped unexpectedly (exit code {1}). Stopping what this run started." -f $o.Role, $o.Process.ExitCode) 'Red'
                    Show-LogTail $o
                    $exitCode = 1; throw 'service-died'
                }
            }
            Start-Sleep -Seconds 1
        }
    }
} catch {
    if ($exitCode -eq 0) {
        Say ("ERROR: {0}" -f $_.Exception.Message) 'Red'
        $exitCode = 1
    }
} finally {
    # runs on normal end, on an error, and on Ctrl+C
    Stop-Owned
}
exit $exitCode
