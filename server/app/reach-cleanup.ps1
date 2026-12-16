# Cleanup for Reach's helpers. Used by reach-server.ps1 at start, at stop and between model-server restarts.
#   -Containers   remove Docker containers labelled reach.sandbox=1 or reach.browser=1
#   -KillOrphans  end tool-helper processes left without a running model server
#                 (python running reach_mcp.py, browser_proxy.py or mcp_ready.py, docker clients those started)
#   -Report TEXT  append a line to <data>\reach-data\stop.log with what is still left
#   -LdrHelpers   list (and with -KillOrphans, end) the research helpers inside the research container
param([Parameter(Mandatory = $true)][string]$Data, [string]$LdrContainer = 'reach-local-deep-research-1',
      [switch]$Containers, [switch]$KillOrphans, [string]$Report, [switch]$LdrHelpers)

$Docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
if (-not (Test-Path $Docker)) { $c = Get-Command docker.exe -ErrorAction SilentlyContinue; $Docker = if ($c) { $c.Source } else { $null } }
$Log = Join-Path $Data 'reach-data\stop.log'
$Ldr = $LdrContainer
$AppDir = $PSScriptRoot

function Invoke-Docker([string[]]$DockerArgs, [int]$TimeoutSec = 30) {
    # Docker can hang; never wait on it forever.
    if (-not $Docker) { return $null }
    $psi = New-Object Diagnostics.ProcessStartInfo $Docker
    $psi.Arguments = ($DockerArgs | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $psi.UseShellExecute = $false; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true; $psi.CreateNoWindow = $true
    try { $p = [Diagnostics.Process]::Start($psi) } catch { return $null }
    $out = $p.StandardOutput.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutSec * 1000)) { try { $p.Kill() } catch {}; return $null }
    return ($out.Result -split "`r?`n" | Where-Object { $_ -ne '' })
}

function Get-LabelledContainers {
    $ids = @()
    foreach ($label in 'reach.sandbox=1', 'reach.browser=1') {
        $r = Invoke-Docker @('ps', '-aq', '--filter', "label=$label")
        if ($r) { $ids += $r }
    }
    return $ids
}

function Get-HelperProcesses {
    # Only processes whose llama-server parent is gone count as orphans.
    $all = Get-CimInstance Win32_Process
    $llama = @($all | Where-Object { $_.Name -eq 'llama-server.exe' } | ForEach-Object { $_.ProcessId })
    $byId = @{}; foreach ($p in $all) { $byId[[int]$p.ProcessId] = $p }
    $out = @()
    foreach ($p in $all) {
        $cl = [string]$p.CommandLine
        $isHelper = ($p.Name -eq 'python.exe' -and $cl -match ([regex]::Escape($AppDir) + '\\(reach_mcp|browser_proxy|mcp_ready)\.py')) -or
                    ($p.Name -eq 'docker.exe' -and ($cl -match 'mcr\.microsoft\.com/playwright/mcp' -or $cl -match "exec -i .*$Ldr /scripts/run-"))
        if (-not $isHelper) { continue }
        # walk up the parents: under a running llama-server = in use, not an orphan
        $cur = $p; $inUse = $false
        for ($i = 0; $i -lt 6 -and $cur; $i++) {
            if ($llama -contains [int]$cur.ProcessId) { $inUse = $true; break }
            $cur = $byId[[int]$cur.ParentProcessId]
        }
        if (-not $inUse) { $out += $p }
    }
    return $out
}

function Get-LdrHelpers {
    $r = Invoke-Docker @('top', $Ldr, '-eo', 'pid,args')
    if (-not $r) { return @() }
    return @($r | Select-Object -Skip 1 | Where-Object { $_ -match 'ldr-mcp|run-ldr-mcp|mcp-server-fetch|run-fetch-mcp|pdf|run-pdf-mcp' })
}

if ($KillOrphans) {
    $orph = @(Get-HelperProcesses)
    foreach ($p in $orph) { try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop } catch {} }
    if ($orph.Count) {
        Add-Content -Path $Log -Encoding UTF8 -Value ("{0} ended {1} orphaned helper process(es) by command line: {2}" -f (Get-Date -Format s), $orph.Count, (($orph | ForEach-Object { $_.Name + ' ' + $_.ProcessId }) -join ', '))
    }
}

if ($Containers) {
    $ids = @(Get-LabelledContainers)
    if ($ids.Count) { Invoke-Docker (@('rm', '-f') + $ids) 60 | Out-Null }
}

if ($LdrHelpers) {
    $h = @(Get-LdrHelpers)
    "LDR helpers in the research container: $($h.Count)"
    $h | ForEach-Object { "  $_" }
    if ($KillOrphans -and $h.Count -and -not (Get-Process llama-server -ErrorAction SilentlyContinue)) {
        # docker top shows the VM's process ids, not the container's, so match by command line inside the container
        $sh = @'
for p in /proc/[0-9]*; do [ "${p#/proc/}" = "$$" ] && continue; c=$(tr '\000' ' ' < $p/cmdline 2>/dev/null); case $c in *ldr-mcp*|*mcp-server-fetch*|*run-fetch-mcp*|*run-pdf-mcp*|*pdf_mcp*|*pdf-mcp*) kill ${p#/proc/} 2>/dev/null;; esac; done
'@
        Invoke-Docker @('exec', '-u', '0', $Ldr, 'sh', '-c', $sh) | Out-Null
        Add-Content -Path $Log -Encoding UTF8 -Value ("{0} ended {1} leftover helper(s) inside {2}" -f (Get-Date -Format s), $h.Count, $Ldr)
    }
}

if ($Report) {
    $c = @(Get-LabelledContainers).Count
    $h = @(Get-HelperProcesses).Count
    Add-Content -Path $Log -Encoding UTF8 -Value ("{0} {1}: containers left (reach.sandbox/reach.browser) = {2}, orphaned helper processes = {3}" -f (Get-Date -Format s), $Report, $c, $h)
}
