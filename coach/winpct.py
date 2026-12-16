"""Оценка -> вероятность победы -> грейд хода (формула Lichess)."""
from __future__ import annotations

import math

# пороги падения win% (как у Lichess)
INACCURACY = 10.0
MISTAKE = 20.0
BLUNDER = 30.0


def cp_to_winpct(cp: int) -> float:
    """Вероятность победы (0..100) для стороны, чья оценка передана."""
    cp = max(-2000, min(2000, cp))
    return 50 + 50 * (2 / (1 + math.exp(-0.00368208 * cp)) - 1)


def grade(drop: float, is_best: bool) -> str:
    if is_best:
        return "best"
    if drop >= BLUNDER:
        return "blunder"
    if drop >= MISTAKE:
        return "mistake"
    if drop >= INACCURACY:
        return "inaccuracy"
    if drop >= 5:
        return "good"
    return "excellent"


GRADE_RU = {
    "brilliant": "блестящий ход",
    "great": "единственный сильный ход",
    "best": "лучший ход",
    "excellent": "отличный ход",
    "good": "хороший ход",
    "book": "теория",
    "inaccuracy": "неточность",
    "mistake": "ошибка",
    "blunder": "зевок",
    "miss": "упущенный шанс",
}

GRADE_ICON = {
    "brilliant": "!!",
    "great": "!",
    "best": "★",
    "excellent": "✓",
    "good": "✓",
    "book": "≡",
    "inaccuracy": "?!",
    "mistake": "?",
    "blunder": "??",
    "miss": "✗",
}

# css-классы для бейджей
GRADE_CLASS = {
    "brilliant": "brilliant",
    "great": "great",
    "best": "best",
    "excellent": "excellent",
    "good": "good",
    "book": "book",
    "inaccuracy": "inaccuracy",
    "mistake": "mistake",
    "blunder": "blunder",
    "miss": "miss",
}

# хорошие ходы (для praises) и плохие
GOOD = ("brilliant", "great", "best", "excellent", "good", "book")
BAD = ("inaccuracy", "mistake", "blunder", "miss")
