# GuildDesk local pilot for Windows (PowerShell 5.1 or 7).
# Usage: powershell -ExecutionPolicy Bypass -File .\pilot.ps1 <command>
#   start | update | stop | status | url | check | demo | logs [service]
#   backup | restore <file> | backup-schedule [on|off]
#   email [off | test <address>] | fixed-url [off]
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
$OnWindows = ($PSVersionTable.PSEdition -eq "Desktop") -or $IsWindows
$TaskName = "GuildDesk pilot daily backup"

function Stop-WithError([string]$Message) {
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

# --- pilot.env and the owner's files ---------------------------------------------------------

function Get-EnvValue([string]$Name) {
    if (-not (Test-Path pilot.env)) { return "" }
    $line = Get-Content pilot.env | Where-Object { $_ -match "^$Name=" } | Select-Object -Last 1
    if ($line) { return ($line -replace "^$Name=", "").Trim() } else { return "" }
}

function Set-EnvValues([hashtable]$Values) {
    # Replace (or add) NAME=value lines; $null removes the line.
    $lines = @(if (Test-Path pilot.env) { Get-Content pilot.env } else { @() })
    $lines = @($lines | Where-Object { $line = $_; -not ($Values.Keys | Where-Object { $line -match "^$_=" }) })
    foreach ($name in $Values.Keys) { if ($null -ne $Values[$name]) { $lines += "$name=$($Values[$name])" } }
    [IO.File]::WriteAllLines((Join-Path $PSScriptRoot "pilot.env"), [string[]]$lines, (New-Object Text.UTF8Encoding($false)))
}

function Test-FileHasText([string]$Path) {
    (Test-Path $Path) -and (((Get-Content -Raw $Path) -replace '[\s﻿]', '').Length -gt 0)
}

function Read-Secret([string]$Prompt) {
    # Typed hidden; returned as plain text only to be written to its file straight away.
    $secure = Read-Host $Prompt -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Write-SecretFile([string]$Name, [string]$Value) {
    # No BOM, no newline: read as-is by the containers. Kept out of git (.gitignore).
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot $Name), $Value, (New-Object Text.UTF8Encoding($false)))
}

# --- docker compose --------------------------------------------------------------------------

function Get-ComposeArgs {
    $arguments = @("compose", "--env-file", "pilot.env", "-f", "compose.yml")
    # Your own Cloudflare tunnel (pilot fixed-url) instead of the free Quick Tunnel.
    if (Test-FileHasText "tunnel-token.txt") { $arguments += @("-f", "compose.fixed-url.yml") }
    return $arguments
}

function Invoke-Compose {
    param([string[]]$Arguments)
    $base = Get-ComposeArgs
    & docker @base @Arguments
    if ($LASTEXITCODE -ne 0) { throw "docker compose $($Arguments -join ' ') failed (exit $LASTEXITCODE)" }
}

function Invoke-ComposeQuiet {
    param([string[]]$Arguments)
    $base = Get-ComposeArgs
    (& docker @base @Arguments) 2>$null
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
    if ((Get-EnvValue "DISCORD_APPLICATION_ID") -notmatch '^\d{17,}$') {
        Stop-WithError "pilot.env: DISCORD_APPLICATION_ID must be the numeric Application ID."
    }

    if (-not (Test-Path bot-token.txt)) {
        New-Item -ItemType File bot-token.txt | Out-Null
        Stop-WithError "Created an empty bot-token.txt. Paste the bot token into it yourself (guide, step 4)."
    }
    $length = ((Get-Content -Raw bot-token.txt) -replace '[\s﻿]', '').Length
    if ($length -lt 50) { Stop-WithError "bot-token.txt looks empty or too short. Paste the full bot token." }

    # Empty until `pilot email`: the API then uses the local Mailpit inbox.
    if (-not (Test-Path smtp-password.txt)) { Write-SecretFile "smtp-password.txt" "" }
    if ((Test-FileHasText "tunnel-token.txt") -and -not (Get-EnvValue "PILOT_PUBLIC_URL")) {
        Stop-WithError "tunnel-token.txt is set but pilot.env has no PILOT_PUBLIC_URL. Run: pilot fixed-url"
    }
}

