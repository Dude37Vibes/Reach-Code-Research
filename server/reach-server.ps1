# Reach Server launcher: start, stop and status.
#   reach-server.ps1 start [-Open]   start everything; this window then runs the model server and restarts it if it
#                                    stops unexpectedly. The split between graphics and system memory is worked out
#                                    again at every start from what is free at that moment (fit.ps1)
#   reach-server.ps1 stop            stop everything cleanly
#   reach-server.ps1 status          one line per part
#   reach-server.ps1 setup-docker    download the research tools' pinned images and build the code sandbox
#   reach-server.ps1 renew-docker    the same for the parts that this version of Reach changed (start runs it by itself)
#   reach-server.ps1 bake            bake the lighting of the maps that the Reach App sent here (bake.ps1); the model is
#                                    away meanwhile and comes back by itself
#   reach-server.ps1 check-model     load the model once on a spare port, ask it one short question, stop it
#                                    (prints MODEL OK when it answered); the installer runs this
# Installed layout: <program>\versions\<x.y.z>\ holds this file and the rest of one Reach version; <program>\llama and
# <program>\python are shared by all versions; <program>\reach-server.json (written by the installer) names the data
# folder. Run from a source folder, the program folder is this folder and REACH_DATA names the data folder.
param([Parameter(Position = 0)][ValidateSet('start', 'stop', 'status', 'setup-docker', 'renew-docker', 'check-model', 'bake', 'report')][string]$Action = 'status', [switch]$Open)
$ErrorActionPreference = 'Stop'
$Ver = $PSScriptRoot
$Home_ = if ((Split-Path -Leaf (Split-Path -Parent $Ver)) -eq 'versions') { Split-Path -Parent (Split-Path -Parent $Ver) } else { $Ver }
$cfgFile = Join-Path $Home_ 'reach-server.json'
$Data = $env:REACH_DATA
if (-not $Data -and (Test-Path $cfgFile)) {
    try { $Data = (Get-Content $cfgFile -Raw -Encoding UTF8 | ConvertFrom-Json).data } catch {}
    if (-not $Data) {          # never go on with another, empty data folder
        Write-Host "Reach's record of its data folder is damaged ($cfgFile). Run the installer again to repair it: $Home_\Reach Server Setup.exe. Your chats and notebooks are not affected." -ForegroundColor Red
        if ($Action -eq 'start') { try { [void](Read-Host 'Press Enter to close') } catch {} }
        exit 1
    }
}
if (-not $Data) { $Data = Join-Path $env:ProgramData 'Reach' }
$App = Join-Path $Ver 'app'
$RD = Join-Path $Data 'reach-data'
$Settings = Join-Path $Data 'settings'
$Log = Join-Path $RD 'restart.log'
foreach ($d in $RD, $Settings, (Join-Path $Data 'notebook'), (Join-Path $Data 'models')) { New-Item -ItemType Directory -Force $d | Out-Null }

# An error ends this script. Its window stays open when the user started it from a shortcut (from Explorer), so it can be read.
function Wait-Reader {
    try {
        $me = Get-CimInstance Win32_Process -Filter "ProcessId=$PID"
        if ((Get-Process -Id $me.ParentProcessId).ProcessName -ne 'explorer') { return }
        $host.UI.RawUI.WindowTitle = 'Reach Server - a problem: open this window'
        Read-Host 'Press Enter to close'
    } catch {}
}
trap {
    Write-Host "$_" -ForegroundColor Red
    [Console]::Error.WriteLine("$_ ($($_.InvocationInfo.ScriptLineNumber))")
    try { Write-Log "error: $_" } catch {}
    if ($Lock) { $Lock.Close() }
    Wait-Reader
    exit 1
}
function Write-Log([string]$t) { Add-Content -Path $Log -Encoding UTF8 -Value ("{0} {1}" -f (Get-Date -Format s), $t) }

# ---------------------------------------------------------------- settings (server.ini)
function Read-Ini([string]$path) {
    $ini = @{}; $sec = ''
    foreach ($line in Get-Content $path -Encoding UTF8) {
        $l = $line.Trim()
        if (-not $l -or $l.StartsWith(';') -or $l.StartsWith('#')) { continue }
        if ($l -match '^\[(.+)\]$') { $sec = $Matches[1].Trim().ToLower(); continue }
        $i = $l.IndexOf('=')
        if ($i -gt 0) { $ini["$sec.$($l.Substring(0, $i).Trim().ToLower())"] = $l.Substring($i + 1).Trim() }
    }
    return $ini
}
$iniPath = Join-Path $Settings 'server.ini'
if (-not (Test-Path $iniPath)) { Copy-Item (Join-Path $Ver 'templates\server.ini') $iniPath }
$ini = Read-Ini $iniPath
function Get-Setting([string]$key, [string]$default = '') {
    $v = $ini[$key]
    if ($null -eq $v -or $v -eq '') { return $default }
    return $v.Replace('%DATA%', $Data).Replace('%HOME%', $Home_)
}
$GatewayPort = [int](Get-Setting 'server.gateway_port' '8080')
$ModelPort = [int](Get-Setting 'server.model_port' '8081')
$Project = Get-Setting 'research.compose_project' 'reach'
$Ldr = "$Project-local-deep-research-1"
$Python = Join-Path $Home_ 'python\python.exe'
if (-not (Test-Path $Python)) { $Python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source }
$Llama = Join-Path $Home_ 'llama\llama-server.exe'
$Again = "Run the Reach Server installer again: $Home_\Reach Server Setup.exe"
$Flag = Join-Path $RD 'stopping.flag'
$ModelPid = Join-Path $RD 'model-server.pid'
$GatewayPid = Join-Path $RD 'gateway.pid'
$LauncherPid = Join-Path $RD 'launcher.pid'
$FitFile = Join-Path $RD 'fit.json'
$Context = [int](Get-Setting 'model.context' '131072')
. (Join-Path $Ver 'fit.ps1')

