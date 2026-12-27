# Установка Хафиза на домашний компьютер с Windows 10/11.
# Запуск: PowerShell от имени администратора ->
#   powershell -ExecutionPolicy Bypass -File .\install.ps1
# Повторный запуск безопасен: готовые шаги пропускаются.
$ErrorActionPreference = 'Stop'

$Repo = 'git@github.com:dam1r-dev/hafiz-bot-tasks.git'
$KeysPage = 'https://github.com/dam1r-dev/hafiz-bot-tasks/settings/keys/new'
$Base = 'C:\hafiz'
$App = Join-Path $Base 'app'
$SshDir = Join-Path $Base 'ssh'
$Key = Join-Path $SshDir 'deploy_key'
$Data = Join-Path $Base 'data'
$TaskName = 'Hafiz'

function Step([string]$text) { Write-Host "`n== $text" -ForegroundColor Cyan }
function Fail([string]$text) { Write-Host $text -ForegroundColor Red; exit 1 }
function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
                [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Find-Python {
    foreach ($cmd in @(@('py', '-3'), @('python'))) {
        if (-not (Get-Command $cmd[0] -ErrorAction SilentlyContinue)) { continue }
        $args_ = @($cmd | Select-Object -Skip 1) + @('-c', 'import sys;print(sys.version_info>=(3,11));print(sys.executable)')
        $out = & $cmd[0] @args_ 2>$null
        if ($LASTEXITCODE -eq 0 -and $out -and $out[0] -eq 'True') { return $out[1] }
    }
    return $null
}

$me = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$me).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Fail 'Запусти PowerShell от имени администратора и повтори.'
}
$User = $me.Name   # ДОМЕН\имя

Step 'Git и Python'
$HasWinget = [bool](Get-Command winget -ErrorAction SilentlyContinue)
if (-not (Get-Command git -ErrorAction SilentlyContinue) -and $HasWinget) {
    winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
    Refresh-Path
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Fail 'Git не найден. Поставь с https://git-scm.com и запусти скрипт снова.' }
$Python = Find-Python
if (-not $Python -and $HasWinget) {
    winget install -e --id Python.Python.3.12 --scope machine --accept-source-agreements --accept-package-agreements
    Refresh-Path
    $Python = Find-Python
}
if (-not $Python) { Fail 'Python 3.11+ не найден. Поставь с https://python.org (галочка Add to PATH) и запусти скрипт снова.' }
Write-Host "git: $((git --version) -join '')"
Write-Host "python: $Python"

Step "Папки в $Base"
New-Item -ItemType Directory -Force $Base, $SshDir, $Data, (Join-Path $Base 'logs') | Out-Null
icacls $Base /grant "${User}:(OI)(CI)M" /T /Q | Out-Null

Step 'Ключ доступа к репозиторию (только чтение)'
if (-not (Test-Path $Key)) {
    $keygen = Join-Path (Split-Path (Split-Path (Get-Command git).Source)) 'usr\bin\ssh-keygen.exe'
    if (-not (Test-Path $keygen)) { $keygen = 'ssh-keygen' }
    & $keygen -q -t ed25519 -N '""' -C "hafiz-$env:COMPUTERNAME" -f $Key
    if (-not (Test-Path $Key)) { & $keygen -q -t ed25519 -N '' -C "hafiz-$env:COMPUTERNAME" -f $Key }
    if (-not (Test-Path $Key)) { Fail 'Не получилось создать ключ.' }
}
# ssh не принимает ключ, который могут читать другие пользователи
icacls $SshDir /inheritance:r /grant:r "${User}:(OI)(CI)F" 'SYSTEM:(OI)(CI)F' 'Administrators:(OI)(CI)F' /T /Q | Out-Null
$SshCmd = "ssh -i '$($Key -replace '\\','/')' -o IdentitiesOnly=yes " +
          "-o UserKnownHostsFile='$((Join-Path $SshDir 'known_hosts') -replace '\\','/')' -o StrictHostKeyChecking=accept-new"

