# GuildDesk local pilot for Windows (PowerShell 5.1 or 7).
# Usage: powershell -ExecutionPolicy Bypass -File .\pilot.ps1 start|stop|status|url|check|demo|backup|logs [service]
# Guide (Arabic): docs\operations\local-pilot.ar.md. Never prints a secret.
param(
    [Parameter(Position = 0)][string]$Command = "",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @()
)
# "Continue", not "Stop": Windows PowerShell 5.1 turns a native command's stderr into a
# terminating error when it is redirected, and docker writes progress to stderr. Failures
# are detected with $LASTEXITCODE instead.
$ErrorActionPreference = "Continue"
Set-Location -LiteralPath $PSScriptRoot

function Invoke-Compose {
    param([string[]]$Arguments)
    & docker compose --env-file pilot.env @Arguments
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($Arguments -join ' ') failed (exit $LASTEXITCODE)" }
}

function Stop-WithError([string]$Message) {
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

function Test-Preflight {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Stop-WithError "Docker is not installed (see the guide, step 1)."
    }
    & docker info *> $null
    if ($LASTEXITCODE -ne 0) { Stop-WithError "Docker is not running. Start Docker Desktop and try again." }

    if (-not (Test-Path pilot.env)) {
        Copy-Item pilot.env.example pilot.env
        Stop-WithError "Created pilot.env. Put your Discord Application ID in it, then run start again."
    }
    $line = Get-Content pilot.env | Where-Object { $_ -match '^DISCORD_APPLICATION_ID=(\d{17,})\s*$' } | Select-Object -First 1
    if (-not $line) { Stop-WithError "pilot.env: DISCORD_APPLICATION_ID must be the numeric Application ID." }

    if (-not (Test-Path bot-token.txt)) {
        New-Item -ItemType File bot-token.txt | Out-Null
        Stop-WithError "Created an empty bot-token.txt. Paste the bot token into it yourself (guide, step 4)."
    }
    $length = ((Get-Content -Raw bot-token.txt) -replace '[\s﻿]', '').Length
    if ($length -lt 50) { Stop-WithError "bot-token.txt looks empty or too short. Paste the full bot token." }
}

function Wait-ForApi {
    Write-Host "Waiting for the API to become healthy (first start builds images: allow 5-15 minutes)..."
    for ($i = 0; $i -lt 180; $i++) {
        $id = (& docker compose --env-file pilot.env ps -q api) 2>$null
        if ($id) {
            $state = (& docker inspect -f '{{.State.Health.Status}}' $id) 2>$null
            if ($state -eq "healthy") { return }
        }
        Start-Sleep -Seconds 5
    }
    Stop-WithError "The API did not become healthy. Run: .\pilot.ps1 logs api"
}

function Get-PublicUrl { (Invoke-Compose @("exec", "-T", "api", "cat", "/pilot/public/url")) -join "" }

function Start-Pilot {
    Test-Preflight
    # Stop the previous run (data volumes are kept): a Quick Tunnel gets a new address on every
    # start, and the API must be started with the address of the current one.
    & docker compose --env-file pilot.env down --remove-orphans *> $null
    Invoke-Compose @("up", "-d", "--build")
    Wait-ForApi
    $url = Get-PublicUrl
    Write-Host ""
    Write-Host "M1 check 1/2: the API started with staging settings and /health/ready passed."
    $result = Invoke-Compose @("exec", "-T", "api", "/bin/sh", "/pilot-bin/app-env.sh", "python", "/pilot-bin/field_key_check.py", "env")
    Write-Host "M1 check 2/2: field-key checker says: $result"
    Write-Host ""
    Write-Host "GuildDesk pilot is running at: $url" -ForegroundColor Green
    Write-Host "Mailbox for emails the pilot sends: http://127.0.0.1:8025 (this PC only)"
    Write-Host "Full check: .\pilot.ps1 check     Stop: .\pilot.ps1 stop"
}

switch ($Command) {
    "start" { Start-Pilot }
    "stop" { Invoke-Compose @("down") }
    "status" { Invoke-Compose @("ps") }
    "url" { Get-PublicUrl }
    "check" { Invoke-Compose @("exec", "-T", "api", "/bin/sh", "/pilot-bin/app-env.sh", "python", "/pilot-bin/pilot_selfcheck.py") }
    "logs" { Invoke-Compose (@("logs", "--tail", "200") + $Rest) }
    "demo" {
        # Demo companies, people and tasks through the API. The password is typed hidden and
        # passed to the script's environment only, then removed.
        $first = Read-Host "Password for every demo account (not shown)" -AsSecureString
        $second = Read-Host "Type it again" -AsSecureString
        $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($first))
        $check = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($second))
        if ($plain -ne $check) { Stop-WithError "The two passwords differ." }
        $env:DEMO_PASSWORD = $plain
        try { Invoke-Compose @("exec", "-T", "-e", "DEMO_PASSWORD", "api", "python", "/pilot-bin/demo_seed.py") }
        finally { Remove-Item Env:DEMO_PASSWORD -ErrorAction SilentlyContinue }
    }
    "backup" {
        # A copy of the whole database in backups\guilddesk-<date>.dump (PostgreSQL custom format),
        # checked readable before it is kept. The dump is written inside the database container
        # and copied out, so PowerShell never touches its bytes. Keep the file private: it holds
        # all the pilot's data.
        $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
        $target = Join-Path $PSScriptRoot "backups\guilddesk-$stamp.dump"
        New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "backups") | Out-Null
        Invoke-Compose @("exec", "-T", "postgres", "pg_dump", "-U", "guilddesk", "-d", "guilddesk", "-Fc", "-f", "/tmp/guilddesk.dump")
        try {
            $entries = (Invoke-Compose @("exec", "-T", "postgres", "pg_restore", "-l", "/tmp/guilddesk.dump") | Measure-Object).Count
            if ($entries -lt 10) { Stop-WithError "The backup looks empty ($entries entries); nothing was kept." }
            Invoke-Compose @("cp", "postgres:/tmp/guilddesk.dump", $target)
        }
        finally { Invoke-Compose @("exec", "-T", "postgres", "rm", "-f", "/tmp/guilddesk.dump") }
        $size = [math]::Round((Get-Item -LiteralPath $target).Length / 1KB)
        Write-Host "Backup saved: $target ($size KB, $entries entries checked)" -ForegroundColor Green
    }
    default { Write-Host "Usage: .\pilot.ps1 start | stop | status | url | check | demo | backup | logs [service]"; exit 2 }
}