function Get-Docker {
    $mode = (Get-Setting 'research.docker' 'auto').ToLower()
    if ($mode -eq 'off') { return $null }
    $d = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
    if (Test-Path $d) { return $d }
    $c = Get-Command docker.exe -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return $null
}
$Docker = Get-Docker

function Invoke-Docker([string[]]$DockerArgs, [int]$TimeoutSec = 60) {
    # Docker can hang; never wait on it forever. Returns $null on failure or timeout.
    if (-not $Docker) { return $null }
    $psi = New-Object Diagnostics.ProcessStartInfo $Docker
    $psi.Arguments = ($DockerArgs | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true
    foreach ($k in 'REACH_RESEARCH_SCRIPTS', 'REACH_SEARXNG_CONFIG', 'REACH_SEARXNG_SECRET', 'REACH_LDR_PORT', 'REACH_GATEWAY_PORT', 'LDR_LLM_LLAMACPP_API_KEY') {
        $v = [Environment]::GetEnvironmentVariable($k); if ($v) { $psi.EnvironmentVariables[$k] = $v }
    }
    try { $p = [Diagnostics.Process]::Start($psi) } catch { return $null }
    $out = $p.StandardOutput.ReadToEndAsync(); $null = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutSec * 1000)) { try { $p.Kill() } catch {}; return $null }
    if ($p.ExitCode -ne 0) { return $null }
    return , @($out.Result -split "`r?`n" | Where-Object { $_ -ne '' })
}

function Stop-Tree([int]$id) {
    # ends a process and everything it started, except this script and whatever started it in between: an update begun
    # from the Account page runs under the gateway, and must survive the gateway being stopped
    $all = @(Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, CreationDate)
    $by = @{}; foreach ($p in $all) { $by[[int]$p.ProcessId] = $p }
    $keep = @{}; $x = [int]$PID
    while ($x -and $x -ne $id -and $by.ContainsKey($x) -and -not $keep.ContainsKey($x)) { $keep[$x] = 1; $x = [int]$by[$x].ParentProcessId }
    $todo = New-Object Collections.Generic.List[int]; $todo.Add($id)
    for ($i = 0; $i -lt $todo.Count; $i++) {
        $me = $by[$todo[$i]]
        foreach ($p in $all) {
            $c = [int]$p.ProcessId
            # a child is younger than its parent (parent ids can be reused)
            if ([int]$p.ParentProcessId -eq $todo[$i] -and $me -and $p.CreationDate -ge $me.CreationDate -and -not $keep.ContainsKey($c) -and -not $todo.Contains($c)) { $todo.Add($c) }
        }
    }
    foreach ($c in $todo) { if (-not $keep.ContainsKey($c)) { Stop-Process -Id $c -Force -ErrorAction SilentlyContinue } }
    $deadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $deadline -and @($todo | Where-Object { -not $keep.ContainsKey($_) -and (Get-Process -Id $_ -ErrorAction SilentlyContinue) }).Count) { Start-Sleep -Milliseconds 300 }
}

