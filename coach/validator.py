"""Проверка ответа LLM: ни одного выдуманного хода.

Модель не имеет права упоминать ход, которого нет среди:
  * сыгранного хода,
  * ходов лучших линий Stockfish,
  * легальных ходов в текущей позиции.
"""
from __future__ import annotations

import re
import chess

# Ходы с фигурой, взятием, превращением, шахом или рокировкой — их проверяем строго.
# Голые клетки вроде "e4" считаем упоминанием поля, а не ходом (иначе ложные срабатывания).
MOVE_RE = re.compile(
    r"(?<![\w-])("
    r"O-O(?:-O)?"
    r"|[KQRBN][a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?"
    r"|[a-h]x[a-h][1-8](?:=[QRBN])?[+#]?"
    r")"
)


def normalize(token: str) -> str:
    token = token.replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    return token.rstrip("!?")


def extract(text: str) -> list[str]:
    return [normalize(t) for t in MOVE_RE.findall(text)]


def build_allowed(board_before: chess.Board, board_after: chess.Board, pvs: list[list[chess.Move]]) -> set[str]:
    allowed: set[str] = set()
    for b in (board_before, board_after):
        for m in b.legal_moves:
            allowed.add(b.san(m))
    # ходы внутри линий PV считаем в контексте их позиции
    for b, pv in ((board_before, pvs[0] if pvs else []), (board_after, pvs[1] if len(pvs) > 1 else [])):
        cur = b.copy(stack=False)
        for m in pv:
            if m not in cur.legal_moves:
                break
            allowed.add(cur.san(m))
            cur.push(m)
    return {normalize(x) for x in allowed}


def violations(text: str, allowed: set[str]) -> list[str]:
    allowed_stripped = {a.rstrip("+#") for a in allowed}
    out = []
    for m in extract(text):
        if m in allowed:
            continue
        if m.rstrip("+#") in allowed_stripped:
            continue
        out.append(m)
    return out


# слова, которые нельзя говорить про хороший ход
PRAISE_BAD = ("ошиб", "зевок", "неточн", "плох", "провал", "потерял", "слаб")


def contradictions(text: str, tone: str) -> list[str]:
    """Модель сказала «ошибка» про ход, который движок считает хорошим."""
    if tone != "praise":
        return []
    low = text.lower()
    return [w for w in PRAISE_BAD if w in low]


def numbers(text: str) -> list[str]:
    """Числа и проценты: модель любит добавлять выдуманные «минус 30%»."""
    return re.findall(r"\d+(?:[.,]\d+)?", text)


# шахматные понятия: если модель вводит понятие, которого нет в черновике,
# это почти всегда домысел («король в центре без защиты» про рокировку)
CHESS_TERMS = (
    "корол", "ферз", "ладь", "слон", "конь", "коня", "коней", "конём",
    "пешк", "центр", "фланг", "рокир", "защит", "удар", "вилк", "связк",
    "темп", "диагонал", "клет", "размен", "атак", "угроз", "давлен",
)

# «Sxd4», «Txd4» — модель переводит N/R на немецкий/русский
FOREIGN_MOVE = re.compile(r"\b[SLTDK][a-h]?[1-8]?x?[a-h][1-8]")
# «О-О» кириллицей, «0-0» цифрами
FOREIGN_CASTLE = re.compile(r"\b[Оо0]-[Оо0](-[Оо0])?\b")


def new_terms(text: str, draft: str) -> list[str]:
    d = draft.lower()
    low = text.lower()
    return [t for t in CHESS_TERMS if t in low and t not in d]


def foreign_moves(text: str) -> list[str]:
    return FOREIGN_MOVE.findall(text) + FOREIGN_CASTLE.findall(text)


def percent_words(text: str, draft: str) -> list[str]:
    """«упали с сорока шести процентов» — цифры модель заменила словами, проверить нельзя."""
    if "%" not in draft:
        return []
    low = text.lower()
    if ("процент" in low or "%" in low) and not any(ch.isdigit() for ch in text):
        return ["проценты словами вместо цифр"]
    return []
