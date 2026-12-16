"""Настройки проекта. Всё через переменные окружения, дефолты под RTX 4060 Ti 8 GB."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("CHESSCOACH_DATA", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

# --- движок (судья) -------------------------------------------------------
# Путь ищется так: STOCKFISH_PATH из окружения -> бинарник в engines/stockfish/ ->
# stockfish из PATH. Это позволяет клонировать проект на Linux/macOS и CI без
# правки кода: скрипт scripts/fetch_stockfish.py кладёт файл в engines/stockfish/.
_LOCAL_STOCKFISH = (
    ROOT / "engines" / "stockfish" / "stockfish-windows-x86-64-universal.exe",
    ROOT / "engines" / "stockfish" / "stockfish.exe",
    ROOT / "engines" / "stockfish" / "stockfish",
)


def _find_stockfish() -> Path:
    env = os.getenv("STOCKFISH_PATH")
    if env:
        return Path(env)
    for candidate in _LOCAL_STOCKFISH:
        if candidate.exists():
            return candidate
    from_path = shutil.which("stockfish")
    if from_path:
        return Path(from_path)
    # Ничего не нашли — путь по умолчанию нужен только для внятной ошибки.
    return _LOCAL_STOCKFISH[0]


STOCKFISH_PATH = _find_stockfish()
SF_DEPTH = int(os.getenv("SF_DEPTH", "16"))       # глубина для комментариев
SF_QUICK_DEPTH = int(os.getenv("SF_QUICK_DEPTH", "12"))  # интерактивная оценка и подсказки
SF_MOVETIME = float(os.getenv("SF_MOVETIME", "0"))  # >0 — считать по времени
SF_THREADS = int(os.getenv("SF_THREADS", "4"))
SF_HASH_MB = int(os.getenv("SF_HASH_MB", "256"))

# --- соперник -------------------------------------------------------------
OPPONENT = os.getenv("OPPONENT", "stockfish")  # stockfish | maia
OPPONENT_ELO = int(os.getenv("OPPONENT_ELO", "1400"))
MAIA_PATH = os.getenv("MAIA_PATH", "maia3-uci")  # команда UCI-движка Maia-3

# --- языковая модель ------------------------------------------------------
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "ollama")  # ollama | openai | none
LLM_MODEL = os.getenv("LLM_MODEL", "qwen3.5:4b")
# модель для разбора партии и «Спроси тренера» (если пусто — берётся LLM_MODEL)
LLM_MODEL_DEEP = os.getenv("LLM_MODEL_DEEP", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "http://localhost:11434")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "40"))
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.3"))
LLM_NUM_CTX = int(os.getenv("LLM_NUM_CTX", "8192"))
LLM_KEEP_ALIVE = os.getenv("LLM_KEEP_ALIVE", "30m")  # держим модель в VRAM

# --- тренер ---------------------------------------------------------------
USER_ELO = int(os.getenv("USER_ELO", "1400"))
COMMENT_FROM = os.getenv("COMMENT_FROM", "inaccuracy")  # с какого грейда комментировать
LANG = os.getenv("COACH_LANG", "ru")

GRADE_ORDER = ["best", "excellent", "good", "inaccuracy", "mistake", "blunder"]