$Still = @()          # what Stop could not end
function Stop-ByPidFile([string]$file, [string]$commandHas = '') {
    if (-not (Test-Path $file)) { return }
    $id = 0
    if ([int]::TryParse(((Get-Content $file -Raw) + '').Trim(), [ref]$id) -and $id -ne $PID) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$id" -ErrorAction SilentlyContinue
        # only a process that is ours (a pid can be reused by another program)
        $ours = $p -and $(if ($commandHas) { ([string]$p.CommandLine).IndexOf($commandHas, [StringComparison]::OrdinalIgnoreCase) -ge 0 }
                          else { ([string]$p.ExecutablePath).StartsWith($Home_ + '\', [StringComparison]::OrdinalIgnoreCase) })
        if ($ours) {
            Stop-Tree $id
            if (Get-Process -Id $id -ErrorAction SilentlyContinue) { $script:Still += "$($p.Name) (process $id)"; return }     # the file stays, so the next stop finds it
        }
    }
    Remove-Item $file -ErrorAction SilentlyContinue
}

function Test-Url([string]$url, [int]$TimeoutSec = 3) {
    try { $r = Invoke-WebRequest $url -UseBasicParsing -TimeoutSec $TimeoutSec; return $r.StatusCode -lt 500 } catch {
        if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode -lt 500 }; return $false }
}

# bake.ps1 holds this file open for as long as it runs; Windows releases it when that window ends, however it ends
$BakeLock = Join-Path $Data 'downloads\map-bakes\bake.lock'
function Test-Bake {
    if (-not (Test-Path $BakeLock)) { return $false }
    try { [IO.File]::Open($BakeLock, 'Open', 'Read', 'ReadWrite').Close(); return $false } catch { return $true }
}
function Wait-Bake {
    if (-not (Test-Bake)) { return }
    Write-Host "A map's lighting is being baked in another window, so the model is away. It is started again when that is done."
    Write-Log 'the model waits for a bake'
    while ((Test-Bake) -and -not (Test-Path $Flag)) { Start-Sleep 2 }
    Start-Sleep 3              # the card's memory is given back a moment after the compiler ends
}

# ---------------------------------------------------------------- status
if ($Action -eq 'status') {
    "program  $Home_"
    "data     $Data"
    "gateway  " + $(if (Test-Url "http://127.0.0.1:$GatewayPort/reach/login") { "running on port $GatewayPort" } else { 'not running' })
    "model    " + $(if (Test-Url "http://127.0.0.1:$ModelPort/health") { "running on port $ModelPort" } else { 'not running' })
    "docker   " + $(if (-not $Docker) { 'not used' } elseif (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15) { 'running' } else { 'installed, not running' })
    exit 0
}

# ---------------------------------------------------------------- stop
function Stop-Reach {
    Set-Content -Path $Flag -Value 'stop' -Encoding ASCII
    Write-Host 'Stopping the model server and its tool helpers...'
    # the launcher goes first: its loop would otherwise start the model again
    Stop-ByPidFile $LauncherPid $Home_
    Stop-ByPidFile $ModelPid
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-cleanup.ps1') -Data $Data -LdrContainer $Ldr -KillOrphans -Containers
    if ($Docker) {
        Write-Host 'Stopping the research tools...'
        $env:REACH_RESEARCH_SCRIPTS = Join-Path $Data 'research-scripts'; $env:REACH_SEARXNG_CONFIG = Join-Path $Data 'searxng'
        Invoke-Docker @('compose', '-p', $Project, '-f', (Join-Path $Ver 'research\docker-compose.yml'), 'stop') 120 | Out-Null
    }
    Write-Host 'Stopping the gateway...'
    Stop-ByPidFile $GatewayPid
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-cleanup.ps1') -Data $Data -LdrContainer $Ldr -Report 'stop'
    # the two ports as well: something of Reach's that no file named would still answer there
    foreach ($c in @(Get-NetTCPConnection -State Listen -LocalPort $GatewayPort, $ModelPort -ErrorAction SilentlyContinue | Sort-Object OwningProcess -Unique)) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" -ErrorAction SilentlyContinue
        if (-not $p) { continue }
        if (([string]$p.ExecutablePath).StartsWith($Home_ + '\', [StringComparison]::OrdinalIgnoreCase)) { $script:Still += "$($p.Name) (process $($p.ProcessId)) on port $($c.LocalPort)" }
        else { Write-Host "Port $($c.LocalPort) is used by another program: $($p.Name)." }
    }
    Write-Log $(if ($Still) { "stop: still running: $($Still -join ', ')" } else { 'stopped' })
}
if ($Action -eq 'stop') {
    Stop-Reach
    if (-not $Still) { Write-Host 'Reach is stopped.'; exit 0 }
    Write-Host "Reach could not be stopped completely. Still running: $($Still -join ', '). Try again, or restart Windows." -ForegroundColor Red
    Wait-Reader
    exit 1
}

# ---------------------------------------------------------------- the model server's arguments
# The KV cache type (q8_0), sampling and reasoning are fixed here, not settings. $fit comes from fit.ps1.
function Get-ModelArgs([int]$port, [string]$mcpFile, $fit, [string]$exe) {
    $a = @('-m', (Get-Setting 'model.model'), '--alias', 'reach-research-code', '--host', '127.0.0.1', '--port', "$port",
           '-c', "$Context", '-np', '1', '-b', '2048', '-ub', "$($fit.Ubatch)",
           '-ctk', 'q8_0', '-ctv', 'q8_0', '--jinja', '--temp', '1.0', '--top-p', '0.95', '--top-k', '20',
           '--webui-config-file', (Join-Path $Ver 'templates\webui-config.json'),
           '--api-key-file', (Join-Path $RD 'model-key.txt'),
           '--cors-origins', "http://127.0.0.1:$port,http://localhost:$port")
    if ($mcpFile) { $a += @('--mcp-servers-config', $mcpFile) }
    $a += @('-fit', 'off', '-ngl', "$($fit.GpuLayers)")
    if ($fit.GpuLayers -gt 0) { $a += @('--n-cpu-moe', "$($fit.CpuMoe)") } else { $a += @('--device', 'none') }
    $mm = Get-Setting 'model.mmproj'
    if ($mm -and (Test-Path $mm)) { $a += @('--mmproj', $mm, '--no-mmproj-offload', '--image-min-tokens', '1024') }
    if ($fit.Mlock -and (Get-Setting 'model.mlock' 'yes') -eq 'yes') { $a += @('--load-mode', 'mlock') }
    $extra = Get-Setting 'model.extra'
    if ($extra) { $a += ($extra -split '\s+' | Where-Object { $_ }) }
    return , $a
}

function Save-Fit($hw, $fit, [int]$margin, [string]$state, $freeAfter) {
    $o = [ordered]@{ at = (Get-Date -Format s); state = $state; gpu = $hw.Gpu; vram_total = $hw.VramTotal; vram_free = $hw.VramFree; ram_total = $hw.RamTotal; ram_free = $hw.RamFree
        gpu_layers = $fit.GpuLayers; n_cpu_moe = $fit.CpuMoe; ubatch = $fit.Ubatch; needs_vram = $fit.GpuNeed; needs_ram = $fit.RamNeed; margin = $margin; vram_free_after = $freeAfter
        context = $Context; why = $fit.Why; warning = $fit.Warning }
    [IO.File]::WriteAllText($FitFile, ($o | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))
}

function Start-Fitted([int]$port, [string]$mcpFile, [string]$logFile) {
    # Reads the memory free now, works out the split, starts the model and waits until it answers /health. If it fails
    # to load, or less than the margin is left free afterwards, it takes more off the card and tries again: 3 tries
    # with the card, then the processor alone. Returns the running process, or $null (with the reason on screen and in the log).
    $want = [int](Get-Setting 'model.fit_margin_mib' '1024')
    $manual = (Get-Setting 'model.fit' 'auto') -eq 'manual'
    $m = [pscustomobject]@{ Fit = (Join-Path $Home_ 'llama\llama-fit-params.exe'); Model = (Get-Setting 'model.model'); Mmproj = (Get-Setting 'model.mmproj'); Context = $Context }
    $margin = $want + 256          # the driver's own use on top of the estimate
    $tried = @()
    for ($try = 1; $try -le 4; $try++) {
        Wait-Bake
        if (Test-Path $Flag) { return $null }
        $hw = Get-Hardware
        if ($hw.GpuIndex -ge 0) { $env:CUDA_DEVICE_ORDER = 'PCI_BUS_ID'; $env:CUDA_VISIBLE_DEVICES = "$($hw.GpuIndex)" }
        Write-Host 'Working out how the model fits this PC right now...'
        if ($manual) {
            $fit = Test-ManualFit $hw $m $want ([int](Get-Setting 'model.gpu_layers' '999')) ([int](Get-Setting 'model.n_cpu_moe' '0')) ([int](Get-Setting 'model.ubatch' '2048')) $true
        }
        else { $fit = Find-Fit $hw $m $margin -CpuOnly:($try -eq 4) }
        $line = "card '$($hw.Gpu)' $($hw.VramFree) of $($hw.VramTotal) MiB free, memory $($hw.RamFree) of $($hw.RamTotal) MiB free: layers on card $($fit.GpuLayers), expert layers in memory $($fit.CpuMoe), batch $($fit.Ubatch), margin $want MiB ($($fit.Why))"
        Write-Host "  $line"; Write-Log "fit try $($try): $line"
        if ($fit.Warning) { Write-Host "  $($fit.Warning)" -ForegroundColor Yellow; Write-Log "fit warning: $($fit.Warning)" }
        if (-not $fit.Ok) {
            Save-Fit $hw $fit $want 'does not fit' $null
            Write-Host $fit.Why -ForegroundColor Red
            Write-Host "Reach was not started. You can: close other programs and start Reach again; add memory to this PC; use a smaller model; or set a smaller context in $iniPath (shorter chats fit before Reach has to summarise them)."
            Write-Log "not started: $($fit.Why)"
            return $null
        }
        $a = Get-ModelArgs $port $mcpFile $fit
        $sp = @{ FilePath = $Llama; ArgumentList = ($a | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }); WorkingDirectory = (Split-Path $Llama); PassThru = $true }
        if ($logFile) { $sp.WindowStyle = 'Hidden'; $sp.RedirectStandardError = $logFile; $sp.RedirectStandardOutput = "$logFile.out" } else { $sp.NoNewWindow = $true }
        Write-Host 'Starting the model (this takes a minute or two)...'
        $p = Start-Process @sp
        $null = $p.Handle          # keeps the exit code readable
        if (-not $logFile) { Set-Content -Path $ModelPid -Value $p.Id -Encoding ASCII }
        $deadline = (Get-Date).AddMinutes(15)
        while (-not $p.HasExited -and (Get-Date) -lt $deadline -and -not (Test-Url "http://127.0.0.1:$port/health")) { Start-Sleep 2 }
        if (Test-Path $Flag) { if (-not $p.HasExited) { Stop-Tree $p.Id }; return $null }
        if (-not $p.HasExited -and (Get-Date) -lt $deadline) {
            $free = if ($fit.GpuLayers -gt 0) { (Get-Hardware).VramFree } else { $null }
            if ($null -eq $free -or $free -ge $want -or $manual) {
                if ($null -ne $free -and $free -lt $want) { $fit.Warning += " Only $free MiB of graphics memory is left free (margin: $want MiB)." ; Write-Host $fit.Warning -ForegroundColor Yellow }
                Save-Fit $hw $fit $want 'running' $free
                Write-Log "model running$(if ($null -ne $free) { "; $free MiB of graphics memory left free" })"
                return $p
            }
            $why = "only $free MiB of graphics memory was left free"
            $margin += ($want - $free) + 256
        }
        else { $why = $(if ($p.HasExited) { "it stopped while loading (code $($p.ExitCode))" } else { 'it did not finish loading in 15 minutes' }); $margin += 1024 }
        $tried += "try $($try): $($fit.GpuLayers) layers on the card, $($fit.CpuMoe) expert layers in memory: $why"
        Write-Log "fit try $try failed: $why"
        Write-Host "  That didn't work: $why." -ForegroundColor Yellow
        if (-not $p.HasExited) { Stop-Tree $p.Id }
        Remove-Item $ModelPid -ErrorAction SilentlyContinue
        if ($manual -or $fit.GpuLayers -eq 0) { break }
        Start-Sleep 3              # the card's memory is given back a moment after the process ends
    }
    Save-Fit $hw $fit $want 'failed' $null
    Write-Host 'The model could not be started. What was tried:' -ForegroundColor Red
    $tried | ForEach-Object { Write-Host "  $_" }
    Write-Host "Close games and other programs that use the graphics card or a lot of memory, then start Reach again. Details: $Log"
    Write-Log 'gave up: the model could not be started'
    return $null
}

function Set-DockerEnv {
    $scripts = Join-Path $Data 'research-scripts'
    New-Item -ItemType Directory -Force $scripts | Out-Null
    Copy-Item (Join-Path $Ver 'research\scripts\*') $scripts -Force
    Copy-Item (Join-Path $App 'pace.py') $scripts -Force
    $sx = Join-Path $Data 'searxng'
    New-Item -ItemType Directory -Force $sx | Out-Null
    Copy-Item (Join-Path $Ver 'templates\searxng\settings.yml') (Join-Path $sx 'settings.yml') -Force
    $env:REACH_RESEARCH_SCRIPTS = $scripts; $env:REACH_SEARXNG_CONFIG = $sx
    $env:REACH_SEARXNG_SECRET = (Get-Content (Join-Path $RD 'searxng-secret.txt') -Raw).Trim()
    $env:REACH_LDR_PORT = Get-Setting 'research.ldr_port' '5000'
    $env:REACH_GATEWAY_PORT = "$GatewayPort"
    $env:LDR_LLM_LLAMACPP_API_KEY = (Get-Content (Join-Path $RD 'service-key.txt') -Raw).Trim()
}

$Sandbox = if ($env:REACH_SANDBOX_IMAGE) { $env:REACH_SANDBOX_IMAGE } else { 'reach-sandbox:1' }   # the variable is for tests
# The fingerprint of the sandbox files up to 1.6.8. Images built before 1.6.8 carry none, and were all made from these files.
$FirstSandbox = '76d42d02173453c4be427a9c4569b37afc8f984be9a652804a7059cb1e557fba'
$FirstBase = '0a875ed9fe8106327af30255166b9d7848c8ddef342251e78bcd9111b2157214'          # their Dockerfile, as in build-sandbox.ps1
function Get-StaleImages {
    # the pinned browser when it isn't on this PC, and the code sandbox when it was built from other files than this version's
    $stale = @()
    $pw = (Get-Content (Join-Path $Ver 'externals.json') -Raw -Encoding UTF8 | ConvertFrom-Json).images.'playwright-mcp'
    if ($null -eq (Invoke-Docker @('image', 'inspect', $pw, '--format', '{{.Id}}') 30)) { $stale += $pw }
    $hash = & (Join-Path $Ver 'build-sandbox.ps1') -HashOnly
    $labels = Invoke-Docker @('image', 'inspect', $Sandbox, '--format', '{{json .Config.Labels}}') 30
    $made = if ($null -eq $labels) { '' } elseif ("$labels" -match '"reach\.sandbox":"([0-9a-f]+)"') { $Matches[1] } else { $FirstSandbox }
    if ($made -ne $hash) { $stale += 'sandbox' }
    return , $stale
}

function Start-Renewal {
    # The browser and the code sandbox, when one is missing or from another version. In the background, after Reach answers:
    # a version that never gets that far leaves the images as they are for the version Reach goes back to.
    $stale = Get-StaleImages
    if (-not $stale.Count) { return $null }
    $load = @()
    if (@($stale | Where-Object { $_ -ne 'sandbox' }).Count) { $load += 'the browser (about 1.7 GB)' }
    if ($stale -contains 'sandbox') {
        $labels = Invoke-Docker @('image', 'inspect', $Sandbox, '--format', '{{json .Config.Labels}}') 30
        $base = (Get-FileHash (Join-Path $Ver 'sandbox\Dockerfile') -Algorithm SHA256).Hash.ToLowerInvariant()
        $was = if ("$labels" -match '"reach\.sandbox-base":"([0-9a-f]+)"') { $Matches[1] } else { $FirstBase }
        if ($null -eq $labels -or $was -ne $base) { $load += 'the code sandbox (several hundred MB)' }
        else { Write-Host 'The code sandbox gets the new scripts of this version in the background; nothing is downloaded for it.' }
    }
    if ($load.Count) { Write-Host "Downloading in the background: $($load -join ' and '). You can use Reach meanwhile." }
    return Start-Process powershell -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" renew-docker" -WindowStyle Hidden -PassThru
}

function Show-Renewal {
    $left = Get-StaleImages
    if (-not $left.Count) { Write-Host 'The browser and the code sandbox are ready.'; return }
    foreach ($s in $left) {
        $what = if ($s -eq 'sandbox') { 'code sandbox' } else { 'browser' }
        $image = if ($s -eq 'sandbox') { $Sandbox } else { $s }
        $there = $null -ne (Invoke-Docker @('image', 'inspect', $image, '--format', '{{.Id}}') 30)
        Write-Host "The $what could not be prepared: $(if ($there) { 'the older one stays in use' } else { 'that tool is missing for now' }). The next start of Reach tries again." -ForegroundColor Yellow
    }
}

# ---------------------------------------------------------------- renew-docker
if ($Action -eq 'renew-docker') {
    foreach ($s in (Get-StaleImages)) {
        Write-Log "renewing $s"
        if ($s -eq 'sandbox') { & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Ver 'build-sandbox.ps1') -Tag $Sandbox; $ok = $LASTEXITCODE -eq 0 }
        else { $ok = $null -ne (Invoke-Docker @('pull', $s) 3600) }
        $n = if ($s -eq 'sandbox' -and $ok) { Invoke-Docker @('image', 'inspect', $Sandbox, '--format', '{{json .Config.Labels}}') 30 }
        if ("$n" -match '"reach\.sandbox-builds":"(\d+)"' -and [int]$Matches[1] -ge 10) { Write-Log "the sandbox was updated $($Matches[1]) times in a row by laying new scripts over it; a full build would make it smaller" }
        Write-Log $(if ($ok) { "renewed $s" } else { "could not renew $s; the next start tries again" })
    }
    exit 0
}

