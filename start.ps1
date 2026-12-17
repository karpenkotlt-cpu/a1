# start.ps1 — запуск всего стека: PostgreSQL -> backend (uvicorn :8000) -> frontend (Next.js :3000)
# Работает на чистом клоне: чего нет в git (см. .gitignore), при первом запуске создаёт сам:
#   backend\.venv          venv + зависимости из backend\pyproject.toml (.[dev], затем дополнение
#                          step для импорта STEP); после изменения pyproject.toml зависимости
#                          обновляются (отпечаток файла хранится в .venv\.deps.sha256)
#   backend\.pgdata        dev-кластер PostgreSQL: initdb, пользователь postgres, пароль $PgPassword
#   backend\.env           из backend\.env.example с паролем dev-кластера (существующий не трогается)
#   база из APP_DATABASE_URL — scripts\bootstrap_database.py: для пустой базы — миграции до сида,
#                          исходные НСИ (scripts\seed_master_data.py), остальные миграции;
#                          для существующей — только миграции до head
#   dev-админ              $AdminEmail после миграций (scripts\create_user.py; существующего не трогает)
#   frontend\node_modules  npm ci по package-lock.json; при изменении lock-файла — npm install
# -NoInstall — ничего не создавать и не ставить: только запуск уже подготовленного проекта.
# Backend/frontend стартуют в своих окнах PowerShell (закрытие окна = остановка сервиса).
# PostgreSQL — ОТСОЕДИНЁННЫЙ скрытый процесс: закрытие консоли скрипта / Ctrl+C
#   его НЕ убивают (pg_ctl из консоли скрипта умирал по 0xC000013A вместе с окном).
# Готовность PG проверяется pg_isready: порт 5432 открывается ДО завершения
#   crash-recovery, «порт слушается» ≠ «БД принимает запросы».
# Идемпотентно: готовые сервисы пропускаются.
# Запуск: powershell -ExecutionPolicy Bypass -File .\start.ps1

param(
    [string]$PythonExe = "python",
    [string]$PgBin = "C:\Program Files\PostgreSQL\18\bin",
    [switch]$NoInstall
)

$ProgressPreference = "SilentlyContinue"
$root = $PSScriptRoot

$VENV         = Join-Path $root "backend\.venv"
$PY           = Join-Path $VENV "Scripts\python.exe"
$DEPS_STAMP   = Join-Path $VENV ".deps.sha256"
$PYPROJECT    = Join-Path $root "backend\pyproject.toml"
$ENV_FILE     = Join-Path $root "backend\.env"
$ENV_EXAMPLE  = Join-Path $root "backend\.env.example"
$PG_DATA      = Join-Path $root "backend\.pgdata"
$PG_LOG       = Join-Path $PG_DATA "server.log"
$BACKEND      = Join-Path $root "backend"
$FRONTEND     = Join-Path $root "frontend"
$NODE_MODULES = Join-Path $FRONTEND "node_modules"
$NPM_STAMP    = Join-Path $NODE_MODULES ".lock.sha256"
$PACKAGE_LOCK = Join-Path $FRONTEND "package-lock.json"

$AdminEmail    = "admin@qcs.dev"
$AdminPassword = "admin12345"
$PgPassword    = "postgres"

if (-not (Test-Path -LiteralPath (Join-Path $PgBin "pg_ctl.exe"))) {
    $detected = Get-ChildItem "C:\Program Files\PostgreSQL\*\bin\pg_ctl.exe" -ErrorAction SilentlyContinue |
        Sort-Object { try { [version]$_.Directory.Parent.Name } catch { [version]"0.0" } } -Descending |
        Select-Object -First 1
    if ($detected) { $PgBin = $detected.DirectoryName }
}
$PG_CTL     = Join-Path $PgBin "pg_ctl.exe"
$PG_ISREADY = Join-Path $PgBin "pg_isready.exe"
$INITDB     = Join-Path $PgBin "initdb.exe"

