# Works out, at every start, how to split the model between graphics memory and system memory on this PC as it is
# right now. Dot-sourced by reach-server.ps1. Nothing here loads the model: llama.cpp's own llama-fit-params reads the
# model file's header and prints the memory each part would need (about a second per question).
#
# The order of preference: everything on the graphics card; then as few expert layers in system memory as needed; then
# a smaller processing batch (slower reading, same answers); then fewer layers on the card; then the processor alone.
# The context size, the KV cache type and the sampling are never changed to make something fit.

function Get-Hardware {
    $hw = [pscustomobject]@{ Gpu = ''; GpuIndex = -1; VramTotal = 0; VramFree = 0; RamTotal = 0; RamFree = 0 }
    $os = Get-CimInstance Win32_OperatingSystem
    $hw.RamTotal = [int]($os.TotalVisibleMemorySize / 1024); $hw.RamFree = [int]($os.FreePhysicalMemory / 1024)
    $smi = @((Join-Path $env:SystemRoot 'System32\nvidia-smi.exe'), (Join-Path $env:ProgramFiles 'NVIDIA Corporation\NVSMI\nvidia-smi.exe')) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($smi) {
        # several cards: the one with the most free memory is used
        $rows = @(& $smi '--query-gpu=index,name,memory.total,memory.free' '--format=csv,noheader,nounits' 2>$null | ForEach-Object {
            $c = $_ -split '\s*,\s*'
            if ($c.Count -ge 4 -and $c[2] -match '^\d+$' -and $c[3] -match '^\d+$') { [pscustomobject]@{ i = [int]$c[0]; n = $c[1]; t = [int]$c[2]; f = [int]$c[3] } } })
        $b = $rows | Sort-Object f -Descending | Select-Object -First 1
        if ($b) { $hw.Gpu = $b.n; $hw.GpuIndex = $b.i; $hw.VramTotal = $b.t; $hw.VramFree = $b.f }
    }
    return $hw
}

function Reset-Estimates { $script:FitCache = @{}; $script:FitGood = 0; $script:FitSlow = 0 }