# ---------------------------------------------------------------- setup-docker
if ($Action -eq 'setup-docker') {
    if (-not $Docker) { Write-Host 'Docker Desktop is not installed (or research.docker = off in server.ini).'; Wait-Reader; exit 1 }
    if (-not (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15)) {
        $dd = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
        if (Test-Path $dd) { Write-Host 'Starting Docker Desktop...'; Start-Process $dd }
        $deadline = (Get-Date).AddMinutes(5)
        while ((Get-Date) -lt $deadline -and -not (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15)) { Start-Sleep 5 }
    }
    if (-not (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15)) { Write-Host 'Docker is not running. Start Docker Desktop, then run this again.'; Wait-Reader; exit 1 }
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-keys.ps1') -Data $Data
    Set-DockerEnv
    $ok = $true
    Write-Host 'Downloading the research tools (Local Deep Research and SearXNG)...'
    if ($null -eq (Invoke-Docker @('compose', '-p', $Project, '-f', (Join-Path $Ver 'research\docker-compose.yml'), 'pull') 3600)) { Write-Host 'That download failed.'; $ok = $false }
    $pw = (Get-Content (Join-Path $Ver 'externals.json') -Raw -Encoding UTF8 | ConvertFrom-Json).images.'playwright-mcp'
    Write-Host 'Downloading the browser (Playwright)...'
    if ($null -eq (Invoke-Docker @('pull', $pw) 3600)) { Write-Host 'That download failed.'; $ok = $false }
    Write-Host 'Building the code sandbox...'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Ver 'build-sandbox.ps1') -Tag $Sandbox
    if ($LASTEXITCODE -ne 0) { $ok = $false }
    $env:REACH_SEARXNG_SECRET = $null
    if ($ok) { Write-Host 'RESEARCH TOOLS READY'; Write-Log 'setup-docker: ready'; exit 0 }
    Write-Log 'setup-docker: incomplete'
    Write-Host 'Not everything is ready; the lines above say what failed. Run this again later: what is already there stays.'
    Wait-Reader; exit 1
}

