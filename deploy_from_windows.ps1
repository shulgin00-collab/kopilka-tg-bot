# =====================================================================
# Деплой Telegram-бота Копилка с Windows на облачный VPS по SSH
# Использует встроенные в Windows 10/11 ssh.exe, scp.exe и tar.exe.
#   powershell -ExecutionPolicy Bypass -File deploy_from_windows.ps1 [-Action deploy|logs|status|restart|backup|stop|ssh]
# =====================================================================
param(
    [ValidateSet("menu", "deploy", "logs", "status", "restart", "backup", "stop", "ssh")]
    [string]$Action = "menu"
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$Root = $PSScriptRoot
$CfgFile = Join-Path $Root ".deploy.json"
$KeyFile = Join-Path $env:USERPROFILE ".ssh\id_ed25519"

function Say($t)  { Write-Host "==> $t" -ForegroundColor Green }
function Warn($t) { Write-Host "[!] $t" -ForegroundColor Yellow }
function Fail($t) { Write-Host "[ОШИБКА] $t" -ForegroundColor Red; exit 1 }

foreach ($tool in "ssh", "scp", "tar") {
    if (-not (Get-Command "$tool.exe" -ErrorAction SilentlyContinue)) {
        Fail "Не найден $tool.exe. Включите компонент Windows «Клиент OpenSSH» (Параметры -> Приложения -> Дополнительные компоненты)."
    }
}

# ---------- параметры сервера ----------
function Get-DeployConfig {
    $cfg = $null
    if (Test-Path $CfgFile) { $cfg = Get-Content $CfgFile -Raw -Encoding UTF8 | ConvertFrom-Json }
    if (-not $cfg -or -not $cfg.Host) {
        Write-Host ""
        Write-Host "Параметры VPS (сохранятся в .deploy.json, пароль НЕ сохраняется)" -ForegroundColor Cyan
        $h = Read-Host "IP-адрес или домен сервера"
        if (-not $h) { Fail "Адрес сервера не указан." }
        $u = Read-Host "Пользователь SSH [Enter = root]"; if (-not $u) { $u = "root" }
        $p = Read-Host "Порт SSH [Enter = 22]"; if (-not $p) { $p = "22" }
        $d = Read-Host "Папка на сервере [Enter = /opt/kopilka]"; if (-not $d) { $d = "/opt/kopilka" }
        $cfg = [pscustomobject]@{ Host = $h.Trim(); User = $u.Trim(); Port = [int]$p; RemoteDir = $d.Trim() }
        $cfg | ConvertTo-Json | Set-Content -Path $CfgFile -Encoding UTF8
    }
    return $cfg
}

function Invoke-Remote($cfg, [string]$cmd, [switch]$Tty) {
    $sshArgs = @("-p", "$($cfg.Port)", "-o", "StrictHostKeyChecking=accept-new", "-o", "ServerAliveInterval=30")
    if ($Tty) { $sshArgs += "-tt" }
    $sshArgs += "$($cfg.User)@$($cfg.Host)"
    $sshArgs += $cmd
    & ssh.exe @sshArgs | Out-Host
    return $LASTEXITCODE
}

function Ensure-SshKey($cfg) {
    if (-not (Test-Path $KeyFile)) {
        Say "Создаю SSH-ключ $KeyFile (вход на сервер без пароля)..."
        New-Item -ItemType Directory -Force -Path (Split-Path $KeyFile) | Out-Null
        & ssh-keygen.exe -t ed25519 -N '""' -f $KeyFile -C "kopilka-deploy" | Out-Null
    }
    $null = & ssh.exe -p "$($cfg.Port)" -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "$($cfg.User)@$($cfg.Host)" "echo ok" 2>$null
    if ($LASTEXITCODE -eq 0) { return }
    Say "Копирую публичный ключ на сервер (введите пароль SSH ОДИН раз)..."
    $pub = (Get-Content "$KeyFile.pub" -Raw).Trim()
    $rc = Invoke-Remote $cfg "umask 077; mkdir -p ~/.ssh && grep -qxF '$pub' ~/.ssh/authorized_keys 2>/dev/null || echo '$pub' >> ~/.ssh/authorized_keys"
    if ($rc -ne 0) { Fail "Не удалось подключиться к серверу по SSH." }
}

function Sudo($cfg) { if ($cfg.User -eq "root") { return "" } else { return "sudo " } }

# ---------- деплой ----------
function Do-Deploy($cfg) {
    $envPath = Join-Path $Root ".env"
    if (-not (Test-Path $envPath)) {
        Warn "Файл .env не найден - запускаю мастер настройки Telegram..."
        & cmd.exe /c "`"$Root\Запуск_и_автозагрузка.cmd`" wizard"
        if (-not (Test-Path $envPath)) { Fail "Настройка .env не завершена." }
    }
    $envText = Get-Content $envPath -Raw -Encoding UTF8
    if ($envText -notmatch "(?m)^BOT_TOKEN=\d+:" ) { Fail "В .env нет корректного BOT_TOKEN. Запустите мастер (Запуск_и_автозагрузка.cmd -> [1])." }

    # Один токен нельзя опрашивать с двух машин (TelegramConflictError)
    $state = Join-Path $Root "storage\logs\state.json"
    if (Test-Path $state) {
        Warn "На этом ПК обнаружен локально запущенный бот - останавливаю его и убираю из автозагрузки Windows."
        & cmd.exe /c "`"$Root\Запуск_и_автозагрузка.cmd`" stop" | Out-Null
    }
    & cmd.exe /c "`"$Root\Запуск_и_автозагрузка.cmd`" autostart-off" | Out-Null

    Ensure-SshKey $cfg

    Say "Упаковываю проект..."
    $files = @(Get-ChildItem -Path $Root -File -Filter "*.py" | ForEach-Object { $_.Name })
    $files += "requirements.txt", "Dockerfile", "docker-compose.yml", "Caddyfile", ".env.example", "vps_install.sh", "vps_backup.sh", "deploy_vps.sh", "collector-bot.service", "README.md"
    $files = $files | Where-Object { Test-Path (Join-Path $Root $_) }
    $stage = Join-Path $env:TEMP "kopilka_deploy"
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $stage | Out-Null
    foreach ($f in $files) { Copy-Item (Join-Path $Root $f) (Join-Path $stage $f) }
    Copy-Item $envPath (Join-Path $stage ".env.upload")
    $tgz = Join-Path $env:TEMP "kopilka_deploy.tgz"
    Remove-Item $tgz -Force -ErrorAction SilentlyContinue
    & tar.exe -czf $tgz -C $stage .
    if ($LASTEXITCODE -ne 0) { Fail "Ошибка упаковки tar." }

    Say "Загружаю на $($cfg.User)@$($cfg.Host):$($cfg.RemoteDir) ..."
    & scp.exe -P "$($cfg.Port)" -o StrictHostKeyChecking=accept-new $tgz "$($cfg.User)@$($cfg.Host):/tmp/kopilka_deploy.tgz"
    if ($LASTEXITCODE -ne 0) { Fail "Ошибка загрузки scp." }
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $tgz -Force -ErrorAction SilentlyContinue

    $s = Sudo $cfg
    $d = $cfg.RemoteDir
    $remote = "set -e; ${s}mkdir -p '$d' && ${s}tar -xzf /tmp/kopilka_deploy.tgz -C '$d' && rm -f /tmp/kopilka_deploy.tgz && " +
              "${s}sed -i 's/\r$//' '$d'/*.sh && ${s}chmod +x '$d'/*.sh && ${s}bash '$d/vps_install.sh'"
    Say "Запускаю установку на сервере (Docker + HTTPS + бот)..."
    $rc = Invoke-Remote $cfg $remote -Tty
    if ($rc -ne 0) { Fail "Установка на сервере завершилась с ошибкой (код $rc). Смотрите вывод выше." }
    Say "Деплой завершён. Откройте бота в Telegram и отправьте /start."
}

function Run-Action($cfg, $act) {
    $s = Sudo $cfg; $d = $cfg.RemoteDir
    switch ($act) {
        "deploy"  { Do-Deploy $cfg }
        "logs"    { Invoke-Remote $cfg "cd '$d' && ${s}docker compose logs --tail=150 collector-bot" | Out-Null }
        "status"  { Invoke-Remote $cfg "cd '$d' && ${s}docker compose ps && echo && ${s}docker stats --no-stream kopilka-bot kopilka-caddy && df -h / | tail -1 && ls -1t /opt/kopilka-backups 2>/dev/null | head -3" | Out-Null }
        "restart" { Invoke-Remote $cfg "cd '$d' && ${s}docker compose restart && ${s}docker compose ps" | Out-Null }
        "backup"  { Invoke-Remote $cfg "${s}bash '$d/vps_backup.sh'" | Out-Null }
        "stop"    { Invoke-Remote $cfg "cd '$d' && ${s}docker compose down" | Out-Null }
        "ssh"     { & ssh.exe -p "$($cfg.Port)" "$($cfg.User)@$($cfg.Host)" }
    }
}

$cfg = Get-DeployConfig
if ($Action -ne "menu") { Run-Action $cfg $Action; exit 0 }

while ($true) {
    Write-Host ""
    Write-Host "=== Копилка на VPS: $($cfg.User)@$($cfg.Host):$($cfg.Port) -> $($cfg.RemoteDir) ===" -ForegroundColor Cyan
    Write-Host "  [1] Развернуть / обновить бота на сервере"
    Write-Host "  [2] Логи бота (150 строк)"
    Write-Host "  [3] Статус контейнеров, ОЗУ, диск, бэкапы"
    Write-Host "  [4] Перезапустить бота"
    Write-Host "  [5] Сделать бэкап сейчас"
    Write-Host "  [6] Остановить бота на сервере"
    Write-Host "  [7] Открыть SSH-консоль сервера"
    Write-Host "  [8] Сменить сервер (сбросить .deploy.json)"
    Write-Host "  [0] Выход"
    $c = Read-Host "Ваш выбор"
    switch ($c) {
        "1" { Run-Action $cfg "deploy" }
        "2" { Run-Action $cfg "logs" }
        "3" { Run-Action $cfg "status" }
        "4" { Run-Action $cfg "restart" }
        "5" { Run-Action $cfg "backup" }
        "6" { Run-Action $cfg "stop" }
        "7" { Run-Action $cfg "ssh" }
        "8" { Remove-Item $CfgFile -Force -ErrorAction SilentlyContinue; $cfg = Get-DeployConfig }
        "0" { exit 0 }
    }
}
