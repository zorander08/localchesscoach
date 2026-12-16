# Запуск ChessCoach одной командой (Windows PowerShell):
#   .\run.ps1
# Создаёт .venv, ставит зависимости, при необходимости скачивает Stockfish
# и открывает приложение (окно pywebview или браузер).
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Создаю окружение .venv..."
    python -m venv .venv
}
$py = ".venv\Scripts\python.exe"

& $py -m pip install --upgrade pip --quiet
& $py -m pip install -r requirements.txt --quiet

$hasEngine = (Test-Path "engines\stockfish\stockfish-windows-x86-64-universal.exe") `
    -or (Test-Path "engines\stockfish\stockfish.exe") `
    -or (Get-Command stockfish -ErrorAction SilentlyContinue)
if (-not $hasEngine) {
    Write-Host "Stockfish не найден — скачиваю..."
    & $py scripts\fetch_stockfish.py
}

& $py -m coach.app