# ---------------------------------------------------------------- check-model
if ($Action -eq 'check-model') {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-keys.ps1') -Data $Data
    $port = $ModelPort + 1000
    $key = (Get-Content (Join-Path $RD 'model-key.txt') -Raw).Trim()
    $logf = Join-Path $RD 'check-model.log'
    Remove-Item $Flag -ErrorAction SilentlyContinue
    $t0 = Get-Date; $ok = $false
    $p = Start-Fitted $port $null $logf
    try {
        if ($p) {
            $body = @{ model = 'reach-research-code'; max_tokens = 400; messages = @(@{ role = 'user'; content = 'Reply with the single word: ready' }) } | ConvertTo-Json -Depth 4
            try {
                $r = Invoke-RestMethod "http://127.0.0.1:$port/v1/chat/completions" -Method Post -Body $body -ContentType 'application/json' -Headers @{ Authorization = "Bearer $key" } -TimeoutSec 600
                $ok = [bool]$r.choices
            } catch { Write-Host "The model loaded but didn't answer: $($_.Exception.Message)" }
        }
        $secs = [int]((Get-Date) - $t0).TotalSeconds
        if ($ok) { Write-Host "MODEL OK (loaded and answered in $secs s)" } else { Write-Host "The model didn't load and answer (after $secs s). The end of its log:"; Get-Content $logf -Tail 15 -ErrorAction SilentlyContinue }
    }
    finally { if ($p -and -not $p.HasExited) { Stop-Tree $p.Id } }
    if ($ok) { exit 0 } else { exit 1 }
}

