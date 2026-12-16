# Пример настроек окружения (PowerShell). Скопируй нужные строки в свой профиль
# или запускай перед командой:  . .\scripts\env.example.ps1 ; python -m coach.web
# Все переменные читаются в coach/config.py; пустые/незаданные берут дефолты.

# --- движок (судья) ---
# $env:STOCKFISH_PATH = "C:\tools\stockfish\stockfish.exe"
# $env:SF_DEPTH = "16"          # глубина разбора партии
# $env:SF_QUICK_DEPTH = "12"    # глубина шкалы оценки и подсказок
# $env:SF_MOVETIME = "0"        # >0 — считать по времени (сек) вместо глубины
# $env:SF_THREADS = "4"
# $env:SF_HASH_MB = "256"

# --- соперник ---
# $env:OPPONENT = "stockfish"   # stockfish | maia
# $env:OPPONENT_ELO = "1400"
# $env:MAIA_PATH = "maia3-5m"

# --- локальная языковая модель (опционально; без неё — шаблоны) ---
# $env:LLM_PROVIDER = "ollama"  # ollama | openai | none
# $env:LLM_MODEL = "qwen3.5:4b"
# $env:LLM_MODEL_DEEP = ""      # отдельная модель для «Спроси тренера»
# $env:LLM_BASE_URL = "http://localhost:11434"
# $env:LLM_API_KEY = ""
# $env:LLM_NUM_CTX = "8192"

# --- тренер ---
# $env:USER_ELO = "1400"
# $env:CHESSCOACH_DATA = "C:\coach-data"   # каталог данных (сейчас только создаётся)
# $env:COACH_LANG = "ru"