function Get-Estimate($m, [int]$ngl, [int]$moe, [int]$ubatch) {
    # $m: Fit (llama-fit-params.exe), Model, Mmproj, Context. Returns MiB needed on the card and in system memory, or $null.
    $key = "$ngl/$moe/$ubatch"
    if ($script:FitCache.ContainsKey($key)) { return $script:FitCache[$key] }
    $r = $null
    if ((Test-Path $m.Fit) -and $script:FitSlow -lt 2) {          # two that took over a minute: the others would too
        $psi = New-Object Diagnostics.ProcessStartInfo $m.Fit
        $psi.Arguments = "-m `"$($m.Model)`" -c $($m.Context) -np 1 -ngl $ngl --n-cpu-moe $moe -b 2048 -ub $ubatch -ctk q8_0 -ctv q8_0 -fit off -fitp on"
        $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true; $psi.RedirectStandardOutput = $true; $psi.RedirectStandardError = $true
        try {
            $p = [Diagnostics.Process]::Start($psi)
            $o = $p.StandardOutput.ReadToEndAsync(); $null = $p.StandardError.ReadToEndAsync()
            if ($p.WaitForExit(60000) -and $p.ExitCode -eq 0) {
                $gpu = 0; $ram = 0; $seen = $false
                foreach ($l in $o.Result -split "`r?`n") {
                    if ($l -match '^(\S+) (\d+) (\d+) (\d+)\s*$') {
                        $sum = [int]$Matches[2] + [int]$Matches[3] + [int]$Matches[4]; $seen = $true
                        if ($Matches[1] -eq 'Host' -or $Matches[1] -like 'CPU*') { $ram += $sum } else { $gpu += $sum }
                    }
                }
                if ($seen) {
                    if ($m.Mmproj -and (Test-Path $m.Mmproj)) { $ram += [int]((Get-Item $m.Mmproj).Length / 1MB) }   # the picture reader stays in system memory
                    $r = [pscustomobject]@{ Gpu = $gpu; Ram = $ram }
                }
            }
            elseif (-not $p.HasExited) { $script:FitSlow++; $p.Kill() }
        } catch { $r = $null }
    }
    if ($null -ne $r) { $script:FitGood++ }
    $script:FitCache[$key] = $r
    return $r
}

function New-Fit($ngl, $moe, $ub, $est, $why) {
    [pscustomobject]@{ Ok = $true; GpuLayers = $ngl; CpuMoe = $moe; Ubatch = $ub; GpuNeed = $est.Gpu; RamNeed = $est.Ram; Why = $why; Warning = ''; Mlock = $true }
}

# An estimate that could not be made is $null, and to PowerShell "$null -le 5000" is true: never compare one directly.
function Test-Fits($est, [int]$budget) { return $null -ne $est -and $est.Gpu -le $budget }

function Get-TableFit($m, [int]$budget) {
    # llama-fit-params gave no figures: a cautious table by free graphics memory (MiB, margin taken off), for a model of the default one's size
    $size = (Get-Item $m.Model).Length
    if ($size -gt 20GB) { return $null }
    $row = @(@(22000, 0), @(14000, 20), @(10000, 29), @(6400, 38), @(4800, 999)) | Where-Object { $budget -ge $_[0] } | Select-Object -First 1
    if ($row) { return New-Fit 999 $row[1] 2048 ([pscustomobject]@{ Gpu = 0; Ram = [int]($size / 1MB) }) 'from the fallback table (the estimate was not available)' }
}

function Find-Fit($hw, $m, [int]$margin, [switch]$CpuOnly) {
    Reset-Estimates
    $ramMargin = 2048
    $budget = $hw.VramFree - $margin
    $fit = $null
    if (-not $CpuOnly -and $budget -gt 0) {
        $probe = Get-Estimate $m 999 0 2048
        if ($null -eq $probe) { $fit = Get-TableFit $m $budget }
        else {
            foreach ($ub in 2048, 1024, 512) {
                $all = Get-Estimate $m 999 999 $ub
                if (-not (Test-Fits $all $budget)) { continue }
                # fewest expert layers in system memory that fits (the need falls steadily as more go there)
                $lo = 0; $hi = 128
                if (-not (Test-Fits (Get-Estimate $m 999 128 $ub) $budget)) { $hi = 999 }
                else { while ($lo -lt $hi) { $mid = [int][math]::Floor(($lo + $hi) / 2); if (Test-Fits (Get-Estimate $m 999 $mid $ub) $budget) { $hi = $mid } else { $lo = $mid + 1 } } }
                $fit = New-Fit 999 $hi $ub (Get-Estimate $m 999 $hi $ub) $(if ($hi -eq 0) { 'the whole model fits on the graphics card' } else { "the expert part of $hi layers is kept in system memory" })
                break
            }
            if (-not $fit) {
                # even with every expert layer in system memory it doesn't fit: put fewer layers on the card
                $lo = 0; $hi = 128
                while ($lo -lt $hi) { $mid = [int][math]::Ceiling(($lo + $hi) / 2); if (Test-Fits (Get-Estimate $m $mid 999 512) $budget) { $lo = $mid } else { $hi = $mid - 1 } }
                if ($lo -gt 0) { $fit = New-Fit $lo 999 512 (Get-Estimate $m $lo 999 512) "only $lo layers fit on the graphics card" }
            }
            # nothing found because the estimates stopped coming, not because the card is too small
            if (($fit -and $null -eq $fit.GpuNeed) -or (-not $fit -and ($script:FitGood -le 1 -or $script:FitSlow -ge 2))) { $fit = Get-TableFit $m $budget }
        }
    }
    if (-not $fit) {
        $est = Get-Estimate $m 0 0 512
        if ($null -eq $est) { $est = [pscustomobject]@{ Gpu = 0; Ram = [int]((Get-Item $m.Model).Length / 1MB) + 2048 } }
        $est = [pscustomobject]@{ Gpu = 0; Ram = $est.Ram + $est.Gpu }
        $fit = New-Fit 0 0 512 $est $(if ($CpuOnly) { 'the model did not load with part of it on the graphics card: the processor runs it this time' } elseif ($hw.VramTotal -eq 0) { 'no NVIDIA graphics card: the processor runs the model' } else { "too little free graphics memory ($($hw.VramFree) MiB): the processor runs the model" })
    }
    if ($fit.RamNeed -gt $hw.RamFree) {
        $fit.Ok = $false
        $fit.Why = "Reach needs about $($fit.RamNeed) MiB of free system memory for this model with its $($m.Context)-token context, and $($hw.RamFree) MiB is free."
    }
    elseif ($fit.RamNeed + $ramMargin -gt $hw.RamFree) {
        $fit.Mlock = $false
        $fit.Warning = "System memory is tight ($($fit.RamNeed) MiB needed, $($hw.RamFree) MiB free), so the model isn't locked in memory. Close other programs for full speed."
    }
    return $fit
}

function Test-ManualFit($hw, $m, [int]$margin, [int]$ngl, [int]$moe, [int]$ubatch, [bool]$mlock) {
    # fit = manual in server.ini: the user's own values, used as written, with a warning when they look too big
    Reset-Estimates
    $est = Get-Estimate $m $ngl $moe $ubatch
    if ($null -eq $est) { $est = [pscustomobject]@{ Gpu = 0; Ram = 0 } }
    $fit = New-Fit $ngl $moe $ubatch $est 'your own values from server.ini (fit = manual)'
    $fit.Mlock = $mlock
    if ($ngl -gt 0 -and $est.Gpu + $margin -gt $hw.VramFree) { $fit.Warning = "These values need about $($est.Gpu) MiB of graphics memory plus the $margin MiB margin, and $($hw.VramFree) MiB is free. " }
    if ($est.Ram -gt $hw.RamFree) { $fit.Warning += "They need about $($est.Ram) MiB of system memory, and $($hw.RamFree) MiB is free." }
    return $fit
}
