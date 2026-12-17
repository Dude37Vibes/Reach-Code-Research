# Builds both installers and the release manifest from this folder, with the C# compiler that comes with Windows
# (.NET Framework 4.8). Nothing is downloaded.
#   .\build.ps1                 build the version in VERSION
#   .\build.ps1 -Version 1.0.1  write a new version into VERSION first, then build
# Output (dist\):
#   Reach-Server-Setup-<version>.exe   for the PC that runs the model and the agent
#   Reach-App-Setup-<version>.exe      the desktop app, for the computer you work on
#   Reach-Addon-<id>-<version>.zip     each optional add-on in addons\
#   manifest.json                      version, size and SHA-256 of each; the updaters check downloads against it
param([string]$Version = '')
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$utf8 = New-Object System.Text.UTF8Encoding($false)
if ($Version) {
    if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Version must look like 1.2.3' }
    [IO.File]::WriteAllText((Join-Path $root 'VERSION'), "$Version`n", $utf8)
}
$Version = ([IO.File]::ReadAllText((Join-Path $root 'VERSION'))).Trim()
$fw = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$csc = Join-Path $fw 'csc.exe'
if (-not (Test-Path $csc)) { throw "The .NET Framework 4.8 C# compiler was not found at $csc." }
$dist = Join-Path $root 'dist'
$obj = Join-Path $root 'obj'
foreach ($d in $dist, $obj) {
    if (Test-Path $d) { Remove-Item $d -Recurse -Force -ErrorAction SilentlyContinue }
    if (Test-Path $d) { throw "$d could not be emptied: close what is using it, so that no old file gets into a release." }
}
New-Item -ItemType Directory -Force $dist, $obj | Out-Null
$brand = Join-Path $root 'server\app\static\brand'
$shared = Join-Path $root 'shared\Release.cs'