# ---------------------------------------------------------------- problem report
if ($Action -eq 'report') {          # a file on the desktop; it also works when Reach doesn't start
    $env:REACH_HOME = $Home_; $env:REACH_DATA = $Data
    Write-Host 'Collecting what helps to find a fault. Nothing is sent anywhere.'
    if ($Python) { & $Python -u -I (Join-Path $App 'report.py') } else { Write-Host "Python is missing from $Home_\python. $Again" -ForegroundColor Red }
    if (-not [Console]::IsInputRedirected) { try { [void](Read-Host 'Press Enter to close') } catch {} }
    exit $(if ($Python) { $LASTEXITCODE } else { 1 })
}

# ---------------------------------------------------------------- bake
if ($Action -eq 'bake') { . (Join-Path $Ver 'bake.ps1'); exit $BakeCode }

# ---------------------------------------------------------------- start
# one launcher per data folder: the open lock file is released by Windows when this window ends, however it ends
try { $Lock = [IO.File]::Open((Join-Path $RD 'launcher.lock'), 'OpenOrCreate', 'ReadWrite', 'None') }
catch {
    Write-Host 'Reach is already running (or starting).'
    if ($Open) { Start-Process "http://localhost:$GatewayPort/" }
    exit 0
}
Remove-Item $Flag -ErrorAction SilentlyContinue
Stop-ByPidFile $ModelPid          # left over if an earlier window was closed by force
Set-Content -Path $LauncherPid -Value $PID -Encoding ASCII
$env:REACH_CONTEXT = "$Context"; $env:REACH_KEEP_REASONING = Get-Setting 'model.keep_reasoning' 'yes'
$host.UI.RawUI.WindowTitle = 'Reach Server - close with "Stop Reach" in the Start menu'
if (-not (Test-Path $Llama)) { throw "llama-server.exe is missing from $Home_\llama. $Again" }
if (-not $Python) { throw "Python is missing from $Home_\python. $Again" }

