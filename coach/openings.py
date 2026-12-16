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
    global _cache
    if _cache is None:
        if not _DATA.is_file():
            # Отсутствие опциональной книги не должно ломать создание партии.
            _cache = {}
        else:
            with open(_DATA, encoding="utf-8") as f:
                _cache = json.load(f)
    return _cache


def lookup(board: chess.Board) -> dict | None:
    """ECO и название дебюта для позиции; None, если позиция вне книги."""
    entry = _book().get(board.epd())
    if not entry:
        return None
    return {"eco": entry[0], "name": entry[1]}