function Set-AssemblyVersion([string]$file) {
    $code = [IO.File]::ReadAllText($file)
    $code = [regex]::Replace($code, 'Assembly(File)?Version\("\d+\.\d+\.\d+\.\d+"\)', { param($x) $x.Value -replace '\d+\.\d+\.\d+\.\d+', "$Version.0" })
    $code = $code -replace 'public const string Version = "\d+\.\d+\.\d+";', "public const string Version = `"$Version`";"
    $out = Join-Path $obj (Split-Path -Leaf $file)
    [IO.File]::WriteAllText($out, $code, $utf8)
    return $out
}

# ---------------------------------------------------------------- the Reach App
$src = Join-Path $root 'app\src'
$wv2 = Join-Path $root 'app\lib\webview2-1.0.4370.26'
foreach ($f in 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll', 'WebView2Loader.dll') {
    $sig = Get-AuthenticodeSignature (Join-Path $wv2 $f)
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch '(^|, )O=Microsoft Corporation(,|$)') { throw "$f is not validly signed by Microsoft" }
}
$appSources = Get-ChildItem "$src\*.cs" | ForEach-Object { if ($_.Name -eq 'App.cs') { Set-AssemblyVersion $_.FullName } else { $_.FullName } }
$appExe = Join-Path $dist "Reach-App-Setup-$Version.exe"
& $csc /nologo /target:winexe /optimize+ /platform:anycpu "/out:$appExe" "/win32icon:$brand\reach.ico" `
    "/r:$fw\System.Web.Extensions.dll" "/r:$fw\System.Security.dll" "/r:$fw\System.Windows.Forms.dll" "/r:$fw\System.Drawing.dll" `
    "/r:$fw\System.IO.Compression.dll" "/r:$fw\System.IO.Compression.FileSystem.dll" `
    /r:System.dll /r:System.Core.dll "/r:$wv2\Microsoft.Web.WebView2.Core.dll" "/r:$wv2\Microsoft.Web.WebView2.WinForms.dll" `
    "/resource:$src\tools.json,tools.json" "/resource:$src\ui\local.html,ui.local.html" `
    "/resource:$wv2\Microsoft.Web.WebView2.Core.dll,wv2.Microsoft.Web.WebView2.Core.dll" `
    "/resource:$wv2\Microsoft.Web.WebView2.WinForms.dll,wv2.Microsoft.Web.WebView2.WinForms.dll" `
    "/resource:$wv2\WebView2Loader.dll,wv2.WebView2Loader.dll" `
    "/resource:$brand\reach-wordmark.png,brand.wordmark.png" "/resource:$brand\reach-icon-192.png,brand.icon.png" `
    @appSources $shared
if ($LASTEXITCODE -ne 0) { throw 'The Reach App did not build.' }

# ---------------------------------------------------------------- Reach Server Setup
# program.zip: one version's program files (server\), unpacked by the installer into versions\<version>\
$zip = Join-Path $obj 'program.zip'
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$serverDir = Join-Path $root 'server'
$z = [IO.Compression.ZipFile]::Open($zip, 'Create')
try {
    Get-ChildItem $serverDir -Recurse -File | Where-Object { $_.FullName -notmatch '\\__pycache__\\' -and $_.Extension -ne '.pyc' } | ForEach-Object {
        $rel = $_.FullName.Substring($serverDir.Length + 1).Replace('\', '/')
        [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, $_.FullName, $rel, 'Optimal')
    }
    # the bake on the server runs the same script as the folder for another PC
    [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, (Join-Path $root 'addons\map-builder\bake-lighting.ps1'), 'bake-lighting.ps1', 'Optimal')
    $e = $z.CreateEntry('VERSION'); $w = New-Object IO.StreamWriter($e.Open(), $utf8); $w.Write($Version); $w.Dispose()
}
finally { $z.Dispose() }
$verFile = Join-Path $obj 'VERSION'
[IO.File]::WriteAllText($verFile, $Version, $utf8)
$setup = Set-AssemblyVersion (Join-Path $root 'installer\Setup.cs')
$serverExe = Join-Path $dist "Reach-Server-Setup-$Version.exe"
& $csc /nologo /target:winexe /optimize+ /platform:anycpu "/out:$serverExe" "/win32icon:$brand\reach.ico" `
    "/r:$fw\System.Web.Extensions.dll" "/r:$fw\System.Windows.Forms.dll" "/r:$fw\System.Drawing.dll" "/r:$fw\System.IO.Compression.dll" `
    "/r:$fw\System.IO.Compression.FileSystem.dll" "/r:$fw\Microsoft.VisualBasic.dll" "/r:$fw\Microsoft.CSharp.dll" /r:System.dll /r:System.Core.dll `
    "/resource:$serverDir\externals.json,externals.json" "/resource:$verFile,VERSION" "/resource:$zip,program.zip" `
    $setup $shared
if ($LASTEXITCODE -ne 0) { throw 'Reach Server Setup did not build.' }

# ---------------------------------------------------------------- optional add-ons: one flat zip each
$addons = foreach ($d in Get-ChildItem (Join-Path $root 'addons') -Directory) {
    $info = [IO.File]::ReadAllText((Join-Path $d.FullName 'addon.json')) | ConvertFrom-Json
    $name = "Reach-Addon-$($info.id)-$Version.zip"
    $az = [IO.Compression.ZipFile]::Open((Join-Path $dist $name), 'Create')
    try { Get-ChildItem $d.FullName -File | ForEach-Object { [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($az, $_.FullName, $_.Name, 'Optimal') } }
    finally { $az.Dispose() }
    $i = Get-Item (Join-Path $dist $name)
    $fetch = if ($info.program) { [long]$info.program.size } else { 0 }     # a program the add-on downloads when it is installed
    [ordered]@{ id = $info.id; name = $info.name; part = $info.part; description = $info.description; needs = $info.needs
                file = $name; size = $i.Length; fetches = $fetch; sha256 = (Get-FileHash $i.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
}

# ---------------------------------------------------------------- manifest.json
$files = foreach ($p in @(@{ f = $serverExe; part = 'server' }, @{ f = $appExe; part = 'app' })) {
    $i = Get-Item $p.f
    [ordered]@{ name = $i.Name; part = $p.part; size = $i.Length; sha256 = (Get-FileHash $i.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
}
$manifest = [ordered]@{ version = $Version; repository = 'Dude37Vibes/Reach-Code-Research'; files = @($files); addons = @($addons) }
[IO.File]::WriteAllText((Join-Path $dist 'manifest.json'), ($manifest | ConvertTo-Json -Depth 4), $utf8)
Remove-Item $obj -Recurse -Force
Get-ChildItem $dist | ForEach-Object { "{0,-34} {1,10:N0} bytes" -f $_.Name, $_.Length }
