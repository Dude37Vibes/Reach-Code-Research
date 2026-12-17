# reach-server.ps1 bake: bakes the lighting of the maps that the Reach App sent to this PC (app\bakes.py). Dot-sourced by
# reach-server.ps1; the user starts it with "Bake map lighting (CS2)" in the Start menu. Nothing on the network can start it.
# Each job is a folder with a map file and the textures and models it uses. Nothing in it is run, and no text from it becomes part of a command, apart from the
# map's and those files' names, which bake-lighting.ps1 (this version's own) checks.
#
# Only the model stops, so the app can still ask how far the bake is. This script holds bake.lock open; the launcher waits
# for that file before it starts the model again. So the model comes back after an error, Ctrl+C or a closed window too.
$Bakes = Split-Path $BakeLock
$Baker = Join-Path $Ver 'bake-lighting.ps1'
if (-not (Test-Path $Baker)) { $Baker = Join-Path (Split-Path $Ver) 'addons\map-builder\bake-lighting.ps1' }      # a source folder
$BakeCode = 1
$Pause = if ($env:REACH_BAKE_PAUSE) { [int]$env:REACH_BAKE_PAUSE } else { 10 }       # the variable is for tests

function Read-JsonFile([string]$path) { try { [IO.File]::ReadAllText($path) | ConvertFrom-Json } catch { $null } }
function Set-BakeState([string]$dir, [string]$state, [string]$text = '', [hashtable]$more = @{}) {
    $o = @{ state = $state; text = $text } + $more
    [IO.File]::WriteAllText((Join-Path $dir 'state.json'), ($o | ConvertTo-Json), (New-Object Text.UTF8Encoding $false))
}
function Get-WaitingBakes {
    @(Get-ChildItem -LiteralPath $Bakes -Directory | Where-Object {
        $_.Name -match '^[0-9a-f]{16}$' -and (Test-Path "$($_.FullName)\job.json") -and -not (Test-Path "$($_.FullName)\cancel") -and
        (Read-JsonFile "$($_.FullName)\state.json").state -notin 'done', 'failed' } | Sort-Object { (Get-Item "$($_.FullName)\job.json").LastWriteTimeUtc } | ForEach-Object { $_.FullName })
}
function Test-Launcher {                 # is Reach's own window there? It holds launcher.lock
    $f = Join-Path $RD 'launcher.lock'
    if (-not (Test-Path $f)) { return $false }
    try { [IO.File]::Open($f, 'Open', 'Read', 'ReadWrite').Close(); return $false } catch { return $true }
}

function Invoke-Bake([string]$dir) {
    $job = Read-JsonFile "$dir\job.json"
    Set-BakeState $dir 'baking'
    $code = 1
    try { & $Baker -Folder $dir; $code = $LASTEXITCODE; $why = $BakeInfo.Problem } catch { $why = "The bake broke off: $_" }
    if (Test-Path "$dir\cancel") {
        Write-Host 'This bake was cancelled in the Reach App meanwhile, so its result is thrown away.'
        Remove-Item -LiteralPath $dir -Recurse -Force
        return $true
    }
    if ($code -ne 0) {
        Write-Log "bake: $why"
        Set-BakeState $dir $(if ($code -eq 2) { 'waiting' } else { 'failed' }) $why
        return $false
    }
    $vpk = Get-ChildItem -LiteralPath $dir -Filter *.vpk | Select-Object -First 1
    $note = ''
    if ($job.build -and $BakeInfo.Build -and $job.build -ne $BakeInfo.Build) {
        $note = "Counter-Strike 2 is version $($BakeInfo.Build) on the PC that baked the lighting and $($job.build) on the PC with the Reach App. If the map doesn't load, update both in Steam and bake again."
        Write-Host $note -ForegroundColor Yellow
    }
    Set-BakeState $dir 'done' $note @{ size = $vpk.Length; sha256 = (Get-FileHash -LiteralPath $vpk.FullName -Algorithm SHA256).Hash.ToLowerInvariant(); build = $BakeInfo.Build }
    Write-Log 'bake: done'
    return $true
}

