# Compiles a map from Reach's map builder with baked lighting, on a PC with a ray-tracing graphics card.
# Needs there: Counter-Strike 2 with the Workshop Tools (both from Steam). Not needed: the Reach App, Blender.
# Start it with "START-HERE.cmd" in the same folder. It makes or reuses one addon, reach_lighting, and changes no other.
param([string]$Addon = 'reach_lighting')
$ErrorActionPreference = 'Stop'
function Stop-Here([string]$Text) { Write-Host ''; Write-Host $Text -ForegroundColor Yellow; exit 1 }

$map = Get-ChildItem -LiteralPath $PSScriptRoot -Filter *.vmap | Select-Object -First 1
if (-not $map) { Stop-Here 'There is no .vmap file next to this script. Copy the whole folder that Reach made.' }
if ($map.BaseName -notmatch '^[a-z0-9_]{1,40}$' -or $Addon -notmatch '^[a-z0-9_]{1,40}$') { Stop-Here 'Map and addon names may hold only small letters, numbers and _.' }
if (Get-Process llama-server -ErrorAction SilentlyContinue) { Stop-Here 'Reach Server is running and fills the graphics memory. Click "Stop Reach" in the Start menu, wait a moment, then start this again.' }
if (Get-Process cs2 -ErrorAction SilentlyContinue) { Stop-Here 'Close Counter-Strike 2 and its tools first, then start this again.' }

$steam = @((Get-ItemProperty 'HKCU:\Software\Valve\Steam' -ErrorAction SilentlyContinue).SteamPath, (Join-Path ${env:ProgramFiles(x86)} 'Steam')) | Where-Object { $_ }
$libraries = foreach ($s in $steam) {
    $s
    $list = Join-Path $s 'steamapps\libraryfolders.vdf'
    if (Test-Path -LiteralPath $list) { [regex]::Matches([IO.File]::ReadAllText($list), '"path"\s+"([^"]+)"') | ForEach-Object { $_.Groups[1].Value.Replace('\\', '\') } }
}
$cs2 = $libraries | ForEach-Object { [IO.Path]::Combine($_, 'steamapps\common\Counter-Strike Global Offensive') } |
    Where-Object { [IO.File]::Exists("$_\game\bin\win64\resourcecompiler.exe") } | Select-Object -First 1
if (-not $cs2) { Stop-Here 'The CS2 Workshop Tools were not found on this PC. In Steam: install Counter-Strike 2, then right-click it > Properties > DLC and tick the Workshop Tools.' }
$cs2 = [IO.Path]::GetFullPath($cs2)

$name = $map.BaseName
$source = "$cs2\content\csgo_addons\$Addon\maps\$name.vmap"
$made = "$cs2\game\csgo_addons\$Addon\maps\$name.vpk"
$result = Join-Path $PSScriptRoot "$name.vpk"
$log = Join-Path $PSScriptRoot "$name-lighting.log"
New-Item -ItemType Directory -Force (Split-Path $source), "$cs2\game\csgo_addons\$Addon" | Out-Null
Copy-Item -LiteralPath $map.FullName -Destination $source -Force
Write-Host "Compiling $name with lighting. This can take from a minute to a long time; the text below shows it is working."
Write-Host ''
$began = (Get-Date).ToUniversalTime().AddSeconds(-2)
$ErrorActionPreference = 'Continue'
Push-Location "$cs2\game\bin\win64"
& .\resourcecompiler.exe -fshallow -unbufferedio -noassert -nompi -nop4 -i $source -world -phys -nav -bakelighting -lightmapMaxResolution 512 -lightmapVRadQuality 0 | Tee-Object -FilePath $log
$code = $LASTEXITCODE
Pop-Location
if ((Test-Path -LiteralPath $log) -and [IO.File]::ReadAllText($log) -match 'ray tracing not supported') {
    Stop-Here "This PC's graphics card or its driver can't do ray tracing, so the lighting can't be baked here. If the card is an RTX card, update its driver and try again.`r`nLog: $log"
}
if ($code -ne 0 -or -not (Test-Path -LiteralPath $made) -or (Get-Item -LiteralPath $made).LastWriteTimeUtc -lt $began) { Stop-Here "The compile didn't finish well (exit code $code). Keep this file: $log" }
Copy-Item -LiteralPath $made -Destination $result -Force
Write-Host ''
Write-Host "Done. The map with lighting is: $result" -ForegroundColor Green
$back = Join-Path $PSScriptRoot 'where-it-goes.txt'
if (Test-Path -LiteralPath $back) { Write-Host 'Copy that file to the PC where you play, over the one that is there:'; Write-Host ('  ' + [IO.File]::ReadAllText($back).Trim()) }
Write-Host "To look at it on this PC: start CS2 with the Workshop Tools and the addon $Addon, then type in its console: map $name"
