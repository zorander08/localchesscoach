"""Профиль игрока по базе тренажёра: только чтение, без движка и сети.

База и схема — те же, что у ``coach/drill.py`` (таблица ``cards``:
``fen``, ``played_san``, ``best_san``, ``best_line``, ``grade``,
``created_at``, ``due_at``, ``ease``, ``interval_days``, ``reps``,
``lapses``). Модуль ничего не пишет и файл базы не создаёт: отсутствующая
база читается как пустой профиль, без исключений.

Два внешних ориентира взяты осознанно и с оговорками:

- Фазы партии. Lichess Insights и разборы Chess.com показывают точность и
  ошибки по фазам opening/middlegame/endgame (см. блог Chess Insights:
  https://lichess.org/@/lichess/blog/chess-insights/VmZbaigA). Здесь фаза
  считается честно по ``coach/facts.py::phase`` (материал и полный ход из
  FEN) и кладётся в ``by_phase``; это не повторение внутреннего деления
  Lichess по полуходам (``phaseAccuracies`` в их коде), а проектная фаза
  позиции из базы ошибок.
- FSRS и SM-2. Тренажёр работает по SM-2 (``ease``/интервал в базе), а
  современная замена — FSRS с состоянием Difficulty/Stability/
  Retrievability. В схеме базы полей D/S и истории повторений нет, только
  ``created_at``/``due_at`` и счётчики SM-2, поэтому честно перенести
  карточки на FSRS нельзя: нечего оптимизировать и не из чего восстанавливать
  стабильность. Как чистую функцию без изменения схемы здесь лежит только
  кривая забывания FSRS v4 ``retrievability`` (источник и формула — в её
  docstring); на сортировку уроков и на ``snapshot`` она не влияет.

Порог фразы про повторяющуюся слабость — проектное правило из задания
(не статистика Lichess/Chess.com): одна и та же категория «грейд + мотив +
фигура лучшего хода» должна встретиться не реже трёх раз за последние семь
дней, иначе фраза возвращается как None, чтобы не называть шум закономерностью.
"""
from __future__ import annotations

import math
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

import chess

from . import facts as F
from .drill import DEFAULT_DB_PATH
from .lessons import _normalize_motif as _lessons_normalize_motif
from .lessons import detect_motif

__all__ = [
    "snapshot",
    "weak_spots",
    "recent_for_phrase",
    "retrievability",
    "fsrs_retrievability",
]

_GRADE_RU = {
    "blunder": "зевок",
    "mistake": "ошибка",
    "miss": "упущенный шанс",
    "inaccuracy": "неточность",
}
# При равенстве частот важнее более тяжёлый грейд (как в drill.stats).
_GRADE_PRIORITY = {"blunder": 3, "mistake": 2, "miss": 1, "inaccuracy": 0}
# Женский род первой части фразы («твоя 4-я ошибка», а не «твой 4-й ошибка»).
_FEMININE_GRADE_RU = {"ошибка", "неточность"}
_PIECE_RU_INSTRUMENTAL = {
    "king": "королём",
    "pawn": "пешкой",
    "knight": "конём",
    "bishop": "слоном",
    "rook": "ладьёй",
    "queen": "ферзём",
}
_PIECE_EN_BY_CHESS_TYPE = {
    1: "pawn", 2: "knight", 3: "bishop", 4: "rook", 5: "queen", 6: "king",
}
_PIECE_EN_BY_SAN_LETTER = {
    "K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight",
}
# Родительный падеж мотивов: «зевок вилки», «ошибка связки» и так далее.
_MOTIF_GENITIVE = {
    "вилка": "вилки",
    "связка": "связки",
    "рентген": "рентгена",
    "последняя горизонталь": "последней горизонтали",
    "открытое нападение": "открытого нападения",
    "висячая фигура": "висячей фигуры",
    "мат": "мата",
}
_FEMININE_MOTIF_GENITIVE = {"вилки", "связки", "последней горизонтали"}


