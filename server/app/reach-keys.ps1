# Makes Reach's private keys once. Prints nothing; the keys are never shown.
#   model-key.txt      : the gateway's key for the model server (llama-server --api-key-file)
#   service-key.txt    : the research tool's key for the gateway (model calls only)
#   searxng-secret.txt : SearXNG's own secret (its SEARXNG_SECRET)
param([Parameter(Mandatory = $true)][string]$Data)
$dir = Join-Path $Data 'reach-data'
New-Item -ItemType Directory -Force $dir | Out-Null
foreach ($name in 'model-key.txt', 'service-key.txt', 'searxng-secret.txt') {
    $path = Join-Path $dir $name
    if (Test-Path $path) { continue }
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $key = 'reach-' + ([Convert]::ToBase64String($bytes) -replace '[+/=]', '')
    [IO.File]::WriteAllText($path, $key, (New-Object Text.UTF8Encoding $false))
    # readable only by this Windows account and the system
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($me, 'FullControl', 'Allow')))
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule('SYSTEM', 'FullControl', 'Allow')))
    Set-Acl -Path $path -AclObject $acl
}