function Test-Port([int]$port) {
    return [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
}

function Wait-Http([string]$url, [int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            if ((Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 3).StatusCode -lt 400) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

# БД готова принимать подключения (0 = ready). Возвращаемое значение
# pg_isready: 0 ready / 1 rejecting / 2 no response — проверяем код.
function Test-PgReady() {
    if (-not (Test-Path $PG_ISREADY)) { return (Test-Port 5432) }
    & $PG_ISREADY -h localhost -p 5432 -q 2>$null
    return ($LASTEXITCODE -eq 0)
}

function Wait-PgReady([int]$timeoutSec) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-PgReady) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

# Порт 5432 слушает не backend\.pgdata (например, служба Windows postgresql-x64-18):
# у чужого кластера свой пароль, APP_DATABASE_URL в backend\.env сверять вручную.
function Test-ForeignPg() {
    $pidFile = Join-Path $PG_DATA "postmaster.pid"
    if (-not (Test-Path $pidFile)) { return $true }
    $listener = Get-NetTCPConnection -LocalPort 5432 -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $listener) { return $true }
    return ((Get-Content $pidFile -TotalCount 1).Trim() -ne [string]$listener.OwningProcess)
}

function Test-Python() {
    try {
        $version = & $PythonExe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        return ($LASTEXITCODE -eq 0 -and [version]"$version" -ge [version]"3.11")
    } catch { return $false }
}

function Start-Pg() {
    Write-Host "      Запускаю pg_ctl (скрытый отсоединённый процесс)..." -ForegroundColor Cyan
    $pgArgs = "-D `"$PG_DATA`" -l `"$PG_LOG`" -o `"-p 5432`" start"
    Start-Process -FilePath $PG_CTL -ArgumentList $pgArgs -WindowStyle Hidden
    if (-not (Wait-PgReady 90)) {
        Write-Host "      PostgreSQL не готов за 90 с - хвост $PG_LOG :" -ForegroundColor DarkYellow
        if (Test-Path $PG_LOG) {
            Get-Content $PG_LOG -Tail 10 | ForEach-Object { Write-Host "      $_" -ForegroundColor DarkGray }
        }
        return $false
    }
    return $true
}

function Initialize-Pg() {
    Write-Host "[2/4] PostgreSQL - создаю кластер $PG_DATA (initdb)..." -ForegroundColor Cyan
    # Пароль передаётся файлом: initdb не принимает его аргументом и не должен спрашивать в консоли.
    $pwFile = Join-Path ([IO.Path]::GetTempPath()) ("qcs-pg-" + [guid]::NewGuid().ToString("N") + ".txt")
    [IO.File]::WriteAllText($pwFile, $PgPassword)
    try {
        & $INITDB -D $PG_DATA -U postgres -E UTF8 --locale=C -A scram-sha-256 "--pwfile=$pwFile"
        $code = $LASTEXITCODE
    } finally {
        Remove-Item -LiteralPath $pwFile -Force -ErrorAction SilentlyContinue
    }
    if ($code -ne 0) {
        Write-Host "      initdb не удался: не запускайте от имени администратора, каталог должен быть пустым." -ForegroundColor DarkYellow
        return $false
    }
    return $true
}

function Ensure-EnvFile() {
    if (Test-Path $ENV_FILE) { return $false }
    # UTF-8 без BOM: pydantic-settings читает .env как utf-8, BOM ломает первую строку.
    $text = [IO.File]::ReadAllText($ENV_EXAMPLE, [Text.Encoding]::UTF8).Replace("YOUR_PASSWORD", $PgPassword)
    [IO.File]::WriteAllText($ENV_FILE, $text, (New-Object Text.UTF8Encoding $false))
    return $true
}

function New-ServiceWindow([string]$title, [string]$workdir, [string]$command) {
    Start-Process -FilePath "powershell" -WorkingDirectory $root -WindowStyle Minimized -ArgumentList @(
        "-NoExit", "-Command",
        "`$Host.UI.RawUI.WindowTitle = '$title'; Set-Location '$workdir'; $command"
    )
}

# Служебные скрипты печатают в консоль запуска: SQL-echo (APP_DEBUG=true в .env)
# здесь не нужен, поэтому на время вызова выключается. Код выхода - в $backendExitCode.
function Invoke-BackendScript([string[]]$arguments) {
    $previousDebug = $env:APP_DEBUG
    $env:APP_DEBUG = "false"
    $script:backendExitCode = -1
    Push-Location -LiteralPath $BACKEND
    try {
        & $PY @arguments
        $script:backendExitCode = $LASTEXITCODE
    } finally {
        Pop-Location
        $env:APP_DEBUG = $previousDebug
    }
}

# Версия установленного SolidCraft CLI (подходит любая) или $null.
function Get-SolidCraftCliVersion() {
    $candidates = @(
        (Get-Command solidcraft-cli -ErrorAction SilentlyContinue).Source,
        (Join-Path $env:ProgramFiles 'SolidCraft\solidcraft-cli.exe')
    )
    if (Test-Path $ENV_FILE) {
        $line = Select-String -LiteralPath $ENV_FILE -Pattern '^APP_SOLIDCRAFT_CLI_BIN\s*=\s*(.+)$' | Select-Object -First 1
        if ($line) { $candidates = @($line.Matches[0].Groups[1].Value.Trim().Trim('"')) + $candidates }
    }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            $reply = & $candidate --version 2>$null
            if ($LASTEXITCODE -eq 0 -and "$reply" -match 'solidcraft-cli\s+(\S+)') { return $Matches[1] }
        }
    }
    return $null
}

