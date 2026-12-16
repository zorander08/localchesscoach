"""База дебютов Lichess (CC0): позиция -> ECO и название.

Данные лежат в coach/data/openings.json (EPD -> [ECO, название]).
Загружаются лениво: если база не нужна, она не читается.
"""
from __future__ import annotations

import json
from pathlib import Path

import chess

_DATA = Path(__file__).with_name("data") / "openings.json"
_cache: dict[str, list[str]] | None = None


def _book() -> dict[str, list[str]]:
    """Ленивая загрузка базы; отсутствующий или битый файл = пустая книга.

    База дебютов улучшает разбор (название дебюта, грейд ``book``, фазы
    точности), но не обязательна для игры и тестов: без неё
    ``lookup`` просто возвращает None. Иначе первый же вызов рушил бы
    ``/api/state`` в чистом клоне или с испорченным файлом.
    """
    global _cache
    if _cache is None:
        try:
            with open(_DATA, encoding="utf-8") as f:
                loaded = json.load(f)
            _cache = loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            _cache = {}
    return _cache


def lookup(board: chess.Board) -> dict | None:
    """ECO и название дебюта для позиции; None, если позиция вне книги."""
    entry = _book().get(board.epd())
    if not entry:
        return None
    return {"eco": entry[0], "name": entry[1]}
