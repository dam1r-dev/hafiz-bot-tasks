# Держит Хафиза запущенным: git pull, зависимости, запуск, перезапуск после остановки.
# Запускается задачей планировщика "Hafiz" (её создаёт install.ps1).
$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)   # папка с bot.py
$Home_ = Split-Path -Parent $Root                                # C:\hafiz
$Logs = Join-Path $Home_ 'logs'
$Log = Join-Path $Logs 'bot.log'
$Py = Join-Path $Root '.venv\Scripts\python.exe'
$ReqStamp = Join-Path $Root '.venv\requirements.sha256'
New-Item -ItemType Directory -Force $Logs | Out-Null
Set-Location $Root
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

function Write-Log([string]$text) {
    $line = '{0} [run] {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $text
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

function Invoke-Logged([string]$command) {
    # cmd пишет вывод прямо в лог: так PowerShell 5.1 не превращает stderr в ошибки
    & cmd.exe /d /c "$command >> `"$Log`" 2>&1"
    return $LASTEXITCODE
}

$fastFails = 0
while ($true) {
    if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 5MB) {
        Move-Item -Force $Log "$Log.old"
    }

    $code = Invoke-Logged "git -c safe.directory=* pull --ff-only"
    if ($code -ne 0) { Write-Log "git pull не удался (код $code), запускаю текущую версию" }

    $hash = (Get-FileHash (Join-Path $Root 'requirements.txt') -Algorithm SHA256).Hash
    $old = if (Test-Path $ReqStamp) { (Get-Content $ReqStamp -Raw).Trim() } else { '' }
    if ($hash -ne $old) {
        Write-Log 'Ставлю зависимости'
        if ((Invoke-Logged "`"$Py`" -m pip install -q -r requirements.txt") -eq 0) {
            Set-Content -Path $ReqStamp -Value $hash -Encoding ASCII
        }
    }

    $env:HAFIZ_VERSION = (& git -c safe.directory=* log -1 --format='%h %s' 2>$null | Out-String).Trim()
    Write-Log "Запуск: $env:HAFIZ_VERSION"
    $started = Get-Date
    $code = Invoke-Logged "`"$Py`" bot.py"
    Write-Log "Бот остановился, код $code"

    # Падает сразу (нет сети, ошибка в коде) — ждём дольше, чтобы не крутиться
    if (((Get-Date) - $started).TotalSeconds -lt 60) { $fastFails++ } else { $fastFails = 0 }
    Start-Sleep -Seconds ([Math]::Min(10 + 30 * $fastFails, 300))
}
