#!/usr/bin/env sh
# Запуск ChessCoach одной командой (Linux / macOS):
#   sh run.sh
# Создаёт .venv, ставит зависимости, при необходимости скачивает Stockfish
# и открывает приложение (окно pywebview или браузер).
set -e
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Создаю окружение .venv..."
  python3 -m venv .venv
fi
. .venv/bin/activate

python -m pip install --upgrade pip --quiet
python -m pip install -r requirements.txt --quiet

if [ ! -x engines/stockfish/stockfish ] && ! command -v stockfish >/dev/null 2>&1; then
  echo "Stockfish не найден — скачиваю..."
  python scripts/fetch_stockfish.py
fi

python -m coach.app
