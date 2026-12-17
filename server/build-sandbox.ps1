# Makes Reach's code sandbox image, reach-sandbox:1, from the files in sandbox\. Needs Docker Desktop running.
# The image carries two fingerprints: reach.sandbox of all these files, so a start can tell whether it is this version's, and
# reach.sandbox-base of the Dockerfile alone. When only the scripts changed, the new ones are laid over the image that is
# there, without the internet. Only a missing image or another Dockerfile is a full build, which downloads the
# python:3.13-slim image and the Python packages listed in the Dockerfile.
param([switch]$HashOnly, [string]$Tag = 'reach-sandbox:1')
$ErrorActionPreference = 'Stop'
$names = Get-ChildItem (Join-Path $PSScriptRoot 'sandbox') -File | Sort-Object Name
$all = ($names | ForEach-Object { $_.Name + ':' + (Get-FileHash $_.FullName -Algorithm SHA256).Hash }) -join "`n"
$hash = -join ([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($all)) | ForEach-Object { $_.ToString('x2') })
if ($HashOnly) { return $hash }
$docker = Join-Path $env:ProgramFiles 'Docker\Docker\resources\bin\docker.exe'
if (-not (Test-Path $docker)) { $c = Get-Command docker.exe -ErrorAction SilentlyContinue; if (-not $c) { throw 'Docker Desktop is not installed.' }; $docker = $c.Source }
$ErrorActionPreference = 'Continue'         # docker writes its progress as errors
$base = (Get-FileHash (Join-Path $PSScriptRoot 'sandbox\Dockerfile') -Algorithm SHA256).Hash.ToLowerInvariant()
$firstBase = '0a875ed9fe8106327af30255166b9d7848c8ddef342251e78bcd9111b2157214'     # images without a base fingerprint were all made from this Dockerfile
$old = & $docker image inspect $Tag --format '{{.Id}}' 2>$null
$labels = if ($old) { "$(& $docker image inspect $Tag --format '{{json .Config.Labels}}' 2>$null)" } else { '' }
function Get-Label([string]$name, [string]$default) { if ($labels -match ('"' + [regex]::Escape($name) + '":"([0-9a-f]+)"')) { $Matches[1] } else { $default } }
if ($old -and (Get-Label 'reach.sandbox' '') -eq $hash) { Write-Host 'The code sandbox is ready.'; exit 0 }
if ($old -and (Get-Label 'reach.sandbox-base' $firstBase) -eq $base) {
    $n = [int](Get-Label 'reach.sandbox-builds' '0') + 1
    $tmp = Join-Path ([IO.Path]::GetTempPath()) ('reach-sandbox-' + [guid]::NewGuid().ToString('N'))
    $from = 'reach-sandbox-base:' + [guid]::NewGuid().ToString('N')       # a build can't start from an image's id, only from a name
    & $docker tag $old $from
    try {
        New-Item -ItemType Directory $tmp | Out-Null
        $scripts = $names | Where-Object { $_.Name -ne 'Dockerfile' }
        $scripts | Copy-Item -Destination $tmp
        [IO.File]::WriteAllText((Join-Path $tmp 'Dockerfile'), "FROM $from`nCOPY --chmod=644 $(($scripts | ForEach-Object { $_.Name }) -join ' ') /opt/reach/`n")
        & $docker build --pull=false --network=none -t $Tag --label "reach.sandbox=$hash" --label "reach.sandbox-base=$base" --label "reach.sandbox-builds=$n" $tmp
        $code = $LASTEXITCODE
    }
    finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue; & $docker image rm -f $from | Out-Null }
}
else { & $docker build -t $Tag --label "reach.sandbox=$hash" --label "reach.sandbox-base=$base" --label 'reach.sandbox-builds=0' (Join-Path $PSScriptRoot 'sandbox'); $code = $LASTEXITCODE }
if ($code -ne 0) { throw "The sandbox image didn't build (docker build exit code $code)." }
# replaced images go (also ones that were in use the last time), unless they have another name or a container still uses them
$new = & $docker image inspect $Tag --format '{{.Id}}' 2>$null
foreach ($id in @(@($old) + @(& $docker image ls -q --no-trunc --filter dangling=true --filter label=reach.sandbox) | Where-Object { $_ -and $_ -ne $new } | Select-Object -Unique)) {
    $tags = & $docker image inspect $id --format '{{len .RepoTags}}' 2>$null
    if ($tags -eq '0' -and -not (& $docker ps -a -q --filter "ancestor=$id")) { & $docker image rm $id | Out-Null }
}
Write-Host 'The code sandbox is ready.'
exit 0
