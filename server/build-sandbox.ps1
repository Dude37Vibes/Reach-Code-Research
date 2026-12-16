# Builds (or rebuilds) Reach's code sandbox image, reach-sandbox:1. Needs Docker Desktop running and the internet
# (it downloads the python:3.13-slim image and the Python packages listed in sandbox\Dockerfile).
$ErrorActionPreference = 'Stop'
$docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
if (-not (Test-Path $docker)) { $c = Get-Command docker.exe -ErrorAction SilentlyContinue; if (-not $c) { throw 'Docker Desktop is not installed.' }; $docker = $c.Source }
& $docker build -t reach-sandbox:1 (Join-Path $PSScriptRoot 'sandbox')
if ($LASTEXITCODE -ne 0) { throw "The sandbox image didn't build (docker build exit code $LASTEXITCODE)." }
Write-Host 'The code sandbox is ready.'
