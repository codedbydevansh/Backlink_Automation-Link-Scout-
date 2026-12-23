# Set, change or remove the dashboard's login password (Windows).
#   powershell -ExecutionPolicy Bypass -File scripts\set-password.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\set-password.ps1 -Remove
# The password is stored in .env only. It is not shown while you type.
param([switch]$Remove)
$ErrorActionPreference = 'Stop'

function Set-PasswordLine([string]$File, [string]$Password) {
    # keeps every other line as it is; an empty password removes the line
    $lines = @()
    if (Test-Path -LiteralPath $File) {
        $lines = @([IO.File]::ReadAllLines($File) | Where-Object { $_ -notmatch '^\s*DASHBOARD_PASSWORD\s*=' })
    }
    if ($Password) { $lines += "DASHBOARD_PASSWORD='$Password'" }
    [IO.File]::WriteAllLines($File, [string[]]$lines, (New-Object Text.UTF8Encoding $false))
}

function Get-Problem([string]$Password) {
    if ($Password.Length -lt 8) { return 'Please use at least 8 characters.' }
    if ($Password -match "['\\]") { return "Please do not use ' or \ in the password." }
    if ($Password -match '[^\x20-\x7e]') { return 'Please use only English letters, numbers and signs.' }
}

function Read-Hidden([string]$Text) {
    $secure = Read-Host $Text -AsSecureString
    (New-Object Net.NetworkCredential '', $secure).Password
}

if ($MyInvocation.InvocationName -eq '.') { return }  # only the functions, for the test

$root = Split-Path -Parent $PSScriptRoot
$password = ''
while (-not $Remove) {
    $password = Read-Hidden 'Choose a password for the dashboard'
    $problem = Get-Problem $password
    if (-not $problem -and (Read-Hidden 'Type it again') -cne $password) { $problem = 'The two were not the same.' }
    if (-not $problem) { break }
    Write-Host $problem -ForegroundColor Yellow
}
Set-PasswordLine (Join-Path $root '.env') $password
Write-Host 'Saved. Restarting the dashboard...'
docker compose --project-directory $root up -d --no-deps dashboard
if ($LASTEXITCODE) { Write-Host 'Docker did not answer. Start Docker Desktop, then run this again.' -ForegroundColor Yellow; exit 1 }
if ($Remove) { Write-Host 'Done. The login page is off.' } else { Write-Host 'Done. Open http://localhost:8700 and sign in.' }