def retrievability(elapsed_days, stability_days) -> float:
    """Вероятность вспомнить карточку через ``elapsed_days`` дней (FSRS v4).

    Чистая функция и единственное место, где здесь появляется FSRS; базу
    она не читает и не меняет. Опубликованная кривая FSRS v4 (DHP/DSR):

        R(t, S) = (1 + t / (9 * S)) ** -1,

    где ``t`` — дней с последнего повторения, ``S`` — стабильность в днях;
    при ``t = S`` получается ровно 0.9, то есть стабильность — интервал
    падения вспоминаемости со 100% до 90%. Коэффициенты версии v4:
    DECAY=-1, FACTOR=1/9 (в FSRS-4.5 их меняли, в v4 формула именно такая).

    Источник: https://github.com/open-spaced-repetition/awesome-fsrs/wiki/The-Algorithm
    (раздел «FSRS v4», Retrievability).

    Это не планировщик FSRS целиком: обновление Difficulty/Stability после
    ответов требует истории повторений и подобранных под пользователя
    параметров, а в нашей базе тренажёра (SM-2) их нет. Поэтому функция —
    только кривая для будущего интегратора, а не замена SM-2 внутри модуля.
    """
    try:
        elapsed = float(elapsed_days)
        stability = float(stability_days)
    except (TypeError, ValueError):
        return 0.0
    if math.isnan(elapsed) or math.isnan(stability):
        return 0.0
    if elapsed <= 0:
        return 1.0
    if stability <= 0:
        return 0.0
    return (1.0 + elapsed / (9.0 * stability)) ** -1


# Читаемое имя той же чистой функции для интеграторов по FSRS.
fsrs_retrievability = retrievability


def _resolve_db_path(db_path=None) -> Path:
    return Path(db_path) if db_path is not None else DEFAULT_DB_PATH