Write-Host 'Preparing Reach''s private keys...'
& powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-keys.ps1') -Data $Data

# the Start menu entries for baking maps and for the problem report are made here, beside "Stop Reach": updates don't make shortcuts
foreach ($entry in @('Bake map lighting (CS2)', 'bake'), @('Save a problem report', 'report')) { try {
    $menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Reach Server'
    $link = Join-Path $menu "$($entry[0]).lnk"
    if ((Test-Path "$menu\Stop Reach.lnk") -and -not (Test-Path $link)) {
        $sh = New-Object -ComObject WScript.Shell
        $l = $sh.CreateShortcut("$menu\Stop Reach.lnk")
        if ($l.Arguments.EndsWith("`"$Home_\reach.ps1`" stop", [StringComparison]::OrdinalIgnoreCase)) {          # this copy of Reach's own
            $to = $sh.CreateShortcut($link)
            $to.TargetPath = $l.TargetPath; $to.Arguments = $l.Arguments -replace 'stop$', $entry[1]; $to.IconLocation = $l.IconLocation
            $to.Save()
        }
    }
} catch { Write-Log "the Start menu entry '$($entry[0])' was not made: $_" } }

$env:REACH_HOME = $Home_; $env:REACH_DATA = $Data
$env:REACH_GATEWAY_PORT = "$GatewayPort"; $env:REACH_UPSTREAM_PORT = "$ModelPort"
$env:REACH_LDR_CONTAINER = $Ldr
$env:LDR_LLM_LLAMACPP_API_KEY = (Get-Content (Join-Path $RD 'service-key.txt') -Raw).Trim()

# Docker and the research tools (optional)
$dockerUp = $false
if ($Docker) {
    if (-not (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15)) {
        $dd = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
        if (Test-Path $dd) { Write-Host 'Starting Docker Desktop...'; Start-Process $dd }
        $deadline = (Get-Date).AddMinutes(4)
        while ((Get-Date) -lt $deadline -and -not (Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15)) { Start-Sleep 5 }
    }
    $dockerUp = [bool](Invoke-Docker @('info', '--format', '{{.ServerVersion}}') 15)
    if (-not $dockerUp) { Write-Host 'Docker did not start in 4 minutes: Reach starts without web search, deep research, the browser and the sandbox.' -ForegroundColor Yellow; Write-Log 'docker not available' }
}
if ($dockerUp) {
    Write-Host 'Clearing anything left from an earlier run...'
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-cleanup.ps1') -Data $Data -LdrContainer $Ldr -KillOrphans -Containers
    # the research container's helper scripts come from the program folder (updates replace them); the
    # page reader's own Python environment is made inside the scripts folder on first use and kept
    Set-DockerEnv
    Write-Host 'Starting the research tools...'
    $images = Invoke-Docker @('compose', '-p', $Project, '-f', (Join-Path $Ver 'research\docker-compose.yml'), 'config', '--images') 30
    $missing = @($images | Where-Object { $_ -and $null -eq (Invoke-Docker @('image', 'inspect', $_, '--format', '{{.Id}}') 30) })
    if ($missing.Count) { Write-Host "Downloading first, because it isn't on this PC yet: $(($missing | ForEach-Object { ($_ -split '[:@]')[0] }) -join ' and ') (up to about 5 GB). This can take several minutes." }
    $up = Invoke-Docker @('compose', '-p', $Project, '-f', (Join-Path $Ver 'research\docker-compose.yml'), 'up', '-d') 600
    if ($null -eq $up) { Write-Host 'The research tools did not start, so web search, deep research and reading pages and PDFs are missing for now. The next start tries again; see "docker compose logs" for details.' -ForegroundColor Yellow; Write-Log 'research tools did not start' }
    $deadline = (Get-Date).AddMinutes(2)
    while ((Get-Date) -lt $deadline -and $null -eq (Invoke-Docker @('exec', $Ldr, 'true') 15)) { Start-Sleep 3 }
    $env:REACH_SEARXNG_SECRET = $null
}

# the tool servers the model can use: all of them with Docker, the ones that don't need it without
$tpl = Get-Content (Join-Path $Ver 'templates\mcp.template.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$servers = [ordered]@{}
foreach ($p in $tpl.mcpServers.PSObject.Properties) {
    $s = $p.Value
    if ($s.needs_docker -and -not $dockerUp) { continue }
    $cmd = if ($s.command -eq '{{DOCKER}}') { $Docker } else { $Python }
    $args_ = @($s.args | ForEach-Object { $_.Replace('{{APP}}', $App).Replace('{{DOCKER}}', "$Docker").Replace('{{LDR}}', $Ldr).Replace('{{GATEWAY_PORT}}', "$GatewayPort").Replace('{{CONTEXT}}', "$Context") })
    $servers[$p.Name] = [ordered]@{ command = $cmd; args = $args_; timeout_ms = $s.timeout_ms }
}
$mcp = Join-Path $Settings 'mcp.json'
[IO.File]::WriteAllText($mcp, (@{ mcpServers = $servers } | ConvertTo-Json -Depth 6), (New-Object Text.UTF8Encoding $false))

# the gateway (sign-in, saved chats, tools, updates)
Stop-ByPidFile $GatewayPid
Write-Host "Starting the gateway on port $GatewayPort..."
# cmd's >> keeps the log shared, so the tool helpers can append to it too; the gateway writes its own pid file
Start-Process -FilePath $env:ComSpec -ArgumentList "/c `"`"$Python`" -u -I `"$App\gateway.py`" >> `"$RD\gateway.log`" 2>&1`"" -WindowStyle Hidden

# the slow tool servers' lists of tools, so the model server has them at once (see mcp_ready.py); quick when they're there
if ($dockerUp) {
    Write-Host 'Checking the research tools (longer the first time)...'
    & $Python -I (Join-Path $App 'mcp_ready.py') --prepare $mcp | Write-Host
}

# the model server. Start-Fitted handles a failed load; a model that ran and then stopped is started again (with a fresh
# fit), unless that happens 3 times within a minute of being ready
$quick = 0; $opened = $false; $renewal = $null; $renewed = $false
$ip = (Get-NetIPConfiguration -ErrorAction SilentlyContinue | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } | Select-Object -First 1).IPv4Address.IPAddress
while (-not (Test-Path $Flag)) {
    $p = Start-Fitted $ModelPort $mcp ''
    if (-not $p) { if (-not (Test-Path $Flag)) { $Lock.Close(); Read-Host 'Press Enter to close' }; break }
    # the gateway was started a while ago: it answers by now, or something is wrong with it
    $up = $false
    for ($i = 0; $i -lt 15 -and -not $up -and -not (Test-Path $Flag); $i++) { $up = Test-Url "http://127.0.0.1:$GatewayPort/reach/api/health"; if (-not $up) { Start-Sleep 2 } }
    if (-not $up -and -not (Test-Path $Flag)) {
        Write-Host "Reach's page on port $GatewayPort did not start. The end of its log ($RD\gateway.log):" -ForegroundColor Red
        Get-Content "$RD\gateway.log" -Tail 15 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "  $_" }
        Write-Host "Close this window and start Reach again. If it happens again: $Again"
        Write-Log 'the gateway does not answer'
    }
    else { Write-Host "Reach is ready: http://localhost:$GatewayPort on this PC$(if ($ip) { ", or http://$($ip):$GatewayPort on other devices at home" })." }
    if ($up -and $Open -and -not $opened) { Start-Process "http://localhost:$GatewayPort/"; $opened = $true }
    $t0 = Get-Date
    if ($up -and $dockerUp -and -not $renewed) { $renewed = $true; try { $renewal = Start-Renewal } catch { Write-Log "renewal: $_" } }
    while (-not $p.WaitForExit(3000)) { if ($renewal -and $renewal.HasExited) { $renewal = $null; try { Show-Renewal } catch { Write-Log "renewal: $_" } } }
    Remove-Item $ModelPid -ErrorAction SilentlyContinue
    if (Test-Path $Flag) { break }
    $ran = [int]((Get-Date) - $t0).TotalSeconds
    $bake = Test-Bake
    if ($ran -ge 60 -or $bake) { $quick = 0 } else { $quick++ }
    Write-Log "model server stopped $ran s after it was ready, code $($p.ExitCode) (quick stops: $quick)"
    if ($quick -ge 3) {
        Write-Host "The model server stopped 3 times within a minute of starting, so Reach is not retrying. Its last messages are above, and in $Log." -ForegroundColor Red
        Write-Log 'gave up after 3 quick stops'
        $Lock.Close()
        Read-Host 'Press Enter to close'
        break
    }
    if (-not $bake) { Write-Host 'The model server stopped unexpectedly. Starting it again in 10 seconds...' -ForegroundColor Yellow }
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $App 'reach-cleanup.ps1') -Data $Data -LdrContainer $Ldr -KillOrphans -Containers
    if (-not $bake) { Start-Sleep 10 }
}
Remove-Item $LauncherPid -ErrorAction SilentlyContinue
