# Builds (or rebuilds) Reach's code sandbox image, reach-sandbox:1. Needs Docker Desktop running and the internet
# (it downloads the python:3.13-slim image and the Python packages listed in sandbox\Dockerfile).
# The image carries a fingerprint of the files it was built from, so a start can tell whether it is this version's.
param([switch]$HashOnly, [string]$Tag = 'reach-sandbox:1')
$ErrorActionPreference = 'Stop'
$names = Get-ChildItem (Join-Path $PSScriptRoot 'sandbox') -File | Sort-Object Name
$all = ($names | ForEach-Object { $_.Name + ':' + (Get-FileHash $_.FullName -Algorithm SHA256).Hash }) -join "`n"
$hash = -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($all)) | ForEach-Object { $_.ToString('x2') })
if ($HashOnly) { return $hash }
$docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
if (-not (Test-Path $docker)) { $c = Get-Command docker.exe -ErrorAction SilentlyContinue; if (-not $c) { throw 'Docker Desktop is not installed.' }; $docker = $c.Source }
& $docker build -t $Tag --label "reach.sandbox=$hash" (Join-Path $PSScriptRoot 'sandbox')
if ($LASTEXITCODE -ne 0) { throw "The sandbox image didn't build (docker build exit code $LASTEXITCODE)." }
Write-Host 'The code sandbox is ready.'
