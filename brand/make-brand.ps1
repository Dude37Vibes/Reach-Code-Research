# Makes the logo images from brand\reach-logo.svg (banner) and brand\reach-mark.svg (square icon), using Microsoft
# Edge's headless mode to draw them (no other tools needed). Writes server\app\static\brand\: reach-wordmark.png
# (1200x400), reach-icon-<size>.png and reach.ico (16, 32, 48 and 256). Run it again after changing either SVG.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root 'server\app\static\brand'
New-Item -ItemType Directory -Force $out | Out-Null
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $edge) { throw 'Microsoft Edge was not found.' }
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('reach-brand-' + [guid]::NewGuid().ToString('n'))
New-Item -ItemType Directory $tmp | Out-Null
function Render([string]$svg, [int]$w, [int]$h, [string]$png) {
    $html = Join-Path $tmp 'page.html'
    $body = [IO.File]::ReadAllText($svg) -replace '<svg ', "<svg width=`"$w`" height=`"$h`" "
    [IO.File]::WriteAllText($html, "<!DOCTYPE html><html><head><style>html,body{margin:0;padding:0;background:transparent;overflow:hidden}svg{display:block}</style></head><body>$body</body></html>")
    $shot = Join-Path $tmp 'shot.png'
    Remove-Item $shot -ErrorAction SilentlyContinue
    $p = Start-Process -FilePath $edge -ArgumentList '--headless=new', '--disable-gpu', '--hide-scrollbars', "--user-data-dir=$tmp\profile",
        '--default-background-color=00000000', "--window-size=$w,$h", "--screenshot=$shot", ([Uri]$html).AbsoluteUri -Wait -PassThru -WindowStyle Hidden
    if (-not (Test-Path $shot)) { throw "Edge did not draw $png" }
    Move-Item $shot $png -Force
}
try {
    Render (Join-Path $PSScriptRoot 'reach-logo.svg') 1200 400 (Join-Path $out 'reach-wordmark.png')
    $sizes = 16, 32, 48, 64, 192, 256, 512
    foreach ($s in $sizes) { Render (Join-Path $PSScriptRoot 'reach-mark.svg') $s $s (Join-Path $out "reach-icon-$s.png") }
    # reach.ico: every entry stored as PNG (Windows Vista and later read these)
    $icoSizes = 16, 32, 48, 256
    $pngs = $icoSizes | ForEach-Object { [IO.File]::ReadAllBytes((Join-Path $out "reach-icon-$_.png")) }
    $ms = New-Object IO.MemoryStream; $bw = New-Object IO.BinaryWriter($ms)
    $bw.Write([uint16]0); $bw.Write([uint16]1); $bw.Write([uint16]$icoSizes.Count)
    $offset = 6 + 16 * $icoSizes.Count
    for ($i = 0; $i -lt $icoSizes.Count; $i++) {
        $s = $icoSizes[$i]; $d = if ($s -ge 256) { 0 } else { $s }
        $bw.Write([byte]$d); $bw.Write([byte]$d); $bw.Write([byte]0); $bw.Write([byte]0)
        $bw.Write([uint16]1); $bw.Write([uint16]32); $bw.Write([uint32]$pngs[$i].Length); $bw.Write([uint32]$offset)
        $offset += $pngs[$i].Length
    }
    foreach ($b in $pngs) { $bw.Write($b) }
    $bw.Flush(); [IO.File]::WriteAllBytes((Join-Path $out 'reach.ico'), $ms.ToArray())
    Get-ChildItem $out | ForEach-Object { '{0,-22} {1,8:N0} bytes' -f $_.Name, $_.Length }
}
finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