def _read_rows(db_path=None) -> list[dict]:
    """Только чтение: строки таблицы cards или пустой список без исключений.

    Отсутствующий файл не создаём (URI ``mode=ro``), отсутствующую таблицу
    и битую базу считаем пустой базой. Значения в запросах — параметрами.
    """
    chosen = _resolve_db_path(db_path)
    try:
        if not chosen.is_file():
            return []
        uri = chosen.resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
    except Exception:
        return []
    try:
        conn.row_factory = sqlite3.Row
        exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = ? AND name = ?",
            ("table", "cards"),
        ).fetchone()
        if exists is None:
            return []
        rows = conn.execute("SELECT * FROM cards ORDER BY id ASC").fetchall()
        return [dict(row) for row in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _today(now=None) -> date:
    """Приводит now (date / datetime / ISO-строку / None) к дате."""
    try:
        if now is None:
            return date.today()
        if isinstance(now, datetime):
            return now.date()
        if isinstance(now, date):
            return now
        if isinstance(now, str):
            return date.fromisoformat(now[:10])
    except Exception:
        return date.today()
    return date.today()


def _parse_date(value) -> date | None:
    """Дата из created_at/due_at; мусор возвращает None, а не падает."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) >= 10:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _piece_from_san_hint(san) -> str | None:
    """Фигура по первой букве SAN — запасной путь без позиции fen.

    Зеркалит логику ``coach/drill.py``: фигура по нотации, а не гадание;
    пешка начинается с буквы вертикали, рокировка даёт короля.
    """
    text = str(san or "").strip()
    if not text:
        return None
    if text.upper().startswith("O-O") or text.startswith("0-0"):
        return "king"
    if text[0] in _PIECE_EN_BY_SAN_LETTER:
        return _PIECE_EN_BY_SAN_LETTER[text[0]]
    if text[0] in "abcdefgh":
        return "pawn"
    return None


def _best_piece_en(fen, best_san) -> str | None:
    """Английское имя фигуры лучшего хода (через fen, иначе по SAN)."""
    try:
        board = chess.Board(str(fen))
        move = board.parse_san(str(best_san))
        piece_type = board.piece_type_at(move.from_square)
        if piece_type is not None:
            return _PIECE_EN_BY_CHESS_TYPE.get(int(piece_type))
    except Exception:
        pass
    return _piece_from_san_hint(best_san)


def _phase_en(fen) -> str | None:
    """opening/middlegame/endgame по facts.phase, None на битой позиции."""
    try:
        board = chess.Board(str(fen))
        phase = F.phase(board)
    except Exception:
        return None
    return phase if phase in ("opening", "middlegame", "endgame") else None


def _detect_row_motif(fen, best_san) -> str | None:
    """Мотив лучшего хода карточки или None, если честно определить нельзя."""
    try:
        board = chess.Board(str(fen))
    except Exception:
        return None
    return detect_motif(board, str(best_san))


def _label_for(grade: str, motif: str | None, piece: str | None) -> str:
    """Человекочитаемая категория: «зевок вилки конём»."""
    grade_ru = _GRADE_RU.get(grade, grade)
    parts = []
    if grade_ru:
        parts.append(grade_ru)
    if motif:
        parts.append(_MOTIF_GENITIVE.get(motif, motif))
    if piece:
        parts.append(_PIECE_RU_INSTRUMENTAL.get(piece, piece))
    return " ".join(parts) if parts else "ошибка"


def _enrich(rows: list[dict]) -> list[dict]:
    """Обогащает строки категориями: грейд, фигура, мотив, фаза, даты."""
    enriched = []
    for row in rows:
        grade = str(row.get("grade") or "").strip().lower()
        piece = _best_piece_en(row.get("fen"), row.get("best_san"))
        motif = _detect_row_motif(row.get("fen"), row.get("best_san"))
        enriched.append(
            {
                "grade": grade,
                "piece": piece,
                "motif": motif,
                "phase": _phase_en(row.get("fen")),
                "label": _label_for(grade, motif, piece),
                "created": _parse_date(row.get("created_at")),
                "due": _parse_date(row.get("due_at")),
            }
        )
    return enriched


def _rank_categories(enriched: list[dict]) -> list[dict]:
    """Ранжирует категории (грейд, мотив, фигура) по частоте, детерминированно."""
    counter = Counter(
        (item["grade"], item["motif"], item["piece"]) for item in enriched
    )
    total = len(enriched)
    ranked = []
    for (grade, motif, piece), count in counter.items():
        label = _label_for(grade, motif, piece)
        ranked.append(
            {
                "grade": grade,
                "motif": motif,
                "piece": piece,
                "count": int(count),
                "total": int(total),
                "label": label,
                "phrase": label,
                "category": label,
                "description": f"{label} — {count} из {total}",
            }
        )
    ranked.sort(
        key=lambda item: (
            -item["count"],
            -_GRADE_PRIORITY.get(item["grade"], 0),
            item["motif"] or "",
            item["piece"] or "",
            item["grade"],
        )
    )
    return ranked


def _streak_days(created_dates: set[date], today: date) -> int:
    """Дни подряд с активностью: от сегодня, либо ещё не оборванная серия со вчера."""
    if today in created_dates:
        cursor = today
    elif (today - timedelta(days=1)) in created_dates:
        cursor = today - timedelta(days=1)
    else:
        return 0
    streak = 0
    while cursor in created_dates:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def snapshot(db_path=None, now=None) -> dict:
    """Снимок профиля по базе тренажёра (только чтение).

    Ключи: ``total`` — всего карточек; ``by_grade`` — по грейдам
    (blunder/mistake/miss всегда присутствуют с нулями, прочие добавляются);
    ``by_piece`` — по фигуре лучшего хода (шесть фигур всегда присутствуют);
    ``by_motif`` — по распознанным мотивам, добавляется только если хотя бы
    у одной карточки мотив честно определился; ``by_phase`` — по фазам
    opening/middlegame/endgame через ``facts.phase`` (битые FEN не считаются);
    ``due_today`` — срок <= сегодня; ``last7``/``last30`` — карточек,
    созданных за последние 7/30 дней включая сегодня; ``streak_days`` —
    дней подряд с созданиями карточек (см. ``_streak_days``);
    ``top_weakness`` — строка вида «чаще всего: зевок вилки конём, 6 из 9»
    или None на пустой базе; ``trend`` — список ``(YYYY-MM-DD, count)`` за
    14 дней, заканчивая сегодня, нули включаются.
    """
    today = _today(now)
    enriched = _enrich(_read_rows(db_path))
    total = len(enriched)

    by_grade: dict[str, int] = {"blunder": 0, "mistake": 0, "miss": 0}
    by_piece: dict[str, int] = {
        "king": 0, "pawn": 0, "knight": 0, "bishop": 0, "rook": 0, "queen": 0,
    }
    by_motif: dict[str, int] = {}
    by_phase: dict[str, int] = {
        "opening": 0, "middlegame": 0, "endgame": 0,
    }
    created_dates: set[date] = set()
    trend_counts: Counter = Counter()
    last7 = 0
    last30 = 0
    due_today = 0

    cutoff7 = today - timedelta(days=6)
    cutoff30 = today - timedelta(days=29)
    trend_start = today - timedelta(days=13)

    for item in enriched:
        if item["grade"]:
            by_grade[item["grade"]] = by_grade.get(item["grade"], 0) + 1
        if item["piece"] is not None:
            by_piece[item["piece"]] = by_piece.get(item["piece"], 0) + 1
        if item["motif"] is not None:
            by_motif[item["motif"]] = by_motif.get(item["motif"], 0) + 1
        if item["phase"] is not None:
            by_phase[item["phase"]] = by_phase.get(item["phase"], 0) + 1
        if item["due"] is not None and item["due"] <= today:
            due_today += 1
        created = item["created"]
        if created is not None:
            created_dates.add(created)
            if created >= cutoff7:
                last7 += 1
            if created >= cutoff30:
                last30 += 1
            if trend_start <= created <= today:
                trend_counts[created] += 1

    trend = []
    for offset in range(13, -1, -1):
        day = today - timedelta(days=offset)
        trend.append((day.isoformat(), int(trend_counts.get(day, 0))))

    top_weakness = None
    if total > 0:
        ranked = _rank_categories(enriched)
        if ranked:
            top = ranked[0]
            top_weakness = f"чаще всего: {top['label']}, {top['count']} из {total}"

    result = {
        "total": int(total),
        "by_grade": by_grade,
        "by_piece": by_piece,
        "due_today": int(due_today),
        "last7": int(last7),
        "last30": int(last30),
        "streak_days": int(_streak_days(created_dates, today)),
        "top_weakness": top_weakness,
        "trend": trend,
        "by_phase": by_phase,
    }
    if by_motif:
        result["by_motif"] = by_motif
    return result


def weak_spots(db_path=None, limit=3, now=None) -> list[dict]:
    """Самые частые категории ошибок с человекочитаемой формулировкой.

    Категория — «грейд + мотив + фигура лучшего хода». Каждый элемент:
    ``grade``, ``motif``, ``piece``, ``count``, ``total``, ``label``
    («зевок вилки конём») и алиасы ``phrase``/``category``/``description``
    («зевок вилки конём — 6 из 9»). Порядок: частота убывает, при равенстве
    тяжелее грейд, дальше — по мотиву и фигуре (детерминированно).
    ``limit=None`` — без ограничения, ``limit <= 0`` — пустой список.
    Аргумент ``now`` здесь не нужен для категорий и принимается только для
    единообразия сигнатур; он ни на что не влияет.
    """
    if limit is not None:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 3
        if limit <= 0:
            return []
    enriched = _enrich(_read_rows(db_path))
    ranked = _rank_categories(enriched)
    return ranked if limit is None else ranked[:limit]


def _ordinal_phrase(label: str, count: int) -> str:
    """«это твой 4-й зевок … за неделю» с родом по первой части метки."""
    first_word = label.split(" ", 1)[0] if label else ""
    feminine = (
        first_word in _FEMININE_GRADE_RU
        or first_word in _FEMININE_MOTIF_GENITIVE
    )
    possessive = "твоя" if feminine else "твой"
    suffix = "я" if feminine else "й"
    return f"это {possessive} {count}-{suffix} {label} за неделю"


def recent_for_phrase(db_path=None, motif=None, now=None) -> str | None:
    """Готовая фраза про повторяющуюся слабость за неделю или None.

    Считает карточки, созданные за последние 7 дней включая сегодня.
    Если дан ``motif`` (русский или английский синоним из lessons), фраза
    строится по самому частому сочетанию внутри этого мотива; если нет —
    по самой частой категории «грейд + мотив + фигура» за неделю. Порог:
    меньше трёх повторений одной категории — None (см. докстринг модуля).

    Пример: «это твой 4-й зевок вилки конём за неделю».
    """
    today = _today(now)
    enriched = _enrich(_read_rows(db_path))
    cutoff = today - timedelta(days=6)
    recent = [
        item for item in enriched
        if item["created"] is not None and cutoff <= item["created"] <= today
    ]
    if motif is not None:
        wanted = _lessons_normalize_motif(motif)
        if wanted is None:
            return None
        recent = [item for item in recent if item["motif"] == wanted]
    if not recent:
        return None
    ranked = _rank_categories(recent)
    if not ranked or ranked[0]["count"] < 3:
        return None
    top = ranked[0]
    return _ordinal_phrase(top["label"], int(top["count"]))
