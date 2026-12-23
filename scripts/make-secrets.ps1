# Creates the passwords of the database and of Redis in .env, and the two addresses that
# programs on this computer use. Lines that are already there stay, nothing is shown, and it is
# safe to run again:  powershell -ExecutionPolicy Bypass -File scripts\make-secrets.ps1
param([string]$File = (Join-Path (Split-Path -Parent $PSScriptRoot) '.env'))
$ErrorActionPreference = 'Stop'

$script:lines = @()
if (Test-Path -LiteralPath $File) { $script:lines = @([IO.File]::ReadAllLines($File)) }

function Get-Setting([string]$Name) {
    # the value without quotes; the last line wins
    $found = @($script:lines | Where-Object { $_ -match "^\s*$Name\s*=" })
    if ($found) { ($found[-1] -replace "^\s*$Name\s*=\s*", '').Trim() -replace "[`"']", '' } else { '' }
}
function Set-Setting([string]$Name, [string]$Value) {
    # every other line stays as it is
    $script:lines = @($script:lines | Where-Object { $_ -notmatch "^\s*$Name\s*=" }) + "$Name=$Value"
}
function Get-Port([string]$Name, [string]$Default) {
    $value = Get-Setting $Name
    if ($value -match '^\d+$') { $value } else { $Default }
}
function New-Password {
    $bytes = New-Object byte[] 24
    $random = [Security.Cryptography.RandomNumberGenerator]::Create()
    $random.GetBytes($bytes)
    -join ($bytes | ForEach-Object { $_.ToString('x2') })
}

foreach ($name in 'POSTGRES_PASSWORD', 'REDIS_PASSWORD') {
    if (Get-Setting $name) { Write-Host "${name}: already there"; continue }
    Set-Setting $name (New-Password)
    Write-Host "${name}: created"
}
$urls = [ordered]@{
    DATABASE_URL = "postgresql+psycopg://prospector_app:$(Get-Setting 'POSTGRES_PASSWORD')@localhost:$(Get-Port 'POSTGRES_PORT' '55432')/prospector"
    REDIS_URL    = "redis://:$(Get-Setting 'REDIS_PASSWORD')@localhost:$(Get-Port 'REDIS_PORT' '16379')/0"
}
$here = '(localhost|127\.0\.0\.1)'
$ours = @{
    DATABASE_URL = "//prospector(_app)?:[^@]*@$here[:/]"
    REDIS_URL    = "^redis://(:[^@]*@)?${here}:$(Get-Port 'REDIS_PORT' '16379')(/|$)"
}
foreach ($name in $urls.Keys) {
    $now = Get-Setting $name
    if ($now -and $now -notmatch $ours[$name]) {
        Write-Host "${name}: not the one of docker-compose.yml, not changed"
        continue
    }
    Set-Setting $name $urls[$name]
    Write-Host "${name}: set"
}
[IO.File]::WriteAllLines($File, [string[]]$script:lines, (New-Object Text.UTF8Encoding $false))
