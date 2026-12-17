# Compiles a map from Reach's map builder with baked lighting, on a PC with a ray-tracing graphics card.
# Needs there: Counter-Strike 2 with the Workshop Tools (both from Steam). Not needed: the Reach App, Blender.
# Start it with "START-HERE.cmd" in the same folder. It works in an addon of its own, reach_lighting, changes no other, and
# takes out again what it put there. The folder addon-files holds the textures and models that Reach brought into the map.
# Reach Server has this script too: its bake.ps1 runs it with -Folder (where the map is), and first with -Check (only looks
# whether the bake can start). It reads $BakeInfo afterwards. Exit code 1: the bake failed, 2: it can't start now.
param([string]$Folder = $PSScriptRoot, [switch]$Check)
$ErrorActionPreference = 'Stop'
$Addon = 'reach_lighting'
$global:BakeInfo = @{ Problem = ''; Build = '' }
function Stop-Here([string]$Text, [int]$Code = 1) { $global:BakeInfo.Problem = $Text; Write-Host ''; Write-Host $Text -ForegroundColor Yellow; exit $Code }

$map = Get-ChildItem -LiteralPath $Folder -Filter *.vmap | Select-Object -First 1
if (-not $map) { Stop-Here 'There is no .vmap file next to this script. Copy the whole folder that Reach made.' }
if ($map.BaseName -notmatch '^[a-z0-9_]{1,40}$') { Stop-Here 'Map names may hold only small letters, numbers and _.' }
$files = @()
$extra = Join-Path $Folder 'addon-files'
if (Test-Path -LiteralPath $extra) {
    $extra = (Get-Item -LiteralPath $extra).FullName
    $files = @(Get-ChildItem -LiteralPath $extra -Recurse -File | ForEach-Object { [pscustomobject]@{ At = $_.FullName; Name = $_.FullName.Substring($extra.Length + 1).Replace('\', '/'); Size = $_.Length; Link = [bool]($_.Attributes -band [IO.FileAttributes]::ReparsePoint) } })
    $odd = $files | Where-Object { $_.Link -or $_.Name -cnotmatch '^(materials|models)/reach_assets(/[a-z0-9_-]+)*/[a-z0-9_-][a-z0-9_.-]*\.(vmat|vtex|vmdl)_c$' } | Select-Object -First 1
    if ($odd) { Stop-Here "The folder addon-files holds something that doesn't belong there: $($odd.Name). Nothing was baked." }
}
if (-not $Check -and (Get-Process llama-server -ErrorAction SilentlyContinue)) { Stop-Here 'Reach Server is running and fills the graphics memory. Click "Stop Reach" in the Start menu, wait a moment, then start this again.' 2 }
if (Get-Process cs2 -ErrorAction SilentlyContinue) { Stop-Here 'Close Counter-Strike 2 and its tools first, then start this again.' 2 }

$steam = @((Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamPath, (Join-Path ${env:ProgramFiles(x86)} 'Steam')) | Where-Object { $_ }
$libraries = foreach ($s in $steam) {
    $s
    $list = Join-Path $s 'steamapps\libraryfolders.vdf'
    if (Test-Path -LiteralPath $list) { [regex]::Matches([IO.File]::ReadAllText($list), '"path"\s+"([^"]+)"') | ForEach-Object { $_.Groups[1].Value.Replace('\\', '\') } }
}
$cs2 = $libraries | ForEach-Object { [IO.Path]::Combine($_, 'steamapps\common\Counter-Strike Global Offensive') } |
    Where-Object { [IO.File]::Exists("$_\game\bin\win64\resourcecompiler.exe") } | Select-Object -First 1
if ($env:REACH_CS2) { $cs2 = $env:REACH_CS2 }          # for tests: a stand-in
if (-not $cs2) { Stop-Here 'The CS2 Workshop Tools were not found on this PC. In Steam: install Counter-Strike 2, then right-click it > Properties > DLC and tick the Workshop Tools.' 2 }
$cs2 = [IO.Path]::GetFullPath($cs2)
$inf = "$cs2\game\csgo\steam.inf"
if ((Test-Path -LiteralPath $inf) -and [IO.File]::ReadAllText($inf) -match '(?m)^PatchVersion=([0-9.]+)') { $global:BakeInfo.Build = $Matches[1] }
$drive = [IO.Path]::GetPathRoot($cs2)
if ((New-Object IO.DriveInfo $drive).AvailableFreeSpace -lt 2GB + ($files | Measure-Object Size -Sum).Sum) { Stop-Here "Drive $drive is too full: the bake needs about 2 GB. Make room on it, then start this again." 2 }
if ($Check) { exit 0 }

$name = $map.BaseName
$source = "$cs2\content\csgo_addons\$Addon\maps\$name.vmap"
$made = "$cs2\game\csgo_addons\$Addon\maps\$name.vpk"
$result = Join-Path $Folder "$name.vpk"
$log = Join-Path $Folder "$name-lighting.log"
$own = "$cs2\game\csgo_addons\$Addon"
function Clear-Own {          # also before a bake: what is left when an earlier one was ended by force
    foreach ($p in $source, $made, "$own\materials\reach_assets", "$own\models\reach_assets") {
        if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue }
    }
}
$problem = ''
$out = $null
Clear-Own
try {
    New-Item -ItemType Directory -Force (Split-Path $source), $own | Out-Null
    Copy-Item -LiteralPath $map.FullName -Destination $source -Force
    foreach ($f in $files) {
        $to = Join-Path $own $f.Name.Replace('/', '\')
        New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
        Copy-Item -LiteralPath $f.At -Destination $to -Force
    }
    Write-Host "Compiling $name with lighting$(if ($files.Count) { " and $($files.Count) texture and model files of its own" }). This can take from a minute to a long time; the text below shows it is working."
    Write-Host ''
    $began = (Get-Date).ToUniversalTime().AddSeconds(-2)
    $out = New-Object IO.StreamWriter $log          # UTF-8, and written line by line: the log shows how far it is
    $out.AutoFlush = $true
    $ErrorActionPreference = 'Continue'
    Push-Location "$cs2\game\bin\win64"
    & .\resourcecompiler.exe -fshallow -unbufferedio -noassert -nompi -nop4 -i $source -world -phys -nav -bakelighting -lightmapMaxResolution 512 -lightmapVRadQuality 0 2>&1 | ForEach-Object { Write-Host "$_"; $out.WriteLine("$_") }
    $code = $LASTEXITCODE
    Pop-Location
    $ErrorActionPreference = 'Stop'
    $out.Close()
    if ([IO.File]::ReadAllText($log) -match 'ray tracing not supported') {
        $problem = "This PC's graphics card or its driver can't do ray tracing, so the lighting can't be baked here. If the card is an RTX card, update its driver and try again.`r`nLog: $log"
    }
    elseif ($code -ne 0 -or -not (Test-Path -LiteralPath $made) -or (Get-Item -LiteralPath $made).LastWriteTimeUtc -lt $began) { $problem = "The compile didn't finish well (exit code $code). Keep this file: $log" }
    else { Copy-Item -LiteralPath $made -Destination $result -Force }
}
finally {
    if ($out) { $out.Close() }
    Clear-Own
}
if ($problem) { Stop-Here $problem }
Write-Host ''
Write-Host "Done. The map with lighting is: $result" -ForegroundColor Green
$back = Join-Path $Folder 'where-it-goes.txt'
if (Test-Path -LiteralPath $back) { Write-Host 'Copy that file to the PC where you play, over the one that is there:'; Write-Host ('  ' + [IO.File]::ReadAllText($back).Trim()) }
exit 0