function Invoke-Bakes {
    if (Get-Process 'Reach-Server-Setup*' -ErrorAction SilentlyContinue) { Write-Host 'Reach is being updated right now. Start this again in a few minutes.' -ForegroundColor Yellow; return $false }
    $tried = @{}; $ready = 0
    foreach ($dir in (Get-WaitingBakes)) {           # what can be seen beforehand, while Reach still answers
        try { & $Baker -Folder $dir -Check; $code = $LASTEXITCODE; $why = $BakeInfo.Problem } catch { $code = 1; $why = "$_"; Write-Host $why -ForegroundColor Yellow }
        if ($code -eq 0) { $ready++ } else { Set-BakeState $dir 'waiting' $why; $tried[$dir] = 1 }
    }
    if (-not $ready) {
        if (-not $tried.Count) { Write-Host 'No map is waiting. In the Reach App, ask Reach to compile the map with lighting first.' }
        return $false
    }
    $script:ReachUp = Test-Launcher
    if ($ReachUp -and -not (Test-Url "http://127.0.0.1:$ModelPort/health")) {
        Write-Host 'Reach is still starting. Wait until its own window says "Reach is ready", then start this again.' -ForegroundColor Yellow
        return $false
    }
    Write-Host ''
    Write-Host "$ready map(s) to bake. The model has to leave the graphics card for it: until the bake is done, Reach gives no answers on any device, and an answer or research job that is running now is cut off."
    Write-Host 'How long that takes can''t be known beforehand: from a minute to hours. The model comes back by itself afterwards, also when you stop the bake with Ctrl+C or close this window.'
    if (-not $ReachUp) { Write-Host 'Reach isn''t running now. It is started after the bake, so the Reach App can fetch the map.' }
    Write-Host "It begins in $Pause seconds. Ctrl+C stops it."
    Start-Sleep $Pause
    $good = $true
    $script:BakeBegun = $true
    if ($ReachUp) {
        Write-Host 'Stopping the model...'
        Stop-ByPidFile $ModelPid
        if ($Still) { Write-Host "The model could not be stopped: $($Still -join ', '). Nothing was baked." -ForegroundColor Red; return $false }
        Start-Sleep 3
    }
    while ($true) {                                  # looked up again each time: another map may have come, or one was cancelled
        $dir = Get-WaitingBakes | Where-Object { -not $tried[$_] } | Select-Object -First 1
        if (-not $dir) { return $good }
        $tried[$dir] = 1
        if (-not (Invoke-Bake $dir)) { $good = $false }
    }
}

New-Item -ItemType Directory -Force $Bakes | Out-Null
$held = $null; $BakeBegun = $false; $ReachUp = $false
for ($i = 0; $i -lt 10 -and -not $held; $i++) { try { $held = [IO.File]::Open($BakeLock, 'OpenOrCreate', 'ReadWrite', 'None') } catch { Start-Sleep -Milliseconds 200 } }
if (-not $held) { Write-Host 'Maps are already being baked in another window.' -ForegroundColor Yellow }
else {
    $host.UI.RawUI.WindowTitle = 'Reach Server - baking map lighting'
    try { if (Invoke-Bakes) { $BakeCode = 0 } }
    catch { Write-Host "$_" -ForegroundColor Red; Write-Log "bake: $_" }
    finally {
        # also after Ctrl+C. (A closed window ends this script at once; Windows ends the compiler with it and releases the lock.)
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='resourcecompiler.exe' AND ParentProcessId=$PID")) { Stop-Tree $p.ProcessId }
        $held.Close()
        if ($BakeBegun) {
            if (Test-Launcher) { Write-Host 'The model is being loaded again in Reach''s own window. The Reach App fetches a finished map by itself.' }
            elseif ($ReachUp -and (Test-Path $Flag)) { Write-Host 'Reach was stopped meanwhile. Start it when you want the Reach App to fetch the map.' }
            else {
                Write-Host 'Starting Reach...'
                Start-Process powershell -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Ver 'reach-server.ps1')`" start" -WindowStyle Minimized
            }
        }
    }
}
if (-not $env:REACH_BAKE_PAUSE) { try { [void](Read-Host 'Press Enter to close') } catch {} }