if (-not (Test-Path (Join-Path $App '.git'))) {
    $pub = Get-Content "$Key.pub" -Raw
    $pub | Set-Clipboard
    Write-Host "`nКлюч уже скопирован в буфер обмена:" -ForegroundColor Yellow
    Write-Host $pub
    Write-Host '1. Сейчас откроется GitHub: Settings -> Deploy keys -> Add deploy key.'
    Write-Host '2. Title: hafiz-home. Key: вставь (Ctrl+V). Галочку "Allow write access" НЕ ставь.'
    Write-Host '3. Add key.'
    Start-Process $KeysPage
    Read-Host 'Когда добавишь ключ, нажми Enter'

    Step 'Скачиваю бота'
    git -c "core.sshCommand=$SshCmd" clone $Repo $App
    if ($LASTEXITCODE -ne 0) { Fail 'Клонирование не удалось. Проверь, что ключ добавлен именно в репозиторий hafiz-bot-tasks, и запусти скрипт снова.' }
}
git -C $App config core.sshCommand $SshCmd
git config --global --add safe.directory ($App -replace '\\', '/')

Step 'Настройки (.env)'
$EnvFile = Join-Path $App '.env'
if (-not (Test-Path $EnvFile)) {
    $text = "# Заполни две строки ниже, сохрани (Ctrl+S) и закрой Блокнот`r`n" +
            "BOT_TOKEN=`r`nOWNER_CHAT_ID=`r`nDB_PATH=$Data\tasks.db`r`n"
    [IO.File]::WriteAllText($EnvFile, $text, (New-Object Text.UTF8Encoding $false))
}
function Env-Ready {
    $vals = @{}
    foreach ($line in Get-Content $EnvFile -Encoding UTF8) {
        if ($line -match '^\s*(BOT_TOKEN|OWNER_CHAT_ID)\s*=\s*(\S+)') { $vals[$Matches[1]] = $true }
    }
    return $vals.Count -eq 2
}
while (-not (Env-Ready)) {
    Write-Host 'Открываю .env: впиши BOT_TOKEN (от @BotFather) и OWNER_CHAT_ID (от @userinfobot).'
    Start-Process notepad.exe $EnvFile -Wait
}
Write-Host '.env заполнен.'

Step 'Зависимости'
$Venv = Join-Path $App '.venv'
if (-not (Test-Path "$Venv\Scripts\python.exe")) { & $Python -m venv $Venv }
& "$Venv\Scripts\python.exe" -m pip install -q --upgrade pip
& "$Venv\Scripts\python.exe" -m pip install -q -r (Join-Path $App 'requirements.txt')
if ($LASTEXITCODE -ne 0) { Fail 'pip install не удался, проверь интернет и запусти скрипт снова.' }
Set-Content -Path "$Venv\requirements.sha256" -Encoding ASCII `
    -Value (Get-FileHash (Join-Path $App 'requirements.txt') -Algorithm SHA256).Hash
icacls $App /grant "${User}:(OI)(CI)M" /T /Q | Out-Null

Step 'Без сна и гибернации'
powercfg /change standby-timeout-ac 0
powercfg /change standby-timeout-dc 0
powercfg /change hibernate-timeout-ac 0
powercfg /change hibernate-timeout-dc 0
powercfg /hibernate off
# крышка ноутбука: ничего не делать
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
powercfg /setactive SCHEME_CURRENT

Step "Автозапуск (задача '$TaskName')"
$runner = Join-Path $App 'deploy\windows\run.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory $App `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runner`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$trigger.Delay = 'PT1M'   # дать сети подняться
# S4U: работает без входа в систему и без сохранённого пароля
$principal = New-ScheduledTaskPrincipal -UserId $User -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like '*bot.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal `
    -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

Step 'Проверка'
Start-Sleep -Seconds 25
$log = Join-Path $Base 'logs\bot.log'
if (Test-Path $log) { Get-Content $log -Tail 8 -Encoding UTF8 }
Write-Host "`nГотово. Напиши боту /start. Лог: $log" -ForegroundColor Green
