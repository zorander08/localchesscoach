# Сторонние компоненты и лицензии

Код самого ChessCoach распространяется под **GPL-3.0-or-later** (см. `LICENSE`):
это совместимо с GPL-зависимостями ниже (python-chess, Chessground, Stockfish).

## Зависимости

| Компонент | Где | Лицензия | Примечание |
|---|---|---|---|
| [python-chess](https://pypi.org/project/chess/) | `requirements.txt` | GPL-3.0-or-later | импортируется как библиотека |
| [requests](https://pypi.org/project/requests/) | `requirements.txt` | Apache-2.0 | HTTP к Ollama / OpenAI-совместимому серверу |
| [FastAPI](https://fastapi.tiangolo.com/) | `requirements.txt` | MIT | веб-сервер |
| [uvicorn](https://www.uvicorn.org/) | `requirements.txt` | BSD-3-Clause | ASGI-сервер |
| [pytest](https://pytest.org/) | `requirements-dev.txt` | MIT | тесты |
| [Stockfish](https://stockfishchess.org/) | не входит в репозиторий; ставится `scripts/fetch_stockfish.py` в `engines/stockfish/` | GPL-3.0 | запускается отдельным процессом (UCI) |
| [Maia-3](https://github.com/CSSLab/maia3) | опционально, не входит | AGPL-3.0 (код); лицензия весов — по карточке модели | соперник-человекоподобная модель; ставится отдельно |
| [Ollama](https://ollama.com/) + `qwen3.5:4b` | опционально | Ollama — MIT; `Qwen/Qwen3.5-4B` — Apache-2.0 | проверяй лицензию конкретного чекпоинта |
| [pywebview](https://pywebview.flowrl.com/) | опционально | BSD-3-Clause | отдельное окно приложения |

## Ассеты в репозитории

| Файл | Происхождение | Лицензия |
|---|---|---|
| `web/vendor/chessground.min.js`, `web/vendor/chessground.base.css` | [lichess-org/chessground](https://github.com/lichess-org/chessground) | GPL-3.0-or-later |
| `web/pieces/*.svg` (12 фигур) | набор **cburnett** (Colin M.L. Burnett), стандартный набор Lichess/Wikipedia | GPLv2+ / CC BY-SA 3.0 — совместимо с GPL-3.0 |
| `web/pieces/side-white.svg`, `side-black.svg`, `side-random.svg` | нарисованы для проекта (простые круги) | GPL-3.0-or-later |
| `web/board-bg.png` | простая текстура доски (зелёный/кремовый) | GPL-3.0-or-later |
| `web/coach.png` | аватар тренера-кота; замени на своего, если нужен другой | считать placeholder’ом |
| `web/sounds/*.wav` | синтезированы `web/sounds/make_sounds.py` на стандартной библиотеке | GPL-3.0-or-later |
| `coach/data/openings.json`, `coach/openings.py` | [lichess-org/chess-openings](https://github.com/lichess-org/chess-openings) | CC0-1.0 |
| Puzzle Database, импортируемая через `scripts/fetch_puzzles.py` в `data/puzzles.db` | [Lichess Database](https://database.lichess.org/) | CC0-1.0; исходные CSV/zstd-файлы не включаются в Git |

## Чего в репозитории нет (и почему)

- `web/pieces/chesscom/` — фигуры и иконки Chess.com. Это их копирайт: файлы
  лежат в `.gitignore` и подключаются только локально (если папка есть, `app.js`
  сам снимает класс `pieces-free` с `<body>`). В чистом клоне работают свободные
  `web/pieces/*.svg`.
- `engines/` — бинарник Stockfish (~100 МБ) и веса Maia-3. Ставятся скриптом
  `scripts/fetch_stockfish.py` / отдельно.
- `data/` — база тренажёра `coach.db`, партии и отчёты пользователя.
- `*.pgn`, `.env` — локальные файлы пользователя.

## Ссылки на источники методологии

- Win% и точность — Lichess: `AccuracyPercent.scala`, `scalachess`
  (https://github.com/lichess-org/scalachess).
- Формула вероятности победы: `winpct.py` (сверено с Lichess).
- Пороги грейдов 10/20/30 пунктов win% — практика Lichess и Chess.com.
- SM-2 — SuperMemo 2 (P. Woźniak, 1987).
- Дебюты — `lichess-org/chess-openings` (CC0-1.0).