function Wait-ForApi {
    Write-Host "Waiting for the API to become healthy (first start builds images: allow 5-15 minutes)..."
    for ($i = 0; $i -lt 180; $i++) {
        $id = Invoke-ComposeQuiet @("ps", "-q", "api")
        if ($id) {
            $state = (& docker inspect -f '{{.State.Health.Status}}' $id) 2>$null
            if ($state -eq "healthy") { return }
        }
        Start-Sleep -Seconds 5
    }
    Stop-WithError "The API did not become healthy. Run: .\pilot.ps1 logs api"
}

function Get-PublicUrl { (Invoke-Compose @("exec", "-T", "api", "cat", "/pilot/public/url")) -join "" }

# --- backups ---------------------------------------------------------------------------------

function Get-BackupKeep {
    $keep = 0
    $value = if ($env:PILOT_BACKUP_KEEP) { $env:PILOT_BACKUP_KEEP } else { Get-EnvValue "PILOT_BACKUP_KEEP" }
    if (-not [int]::TryParse("$value", [ref]$keep) -or $keep -lt 1) { $keep = 14 }
    return $keep
}

function Remove-OldBackups {
    # Keeps the newest PILOT_BACKUP_KEEP (default 14) backups made by this script; only files
    # named guilddesk-<date>.dump in backups\ are ever removed.
    $folder = Join-Path $PSScriptRoot "backups"
    $keep = Get-BackupKeep
    $all = @(Get-ChildItem -LiteralPath $folder -Filter "guilddesk-*.dump" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^guilddesk-\d{8}-\d{6}\.dump$' } | Sort-Object Name -Descending)
    foreach ($old in ($all | Select-Object -Skip $keep)) {
        Remove-Item -LiteralPath $old.FullName
        Write-Host "Removed an old backup (keeping the newest $keep): $($old.Name)"
    }
}

function Invoke-Backup {
    # A copy of the whole database in backups\guilddesk-<date>.dump (PostgreSQL custom format),
    # checked readable before it is kept. The dump is written inside the database container
    # and copied out, so PowerShell never touches its bytes. Keep the file private: it holds
    # all the pilot's data. Returns the file's path.
    $stamp = Get-Date -Format "yyyyMMdd-HHmmss"
    $folder = Join-Path $PSScriptRoot "backups"
    $target = Join-Path $folder "guilddesk-$stamp.dump"  # platform separator: also works on Linux/macOS
    New-Item -ItemType Directory -Force -Path $folder | Out-Null
    Invoke-Compose @("exec", "-T", "postgres", "pg_dump", "-U", "guilddesk", "-d", "guilddesk", "-Fc", "-f", "/tmp/guilddesk.dump") | Out-Null
    try {
        $entries = (Invoke-Compose @("exec", "-T", "postgres", "pg_restore", "-l", "/tmp/guilddesk.dump") | Measure-Object).Count
        if ($entries -lt 10) { Stop-WithError "The backup looks empty ($entries entries); nothing was kept." }
        Invoke-Compose @("cp", "postgres:/tmp/guilddesk.dump", $target) | Out-Null
    }
    finally { Invoke-Compose @("exec", "-T", "postgres", "rm", "-f", "/tmp/guilddesk.dump") | Out-Null }
    $size = [math]::Round((Get-Item -LiteralPath $target).Length / 1KB)
    Write-Host "Backup saved: $target ($size KB, $entries entries checked)" -ForegroundColor Green
    Remove-OldBackups
    return $target
}

function Set-BackupSchedule([string]$State) {
    # A daily backup at 03:00 through Windows Task Scheduler, for this Windows user. If the PC
    # is off or asleep then, it runs as soon as possible afterwards.
    if (-not $OnWindows) { Stop-WithError "backup-schedule uses Windows Task Scheduler; on Linux/macOS use ./pilot.sh backup-schedule." }
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($State -eq "off") {
        if ($existing) { Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false; Write-Host "Daily backup turned off." }
        else { Write-Host "Daily backup was already off." }
        return
    }
    $script = Join-Path $PSScriptRoot "pilot.ps1"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`" backup scheduled"
    $trigger = New-ScheduledTaskTrigger -Daily -At 3am
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Daily backup is on: every day at 03:00 (or as soon as the PC is on), keeping the newest $(Get-BackupKeep)." -ForegroundColor Green
}

# --- email and fixed address -----------------------------------------------------------------

function Set-Email {
    Write-Host "Real emails (invitations, password resets, owner alerts) through your mail service."
    Write-Host "Use its SMTP settings; the password is typed hidden and saved only in smtp-password.txt."
    $smtpHost = (Read-Host "SMTP server (e.g. smtp-relay.brevo.com)").Trim()
    if ($smtpHost -notmatch '^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$') { Stop-WithError "That doesn't look like a server name. Nothing changed." }
    $port = (Read-Host "Port: 587 (STARTTLS, most services) or 465 (SSL) [587]").Trim()
    if (-not $port) { $port = "587" }
    if ($port -notin @("587", "465")) { Stop-WithError "Use 587 or 465. Nothing changed." }
    $user = (Read-Host "Username (often your login or an API key ID)").Trim()
    if (-not $user) { Stop-WithError "The username is required. Nothing changed." }
    $from = (Read-Host "Send emails from (an address your mail service allows)").Trim()
    if ($from -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') { Stop-WithError "That doesn't look like an email address. Nothing changed." }
    $password = Read-Secret "SMTP password or API key (not shown)"
    if (-not $password) { Stop-WithError "The password is required. Nothing changed." }
    Write-SecretFile "smtp-password.txt" $password
    $password = $null
    Set-EnvValues @{
        PILOT_SMTP_HOST = $smtpHost; PILOT_SMTP_PORT = $port; PILOT_SMTP_USERNAME = $user; PILOT_SMTP_FROM = $from
        PILOT_SMTP_START_TLS = $(if ($port -eq "465") { "false" } else { "true" })
        PILOT_SMTP_USE_SSL = $(if ($port -eq "465") { "true" } else { "false" })
    }
    Write-Host "Saved. Restart the pilot (pilot start), then send yourself a test: pilot email test you@example.com" -ForegroundColor Green
}

function Clear-Email {
    Write-SecretFile "smtp-password.txt" ""
    Set-EnvValues @{ PILOT_SMTP_HOST = $null; PILOT_SMTP_PORT = $null; PILOT_SMTP_USERNAME = $null; PILOT_SMTP_FROM = $null
        PILOT_SMTP_START_TLS = $null; PILOT_SMTP_USE_SSL = $null }
    Write-Host "Back to the local Mailpit inbox after the next start (pilot start)."
}

function Set-FixedUrl {
    Write-Host "A fixed address through your own Cloudflare tunnel (free Cloudflare account and a domain on it)."
    Write-Host "In Cloudflare Zero Trust: Networks > Tunnels > Create a tunnel (Cloudflared), then add a"
    Write-Host "public hostname (e.g. support.yourdomain.com) with service type HTTP and URL web:8080."
    $hostName = (Read-Host "The public hostname you added (e.g. support.yourdomain.com)").Trim().ToLowerInvariant() -replace '^https://', '' -replace '/+$', ''
    if ($hostName -notmatch '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$') {
        Stop-WithError "That doesn't look like a host name. Nothing changed."
    }
    Write-Host "Now the tunnel token: in the tunnel's install command it is the long text starting with eyJ."
    $token = (Read-Secret "Tunnel token (not shown)").Trim()
    if ($token -notmatch '^eyJ[A-Za-z0-9_=-]{40,}$') { Stop-WithError "That doesn't look like a tunnel token (it starts with eyJ). Nothing changed." }
    Write-SecretFile "tunnel-token.txt" $token
    $token = $null
    Set-EnvValues @{ PILOT_PUBLIC_URL = "https://$hostName" }
    Write-Host "Saved. Run: pilot start   (the address will stay https://$hostName)" -ForegroundColor Green
}

function Clear-FixedUrl {
    Write-SecretFile "tunnel-token.txt" ""
    Set-EnvValues @{ PILOT_PUBLIC_URL = $null }
    Write-Host "Back to the free Quick Tunnel (a new address on every start) after: pilot start"
}

# --- start -----------------------------------------------------------------------------------

function Start-Pilot {
    Test-Preflight
    Write-Host ""
    Write-Host "Starting GuildDesk. Please wait and don't type anything here until you see" -ForegroundColor Yellow
    Write-Host "'GuildDesk pilot is running at: ...' (a minute, or 5-15 minutes the first time)." -ForegroundColor Yellow
    Write-Host ""
    # Stop the previous run (data volumes are kept): a Quick Tunnel gets a new address on every
    # start, and the API must be started with the address of the current one.
    $base = Get-ComposeArgs
    & docker @base down --remove-orphans *> $null
    Invoke-Compose @("up", "-d", "--build")
    Wait-ForApi
    $url = Get-PublicUrl
    Write-Host ""
    Write-Host "M1 check 1/2: the API started with staging settings and /health/ready passed."
    $result = Invoke-Compose @("exec", "-T", "api", "/bin/sh", "/pilot-bin/app-env.sh", "python", "/pilot-bin/field_key_check.py", "env")
    Write-Host "M1 check 2/2: field-key checker says: $result"
    Write-Host ""
    Write-Host "GuildDesk pilot is running at: $url" -ForegroundColor Green
    if ($OnWindows) {
        try { Set-Clipboard -Value $url; Write-Host "(The address is copied: paste it with Ctrl+V.)" } catch { }
        if ($url -match '^https://') { try { Start-Process $url } catch { } }
        if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
            try { Set-BackupSchedule "on" } catch { Write-Host "Could not turn on the daily backup: run pilot backup-schedule" -ForegroundColor Yellow }
        }
    }
    if (Get-EnvValue "PILOT_SMTP_HOST") { Write-Host "Emails go out through $(Get-EnvValue 'PILOT_SMTP_HOST'). Test: pilot email test you@example.com" }
    else { Write-Host "Emails land in the local inbox http://127.0.0.1:8025 (this PC only). Real emails: pilot email" }
    if (-not (Test-FileHasText "tunnel-token.txt")) { Write-Host "The address changes on every start. A fixed one: pilot fixed-url" }
    Write-Host ""
    Write-Host "You can close this window: the pilot keeps running."
    Write-Host "Later, in this folder: pilot url (address again) | pilot backup | pilot stop | pilot check"
}

switch ($Command) {
    "start" { Start-Pilot }
    "update" {
        # Run by update-pilot.cmd after it pulled the latest code: back up the data if the pilot
        # is running (the update may change the database), then start the new version.
        $id = Invoke-ComposeQuiet @("ps", "-q", "postgres")
        if ($id) { Invoke-Backup | Out-Null } else { Write-Host "The pilot isn't running, so there is no backup to take now." }
        Start-Pilot
    }
    "stop" { Invoke-Compose @("down") }
    "status" { Invoke-Compose @("ps") }
    "url" { Get-PublicUrl }
    "check" { Invoke-Compose @("exec", "-T", "api", "/bin/sh", "/pilot-bin/app-env.sh", "python", "/pilot-bin/pilot_selfcheck.py") }
    "logs" { Invoke-Compose (@("logs", "--tail", "200") + $Rest) }
    "demo" {
        # Demo companies, people and tasks through the API. The password is typed hidden and
        # passed to the script's environment only, then removed.
        $plain = Read-Secret "Password for every demo account (not shown)"
        $check = Read-Secret "Type it again"
        if ($plain -ne $check) { Stop-WithError "The two passwords differ." }
        $env:DEMO_PASSWORD = $plain
        try { Invoke-Compose @("exec", "-T", "-e", "DEMO_PASSWORD", "api", "python", "/pilot-bin/demo_seed.py") }
        finally { Remove-Item Env:DEMO_PASSWORD -ErrorAction SilentlyContinue }
    }
    "backup" {
        if ($Rest -and $Rest[0] -eq "scheduled") {
            # From Task Scheduler: a stopped pilot has nothing to back up; noted in backups\schedule.log.
            New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot "backups") | Out-Null
            $log = Join-Path $PSScriptRoot "backups\schedule.log"
            if (-not (Invoke-ComposeQuiet @("ps", "-q", "postgres"))) {
                Add-Content -LiteralPath $log "$(Get-Date -Format s) skipped: the pilot is not running"; exit 0
            }
            try { $file = Invoke-Backup; Add-Content -LiteralPath $log "$(Get-Date -Format s) saved $file" }
            catch { Add-Content -LiteralPath $log "$(Get-Date -Format s) FAILED: $($_.Exception.Message)"; exit 1 }
        }
        else { Invoke-Backup | Out-Null }
    }
    "backup-schedule" { Set-BackupSchedule $(if ($Rest -and $Rest[0] -eq "off") { "off" } else { "on" }) }
    "email" {
        if ($Rest -and $Rest[0] -eq "off") { Clear-Email }
        elseif ($Rest -and $Rest[0] -eq "test") {
            if ($Rest.Count -lt 2) { Stop-WithError "Usage: pilot email test you@example.com" }
            Invoke-Compose @("exec", "-T", "api", "/bin/sh", "/pilot-bin/app-env.sh", "python", "/pilot-bin/send_test_email.py", $Rest[1])
        }
        else { Set-Email }
    }
    "fixed-url" { if ($Rest -and $Rest[0] -eq "off") { Clear-FixedUrl } else { Set-FixedUrl } }
    "restore" {
        # Replaces ALL the pilot's data with a backup made by "backup". Checks the file first,
        # asks you to type RESTORE, saves a backup of the current data, then restores and starts
        # the pilot again.
        if (-not $Rest -or -not $Rest[0]) { Stop-WithError "Usage: .\pilot.ps1 restore backups\guilddesk-<date>.dump" }
        # An answer piped in (scripts, CI) is read now: the docker commands below would consume it.
        $piped = if ([Console]::IsInputRedirected) { [Console]::In.ReadLine() } else { $null }
        $source = (Resolve-Path -LiteralPath $Rest[0] -ErrorAction SilentlyContinue)
        if (-not $source) { Stop-WithError "No such file: $($Rest[0])" }
        Invoke-Compose @("cp", "$source", "postgres:/tmp/restore.dump")
        try {
            $entries = (Invoke-Compose @("exec", "-T", "postgres", "pg_restore", "-l", "/tmp/restore.dump") | Measure-Object).Count
            if ($entries -lt 10) { Stop-WithError "That file doesn't look like a GuildDesk backup ($entries entries). Nothing changed." }
            Write-Host "This replaces ALL the pilot's current data with: $source ($entries entries)." -ForegroundColor Yellow
            $prompt = "Type RESTORE to go ahead (anything else cancels)"
            if ([Console]::IsInputRedirected) {
                # Read-Host ignores piped input: use the answer read at the start.
                Write-Host "${prompt}: $piped"
                $answer = $piped
            }
            else { $answer = Read-Host $prompt }
            if ($answer -cne "RESTORE") { Write-Host "Cancelled. Nothing changed."; exit 1 }
            $safety = Invoke-Backup
            Write-Host "Current data saved first: $safety"
            Invoke-Compose @("stop", "api", "discord-bot", "web")
            Invoke-Compose @("exec", "-T", "postgres", "dropdb", "-U", "guilddesk", "--if-exists", "--force", "guilddesk")
            Invoke-Compose @("exec", "-T", "postgres", "createdb", "-U", "guilddesk", "-O", "guilddesk", "guilddesk")
            Invoke-Compose @("exec", "-T", "postgres", "pg_restore", "-U", "guilddesk", "-d", "guilddesk", "--no-owner", "--exit-on-error", "/tmp/restore.dump")
        }
        finally { Invoke-ComposeQuiet @("exec", "-T", "postgres", "rm", "-f", "/tmp/restore.dump") | Out-Null }
        Write-Host "Restored. Starting the pilot again..." -ForegroundColor Green
        Start-Pilot
    }
    default {
        Write-Host "Usage: pilot start | update | stop | status | url | check | demo | logs [service]"
        Write-Host "       pilot backup | restore <file> | backup-schedule [on|off]"
        Write-Host "       pilot email [off | test <address>] | fixed-url [off]"
        exit 2
    }
}