$failed = @()

# --- 1/4. Python-окружение backend ---
$venvReady = Test-Path $PY
$depsCurrent = $false
if ($venvReady -and (Test-Path $DEPS_STAMP) -and (Test-Path $PYPROJECT)) {
    $depsCurrent = ((Get-Content $DEPS_STAMP -Raw).Trim() -eq (Get-FileHash $PYPROJECT -Algorithm SHA256).Hash)
}
if ($depsCurrent) {
    Write-Host "[1/4] Backend - .venv и зависимости готовы, пропускаю" -ForegroundColor DarkGray
} elseif ($NoInstall) {
    Write-Host "[1/4] Backend - зависимости не сверяю (-NoInstall)" -ForegroundColor DarkGray
} else {
    if (-not $venvReady) {
        if (-not (Test-Python)) {
            Write-Host "[1/4] Backend - не найден Python 3.11+ ('$PythonExe'; путь задаёт -PythonExe), пропускаю" -ForegroundColor Red
            $failed += "backend: python"
        } else {
            Write-Host "[1/4] Backend - создаю venv в backend\.venv ($PythonExe)..." -ForegroundColor Cyan
            & $PythonExe -m venv $VENV
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path $PY)) { $failed += "backend: venv" }
        }
    } else {
        Write-Host "[1/4] Backend - pyproject.toml менялся с последней установки, обновляю зависимости..." -ForegroundColor Cyan
    }
    if (-not ($failed -contains "backend: python") -and -not ($failed -contains "backend: venv")) {
        $pipExit = -1
        $stepExit = -1
        Write-Host "[1/4] Backend - pip install -e .[dev] (при первом запуске несколько минут)..." -ForegroundColor Cyan
        Push-Location -LiteralPath $BACKEND
        try {
            & $PY -m pip install --disable-pip-version-check --progress-bar off -e ".[dev]"
            $pipExit = $LASTEXITCODE
            if ($pipExit -eq 0) {
                & $PY -m pip install --quiet --disable-pip-version-check -e ".[step]"
                $stepExit = $LASTEXITCODE
            }
        } finally {
            Pop-Location
        }
        if ($pipExit -ne 0) {
            Write-Host "[1/4] Backend - ошибка установки зависимостей, запуск отменён" -ForegroundColor Red
            $failed += "backend: зависимости"
        } else {
            Set-Content -LiteralPath $DEPS_STAMP -Value (Get-FileHash $PYPROJECT -Algorithm SHA256).Hash -Encoding Ascii
            if ($stepExit -ne 0) {
                Write-Host "      Дополнение step (OCP) не установлено: импорт STEP недоступен, остальное работает." -ForegroundColor DarkYellow
                Write-Host "      Поставить вручную: cd backend; .\.venv\Scripts\python.exe -m pip install -e `".[step]`"" -ForegroundColor DarkYellow
            }
        }
    }
}

if (Ensure-EnvFile) {
    Write-Host "      Создан backend\.env из .env.example с учёткой dev-кластера; для чужого PostgreSQL поправьте APP_DATABASE_URL." -ForegroundColor DarkGray
}

# --- 2/4. PostgreSQL (dev-кластер backend\.pgdata, порт 5432) ---
if (Test-PgReady) {
    Write-Host "[2/4] PostgreSQL :5432 - уже запущен и готов, пропускаю" -ForegroundColor DarkGray
    if (Test-ForeignPg) {
        Write-Host "      Это не кластер backend\.pgdata (например, служба Windows postgresql-x64-18): у неё свой пароль - сверьте APP_DATABASE_URL в backend\.env" -ForegroundColor DarkYellow
    }
} elseif (-not (Test-Path $INITDB)) {
    Write-Host "[2/4] PostgreSQL - не найден initdb.exe в '$PgBin' (каталог задаёт -PgBin), пропускаю" -ForegroundColor Red
    $failed += "postgres"
} elseif (-not (Test-Path $PG_DATA)) {
    if ($NoInstall) {
        Write-Host "[2/4] PostgreSQL - кластер $PG_DATA не найден (-NoInstall), пропускаю" -ForegroundColor Red
        $failed += "postgres"
    } elseif (-not (Initialize-Pg)) {
        $failed += "postgres"
    } elseif (-not (Start-Pg)) {
        $failed += "postgres"
    }
} else {
    $pidFile = Join-Path $PG_DATA "postmaster.pid"
    if ((Test-Path $pidFile) -and -not (Test-Port 5432)) {
        $oldPid = Get-Content $pidFile -TotalCount 1
        if (-not (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
            Write-Host "[2/4] PostgreSQL - найден postmaster.pid мёртвого процесса $oldPid (нештатная остановка); PostgreSQL разобрётся сам" -ForegroundColor DarkYellow
        }
    }
    if (Test-Port 5432) {
        Write-Host "[2/4] PostgreSQL :5432 - порт слушается, жду готовности БД (crash-recovery)..." -ForegroundColor Cyan
        if (-not (Wait-PgReady 90)) { $failed += "postgres" }
    } elseif (-not (Start-Pg)) {
        $failed += "postgres"
    }
}

# --- 3/4. Backend (FastAPI, uvicorn :8000) ---
if (Test-Port 8000) {
    Write-Host "[3/4] Backend :8000 - уже запущен (владелец: Get-NetTCPConnection -LocalPort 8000 | select OwningProcess), пропускаю" -ForegroundColor DarkGray
} elseif (-not (Test-Path $PY)) {
    Write-Host "[3/4] Backend - не найден $PY (запустите без -NoInstall), пропускаю" -ForegroundColor Red
    $failed += "backend"
} elseif ($failed.Count -gt 0) {
    Write-Host "[3/4] Backend - среда или БД не готовы, пропуск запуска" -ForegroundColor Red
    $failed += "backend"
} else {
    Write-Host "[3/4] Backend - готовлю базу: создание, исходные НСИ, миграции Alembic..." -ForegroundColor Cyan
    $adminExitCode = -1
    Invoke-BackendScript @("-m", "scripts.bootstrap_database")
    $dbExitCode = $backendExitCode
    if ($dbExitCode -eq 0) {
        # Идемпотентно: существующего пользователя не меняет.
        Invoke-BackendScript @("-m", "scripts.create_user", $AdminEmail, $AdminPassword, "ADMIN")
        $adminExitCode = $backendExitCode
    }
    if ($dbExitCode -ne 0) {
        Write-Host "[3/4] Backend - ошибка подготовки базы, запуск отменён" -ForegroundColor Red
        $failed += "backend"
    } else {
        if ($adminExitCode -ne 0) {
            Write-Host "      Dev-админ $AdminEmail не создан и не проверен - войдите другой учётной записью" -ForegroundColor DarkYellow
        }
        Write-Host "[3/4] Backend :8000 - запускаю uvicorn (окно 'QCS: backend (8000)')..." -ForegroundColor Cyan
        New-ServiceWindow "QCS: backend (8000)" $BACKEND "& '$PY' -m uvicorn app.main:app --port 8000"
        if (-not (Wait-Http "http://localhost:8000/api/v1/health" 60)) { $failed += "backend" }
    }
}

# --- 4/4. Frontend (Next.js dev :3000) ---
if (Test-Port 3000) {
    Write-Host "[4/4] Frontend :3000 - уже запущен, пропускаю" -ForegroundColor DarkGray
} else {
    $modulesReady = Test-Path (Join-Path $NODE_MODULES "next\package.json")
    $modulesCurrent = $false
    if ($modulesReady -and (Test-Path $NPM_STAMP) -and (Test-Path $PACKAGE_LOCK)) {
        $modulesCurrent = ((Get-Content $NPM_STAMP -Raw).Trim() -eq (Get-FileHash $PACKAGE_LOCK -Algorithm SHA256).Hash)
    }
    if ($modulesCurrent) {
        Write-Host "[4/4] Frontend - node_modules соответствует package-lock.json, пропускаю установку" -ForegroundColor DarkGray
    } elseif ($NoInstall) {
        if ($modulesReady) {
            Write-Host "[4/4] Frontend - зависимости не сверяю (-NoInstall)" -ForegroundColor DarkGray
        } else {
            Write-Host "[4/4] Frontend - нет node_modules (запустите без -NoInstall), пропускаю" -ForegroundColor Red
            $failed += "frontend: зависимости"
        }
    } else {
        $npm = (Get-Command npm.cmd -ErrorAction SilentlyContinue).Source
        if (-not $npm) {
            Write-Host "[4/4] Frontend - не найден npm (установите Node.js), пропускаю" -ForegroundColor Red
            $failed += "frontend: npm"
        } else {
            $npmExit = -1
            Push-Location -LiteralPath $FRONTEND
            try {
                if ($modulesReady) {
                    Write-Host "[4/4] Frontend - package-lock.json менялся, обновляю зависимости (npm install)..." -ForegroundColor Cyan
                    & $npm install --no-audit --no-fund
                } else {
                    Write-Host "[4/4] Frontend - ставлю зависимости (npm ci; при первом запуске несколько минут)..." -ForegroundColor Cyan
                    & $npm ci --no-audit --no-fund
                }
                $npmExit = $LASTEXITCODE
            } finally {
                Pop-Location
            }
            if ($npmExit -ne 0) {
                Write-Host "[4/4] Frontend - ошибка установки зависимостей, запуск отменён" -ForegroundColor Red
                $failed += "frontend: зависимости"
            } else {
                Set-Content -LiteralPath $NPM_STAMP -Value (Get-FileHash $PACKAGE_LOCK -Algorithm SHA256).Hash -Encoding Ascii
            }
        }
    }
    if (-not ($failed -contains "frontend: npm") -and -not ($failed -contains "frontend: зависимости")) {
        Write-Host "[4/4] Frontend :3000 - запускаю npm run dev (окно 'QCS: frontend (3000)')..." -ForegroundColor Cyan
        New-ServiceWindow "QCS: frontend (3000)" $FRONTEND "npm.cmd run dev"
        if (-not (Wait-Http "http://localhost:3000" 120)) { $failed += "frontend" }
    }
}

Write-Host ""
if ($failed.Count -gt 0) {
    Write-Host "НЕ поднялись: $($failed -join ', ') - смотрите окна сервисов 'QCS: *' и $PG_LOG" -ForegroundColor Red
    Write-Host "Окна сервисов свёрнуты на панели задач; закрытие окна = остановка сервиса." -ForegroundColor DarkGray
    exit 1
}

Write-Host "Стек запущен:" -ForegroundColor Green
Write-Host "  Frontend  http://localhost:3000        (логин: admin@qcs.dev / admin12345)"
Write-Host "  Backend   http://localhost:8000/api/v1  (health: /health)"
Write-Host "  PostgreSQL :5432, БД quote_costing (фоновый процесс, окнами не управляется)"
Write-Host "  Останов backend/frontend - закрыть их окна 'QCS: *'; PostgreSQL - pg_ctl stop (см. tech.md)" -ForegroundColor DarkGray

$optional = @()
if (-not (Test-Path (Join-Path $FRONTEND "public\cad-editor\*\editor.html"))) {
    $optional += "веб-редактор SolidCraft («Новая деталь»): .\backend\scripts\download_solidcraft_web.ps1"
} else {
    # Редактор той же версии читает документы CLI наверняка, прочие форматы - не всегда.
    $cliVersion = Get-SolidCraftCliVersion
    if ($cliVersion -and -not (Test-Path (Join-Path $FRONTEND "public\cad-editor\solidcraft-web-$cliVersion\editor.html"))) {
        $optional += "веб-редактор под SolidCraft CLI $cliVersion - его модели открываются в редакторе той же версии: .\backend\scripts\download_solidcraft_web.ps1"
    }
}
try {
    if (-not (Invoke-RestMethod "http://localhost:8000/api/v1/scad/capability" -TimeoutSec 5).scad_available) {
        $optional += "OpenSCAD для SCAD-режима: .\backend\scripts\download_openscad.ps1"
    }
} catch { }
if ($optional.Count -gt 0) {
    Write-Host "На запуск не влияют, нужны для полного функционала:" -ForegroundColor DarkYellow
    $optional | ForEach-Object { Write-Host "  $_" -ForegroundColor DarkYellow }
}
exit 0
