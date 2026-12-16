"""Тренажёр ошибок: карточки в SQLite с интервальным повторением.

Идея простая: разобранные ошибки (mistake / blunder / miss) падают в базу
``data/coach.db``, а потом пользователь каждый день повторяет их в консоли
(``python -m coach drill``), пока не начнёт стабильно находить лучший ход.

Интервал — бинарная адаптация SM-2 (Woźniak, 1990): у нас нет шкалы q=0..5,
есть только «нашёл лучший ход / не нашёл», поэтому успех считаем как q=4
(«правильно, после колебания» — ease по формуле SM-2 не меняется), а провал —
как q=2 («неправильно, но после подсказки ход кажется лёгким» — ease падает
на 0.32). Формула ease и её пол 1.3 — канонические SM-2; дальше третьего
шага интервал тоже растёт канонически: I(n) = ceil(I(n-1) * ease).

Два осознанных отступления от канона — по ТЗ проекта, не по невнимательности:
канонический SM-2 даёт интервалы 1, 6, 15..., а здесь задано 1 -> 3 -> 7;
и при провале канон ставит I=1 (завтра), а здесь карточка остаётся на
сегодня (интервал 0), как learning step в день сессии.

Только стандартная библиотека (sqlite3, datetime), без новых зависимостей.

Дневной план и недельный отчёт (``daily_plan`` / ``week_report`` ниже)
сделаны по двум внешним образцам, своими словами и без копирования их кода:

- Anki, Deck Options (Daily Limits и FSRS): новые карточки и повторения
  ограничиваются по отдельности; если просроченных повторений много,
  новые не стоит добавлять, пока не разберёшь очередь. Поэтому здесь
  сначала идут просроченные повторения, а новых — не больше отдельной
  нормы на день.
  https://docs.ankiweb.net/deck-options.html
- Chess.com, Streaks и Daily Puzzle: короткий ежедневный ритуал
  (пазл дня, уро­ки/разбор засчитываются в серию дней) поддерживает
  привычку лучше, чем редкие длинные сессии.
  https://support.chess.com/en/articles/9714718-what-are-streaks
  https://support.chess.com/en/articles/8708990-how-does-the-daily-puzzle-work

FSRS здесь не внедрён: у базы SM-2 нет истории D/S состояний и журнала
ответов, поэтому честно ведём только собственный журнал повторений
(таблица ``review_log``, см. ``week_report``), а интервалы по-прежнему
считает бинарная адаптация SM-2 выше.
"""
from __future__ import annotations

import math
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

# База по умолчанию: <корень проекта>/data/coach.db (папка создастся сама).
DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "coach.db"

INITIAL_EASE = 2.5   # стартовый EF в SM-2
MIN_EASE = 1.3       # канонический пол EF в SM-2: ниже не опускаемся
# Бинарный исход -> оценка q по шкале SM-2 (0..5), см. докстринг модуля.
_SUCCESS_QUALITY = 4  # правильно (после колебания): delta EF = 0
_FAILURE_QUALITY = 2  # неправильно, после подсказки ход кажется лёгким: -0.32
# Первые интервалы при серии успехов — по ТЗ проекта (канон SM-2: 1, 6, ...).
_FIRST_INTERVALS = (1, 3, 7)

__all__ = [
    "DEFAULT_DB_PATH",
    "init_db",
    "add_mistake",
    "add_card",
    "get_card",
    "due_cards",
    "record_result",
    "stats",
    "daily_plan",
    "week_report",
]


class Card(dict):
    """Карточка из базы: обычный dict, но поля доступны и как атрибуты."""

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


# ----------------------------------------------------------------------
# Служебные помощники
# ----------------------------------------------------------------------
def _resolve_db_path(db_path=None, path=None) -> Path:
    """Выбирает путь к базе: явный db_path/path или база по умолчанию."""
    chosen = db_path if db_path is not None else path
    if chosen is None:
        return DEFAULT_DB_PATH
    return Path(chosen)


def _to_date(value=None) -> date:
    """Приводит now (date / datetime / ISO-строку / None) к дате."""
    if value is None:
        return date.today()
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value[:10])
    raise TypeError(f"Не понял дату: {value!r}")


def _is_date_string(value) -> bool:
    """True, если строка похожа на ISO-дату YYYY-MM-DD (а не на путь)."""
    if not isinstance(value, str) or len(value) < 10:
        return False
    if value[4] != "-" or value[7] != "-":
        return False
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        return False
    return True


def _coerce_now_and_path(now, db_path, path):
    """Разбирает спорные позиционные аргументы.

    record_result(id, success, <что-то>) иногда зовут с путём к базе третьим
    аргументом, а иногда с датой. Если третьим прилетел путь (или строка-
    не-дата), а путь явно не задан — считаем это путём к базе.
    """
    if db_path is None and path is None:
        if isinstance(now, (os.PathLike, Path)):
            return None, now, None
        if isinstance(now, str) and not _is_date_string(now):
            return None, now, None
    return now, db_path, path


def _format_best_line(best_line) -> str:
    """Линия может прийти списком SAN (из facts) или готовой строкой."""
    if best_line is None:
        return ""
    if isinstance(best_line, (list, tuple)):
        return " ".join(str(x) for x in best_line if x)
    return str(best_line)


def _connect(db_path=None, path=None) -> sqlite3.Connection:
    """Открывает соединение с базой (предварительно создав её)."""
    db_file = init_db(path=path, db_path=db_path)
    conn = sqlite3.connect(db_file)
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_card(row) -> Card:
    return Card(dict(row))


# ----------------------------------------------------------------------
# База данных
# ----------------------------------------------------------------------
def init_db(path=None, db_path=None) -> Path:
    """Создаёт папку data/ (если надо) и таблицу карточек. Возвращает путь.

    ``path`` и ``db_path`` — один и тот же аргумент под двумя именами:
    первое имя — как в задании (init_db(path)), второе — для единообразия
    с остальными функциями.
    """
    db_file = _resolve_db_path(db_path, path)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    # NB: `with sqlite3.connect()` сам коннект НЕ закрывает (только коммитит),
    # на Windows незакрытый файл потом нельзя удалить — закрываем явно.
    conn = sqlite3.connect(db_file)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS cards (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                fen           TEXT    NOT NULL,  -- позиция ДО твоего хода
                played_san    TEXT    NOT NULL,  -- SAN сыгранного (ошибочного) хода
                best_san      TEXT    NOT NULL,  -- лучший ход по движку
                best_line     TEXT    NOT NULL DEFAULT '',
                grade         TEXT    NOT NULL DEFAULT '',
                created_at    TEXT    NOT NULL,
                due_at        TEXT    NOT NULL,  -- дата очередного повторения
                interval_days INTEGER NOT NULL DEFAULT 0,
                ease          REAL    NOT NULL DEFAULT 2.5,
                reps          INTEGER NOT NULL DEFAULT 0,
                lapses        INTEGER NOT NULL DEFAULT 0,
                UNIQUE (fen, played_san, best_san)
            )
            """
        )
        # Журнал повторений: по нему week_report честно считает ответы за
        # неделю (у самих карточек дат прошлых ответов нет — только
        # текущие reps/lapses и due_at). Старые базы получат таблицу
        # при следующем init_db, а прошлые ответы без журнала не
        # выдумываем — их в журнале просто нет.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS review_log (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id      INTEGER NOT NULL,
                success      INTEGER NOT NULL,  -- 1 = нашёл лучший ход, 0 = нет
                reviewed_at  TEXT    NOT NULL   -- день повторения, YYYY-MM-DD
            )
            """
        )
        conn.commit()
    finally:
        conn.close()
    return db_file


# ----------------------------------------------------------------------
# Карточки
# ----------------------------------------------------------------------
def add_mistake(
    fen,
    played_san,
    best_san,
    best_line="",
    grade="",
    *,
    db_path=None,
    path=None,
    now=None,
) -> int:
    """Добавляет карточку ошибки и возвращает её id.

    Одна и та же тройка (fen, played_san, best_san) не дублируется:
    если такая карточка уже есть, база не меняется, а вернётся её id.
    Новая карточка сразу попадает на сегодня (due_at = сегодня).
    """
    if not fen or not played_san or not best_san:
        raise ValueError("Нужны fen, played_san и best_san — без них карточку не собрать.")
    today = _to_date(now)
    if isinstance(now, datetime):
        created_at = now.isoformat(timespec="seconds")
    else:
        created_at = datetime.now().isoformat(timespec="seconds")
    line = _format_best_line(best_line)

    conn = _connect(db_path, path)
    try:
        # INSERT OR IGNORE: UNIQUE(fen, played_san, best_san) отсекает дубли.
        conn.execute(
            """
            INSERT OR IGNORE INTO cards
                (fen, played_san, best_san, best_line, grade, created_at, due_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (fen, played_san, best_san, line, grade or "", created_at, today.isoformat()),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id FROM cards WHERE fen = ? AND played_san = ? AND best_san = ?",
            (fen, played_san, best_san),
        ).fetchone()
        return int(row["id"])
    finally:
        conn.close()


# Короткий синоним: карточка = ошибка, которую повторяем.
add_card = add_mistake


def get_card(card_id, db_path=None, path=None) -> Card | None:
    """Достаёт карточку по id (None, если такой нет)."""
    conn = _connect(db_path, path)
    try:
        row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        return _row_to_card(row) if row is not None else None
    finally:
        conn.close()


def due_cards(limit=10, now=None, db_path=None, path=None) -> list[Card]:
    """Карточки, чьё повторение наступило сегодня или раньше.

    Порядок: самые просроченные сверху. ``limit=None`` — без ограничения.
    """
    # due_cards(<дата>) тоже должен работать: дата вместо limit.
    if isinstance(limit, (date, datetime)) and now is None:
        now, limit = limit, 10
    today = _to_date(now)
    lim = -1 if limit is None else int(limit)  # LIMIT -1 в SQLite = без предела

    conn = _connect(db_path, path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM cards
            WHERE due_at <= ?
            ORDER BY due_at ASC, id ASC
            LIMIT ?
            """,
            (today.isoformat(), lim),
        ).fetchall()
        return [_row_to_card(r) for r in rows]
    finally:
        conn.close()


# ----------------------------------------------------------------------
# Интервальное повторение (бинарная адаптация SM-2)
# ----------------------------------------------------------------------
def _ease_after(ease: float, quality: int) -> float:
    """Новое значение EF по канонической формуле SM-2:

    EF' = EF + (0.1 - (5-q) * (0.08 + (5-q) * 0.02)), с полом 1.3.
    q=4 -> без изменений, q=2 -> -0.32, q=5 -> +0.1, q=0 -> -0.8.
    """
    delta = 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)
    return max(MIN_EASE, round(ease + delta, 2))


def record_result(card_id, success, now=None, db_path=None, path=None) -> Card | None:
    """Записывает итог повторения и двигает карточку по интервальной лестнице.

    Успех (q=4): reps += 1, интервал 1 -> 3 -> 7 дней (по ТЗ проекта),
    дальше I(n) = ceil(I(n-1) * ease) как в SM-2; ease не меняется.
    Провал (q=2): интервал 0 (снова сегодня — по ТЗ проекта; в каноне SM-2
    при q<3 счётчик повторов сбрасывается и интервал начинается с 1),
    reps сбрасывается, lapses += 1, ease пересчитывается по формуле SM-2
    (-0.32) с полом 1.3. Возвращает обновлённую карточку.
    """
    now, db_path, path = _coerce_now_and_path(now, db_path, path)
    today = _to_date(now)
    card = get_card(card_id, db_path=db_path, path=path)
    if card is None:
        raise ValueError(f"Карточки с id={card_id} в базе нет.")

    ease = float(card["ease"])
    if success:
        reps = int(card["reps"]) + 1
        lapses = int(card["lapses"])
        if reps <= len(_FIRST_INTERVALS):
            interval = _FIRST_INTERVALS[reps - 1]
        else:
            # дальше — канон SM-2: дробный интервал округляем вверх
            prev = int(card["interval_days"])
            interval = math.ceil(prev * ease) if prev > 0 else _FIRST_INTERVALS[-1]
        ease = _ease_after(ease, _SUCCESS_QUALITY)
    else:
        reps = 0
        lapses = int(card["lapses"]) + 1
        interval = 0  # снова сегодня (по ТЗ проекта, см. докстринг модуля)
        ease = _ease_after(ease, _FAILURE_QUALITY)

    due_at = today + timedelta(days=interval)
    conn = _connect(db_path, path)
    try:
        conn.execute(
            """
            UPDATE cards
            SET interval_days = ?, ease = ?, reps = ?, lapses = ?, due_at = ?
            WHERE id = ?
            """,
            (interval, ease, reps, lapses, due_at.isoformat(), card_id),
        )
        # Тот же ответ — в журнал для недельного отчёта (см. week_report).
        conn.execute(
            "INSERT INTO review_log (card_id, success, reviewed_at) VALUES (?, ?, ?)",
            (int(card_id), 1 if success else 0, today.isoformat()),
        )
        conn.commit()
    finally:
        conn.close()
    return get_card(card_id, db_path=db_path, path=path)


# ----------------------------------------------------------------------
# Статистика
# ----------------------------------------------------------------------
# Грейды, которые реально попадают в тренажёр из разбора (coach.py):
# дальше они нужны только для человекочитаемой строки «фокус».
_GRADE_RU_FOR_FOCUS = {
    "blunder": "зевок",
    "mistake": "ошибка",
    "miss": "упущенный шанс",
}
# При равенстве числа карточек фокус отдаём более тяжёлому грейду:
# зевок важнее ошибки, ошибка — упущенного шанса.
_GRADE_PRIORITY = {"blunder": 3, "mistake": 2, "miss": 1}
# Английские имена фигур — машинные ключи by_piece/focus_piece;
# русские — только для строки «фокус» (творительный падеж: «ход конём»).
_PIECE_RU_INSTRUMENTAL = {
    "king": "королём",
    "pawn": "пешкой",
    "knight": "конём",
    "bishop": "слоном",
    "rook": "ладьёй",
    "queen": "ферзём",
}
# Значения chess.PieceType в python-chess: PAWN=1, KNIGHT=2, BISHOP=3,
# ROOK=4, QUEEN=5, KING=6.
_PIECE_EN_BY_CHESS_TYPE = {
    1: "pawn", 2: "knight", 3: "bishop", 4: "rook", 5: "queen", 6: "king",
}
_PIECE_EN_BY_SAN_LETTER = {
    "K": "king", "Q": "queen", "R": "rook", "B": "bishop", "N": "knight",
}


def _piece_from_san_hint(san) -> str | None:
    """Фигура по первой букве SAN — запасной путь без позиции fen.

    По нотации SAN ход пешки начинается с буквы файла (a-h, в т.ч. взятие
    ``exd5``, превращение ``e8=Q``), фигура — с K/Q/R/B/N, рокировка —
    с O-O. Это не гадание, а сама нотация; если первая буква ни во что
    не укладывается, честно возвращаем None.
    """
    text = (san or "").strip()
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
    """Тип фигуры лучшего хода в позиции fen (английское имя или None).

    «Задействованная фигура» здесь — фигура, которой надо было сыграть
    лучший ход: именно её и учимся находить на повторении. Сначала
    пробуем честно через позицию: python-chess парсит SAN в fen и смотрит
    фигуру на клетке ``from_square``. Если SAN не парсится (битый ход,
    синтетика из тестов) — откатываемся к _piece_from_san_hint.
    """
    try:
        import chess

        board = chess.Board(fen)
        move = board.parse_san(best_san)
        piece_type = board.piece_type_at(move.from_square)
        if piece_type is not None:
            return _PIECE_EN_BY_CHESS_TYPE.get(int(piece_type))
    except Exception:
        pass
    return _piece_from_san_hint(best_san)


def stats(db_path=None, path=None, now=None) -> dict:
    """Сводка по базе: сколько всего карточек и сколько на сегодня.

    Старые ключи (на них завязаны тесты и CLI, не убирать):
    ``total`` (и алиас ``count``) — всего карточек;
    ``due_today`` (и алиас ``due``) — карточек к повторению сегодня или раньше
    (просроченные сюда входят: срок <= сегодня).

    Новые ключи:
    ``by_grade`` — число карточек по грейдам (blunder/mistake/miss всегда
    присутствуют, прочие встреченные грейды добавляются; пустой грейд не
    считается); ``by_piece`` — по фигуре лучшего хода (см. _best_piece_en);
    ``due_this_week`` (алиас ``due_week``) — срок <= сегодня + 7 дней,
    включая просроченные и сегодняшние; ``avg_ease`` (алиас
    ``average_ease``) — средняя лёгкость ease, округлённая до 2 знаков,
    или None на пустой базе; ``next_due`` (алиас ``next_due_date``) —
    ближайшая будущая дата повторения (due_at > сегодня) ISO-строкой
    или None; ``focus`` — готовая одна строка для пользователя или None;
    ``focus_grade``/``focus_grade_count`` и ``focus_piece``/
    ``focus_piece_count`` — самая частая категория и фигура в ней
    (при равенстве грейдов приоритет у более тяжёлого грейда, фигур —
    по алфавиту английского имени, чтобы результат был детерминированным).
    """
    # stats(<дата>) / stats(<путь>) третьим... разбираем частые варианты.
    if isinstance(db_path, (date, datetime)) and now is None:
        now, db_path = db_path, None
    elif _is_date_string(db_path) and path is None and now is None:
        now, db_path = db_path, None
    today = _to_date(now)

    conn = _connect(db_path, path)
    try:
        total = conn.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
        due = conn.execute(
            "SELECT COUNT(*) FROM cards WHERE due_at <= ?", (today.isoformat(),)
        ).fetchone()[0]
        due_week = conn.execute(
            "SELECT COUNT(*) FROM cards WHERE due_at <= ?",
            ((today + timedelta(days=7)).isoformat(),),
        ).fetchone()[0]
        avg_ease_raw = conn.execute("SELECT AVG(ease) FROM cards").fetchone()[0]
        next_due_raw = conn.execute(
            "SELECT MIN(due_at) FROM cards WHERE due_at > ?", (today.isoformat(),)
        ).fetchone()[0]
        # База локальная и маленькая: одним запросом тянем всё нужное для
        # грейдов и фигур, вместо двух отдельных агрегатов.
        rows = conn.execute(
            "SELECT grade, fen, best_san FROM cards ORDER BY id ASC"
        ).fetchall()
    finally:
        conn.close()

    by_grade: dict[str, int] = {"blunder": 0, "mistake": 0, "miss": 0}
    graded_total = 0  # карточек с непустым грейдом — честный знаменатель
    by_piece: dict[str, int] = {
        "king": 0, "pawn": 0, "knight": 0, "bishop": 0, "rook": 0, "queen": 0,
    }
    for row in rows:
        grade = (row["grade"] or "").strip().lower()
        if grade:
            by_grade[grade] = by_grade.get(grade, 0) + 1
            graded_total += 1
        piece = _best_piece_en(row["fen"], row["best_san"])
        if piece is not None:
            by_piece[piece] = by_piece.get(piece, 0) + 1

    # Фокус по грейду: больше карточек, при равенстве — тяжелее грейд.
    focus_grade = None
    focus_grade_count = 0
    grade_candidates = [(g, c) for g, c in by_grade.items() if c > 0]
    if grade_candidates:
        focus_grade, focus_grade_count = sorted(
            grade_candidates,
            key=lambda item: (-item[1], -_GRADE_PRIORITY.get(item[0], 0), item[0]),
        )[0]

    # Фокус по фигуре лучшего хода: больше карточек, при равенстве — имя.
    focus_piece = None
    focus_piece_count = 0
    piece_candidates = [(p, c) for p, c in by_piece.items() if c > 0]
    if piece_candidates:
        focus_piece, focus_piece_count = sorted(
            piece_candidates, key=lambda item: (-item[1], item[0])
        )[0]

    # Одна строка для пользователя; чего не знаем — того в строку не кладём.
    focus_parts = []
    if focus_grade is not None:
        grade_ru = _GRADE_RU_FOR_FOCUS.get(focus_grade, focus_grade)
        focus_parts.append(
            f"грейд {focus_grade} ({grade_ru}) — {focus_grade_count} из {graded_total}"
        )
    if focus_piece is not None:
        piece_ru = _PIECE_RU_INSTRUMENTAL.get(focus_piece, focus_piece)
        focus_parts.append(
            f"лучший ход — ход {piece_ru} ({focus_piece} ×{focus_piece_count})"
        )
    focus = f"Фокус: {'; '.join(focus_parts)}." if focus_parts else None

    avg_ease = None if avg_ease_raw is None else round(float(avg_ease_raw), 2)
    next_due = str(next_due_raw) if next_due_raw else None
    return {
        "total": int(total),
        "count": int(total),
        "due_today": int(due),
        "due": int(due),
        "by_grade": by_grade,
        "by_piece": by_piece,
        "due_this_week": int(due_week),
        "due_week": int(due_week),
        "avg_ease": avg_ease,
        "average_ease": avg_ease,
        "next_due": next_due,
        "next_due_date": next_due,
        "focus": focus,
        "focus_grade": focus_grade,
        "focus_grade_count": int(focus_grade_count),
        "focus_piece": focus_piece,
        "focus_piece_count": int(focus_piece_count),
    }


# ----------------------------------------------------------------------
# Дневной план и недельный отчёт
# ----------------------------------------------------------------------
def _is_new_card(card, reviewed_ids) -> bool:
    """True, если карточку ещё ни разу не повторяли.

    Провал сбрасывает ``reps`` в 0, поэтому одного ``reps`` мало:
    смотрели также ``lapses`` и журнал ``review_log`` (если карточка
    попадала в журнал, она уже не новая, даже если счётчики сброса).
    """
    return (
        int(card.get("reps") or 0) == 0
        and int(card.get("lapses") or 0) == 0
        and int(card["id"]) not in reviewed_ids
    )


def daily_plan(db_path=None, limit=8, new_limit=3, now=None, path=None) -> dict:
    """План на сегодня: просроченные повторения, потом немного новых.

    Идея дневных лимитов — как у Anki (раздельные нормы новых карточек
    и повторений на день; при очереди просроченных новые откладывают,
    см. https://docs.ankiweb.net/deck-options.html ): сначала уже
    знакомые карточки со сроком <= сегодня по возрастанию ``due_at``,
    следом — ещё не повторявшиеся (``is_new``), и то и другое в пределах
    общего ``limit``, а новых — не больше ``new_limit``. Карточки со
    сроком в будущем в план не попадают, даже новые.

    Возвращает dict: ``cards`` — выбранные карточки (Card, у каждой
    добавлен ключ ``is_new``); ``new_count`` / ``due_count`` — сколько
    из выбранных новых и сколько повторных (просроченных сегодня);
    ``due_total`` / ``new_total`` — сколько таких карточек есть в базе
    на сегодня до применения лимитов; ``estimate_minutes`` — грубая
    оценка 0.5 мин на карточку; ``next_due`` — ближайшая будущая дата
    (``due_at`` > сегодня) ISO-строкой или None (нужна в первую очередь,
    когда план пуст); ``today``, ``limit``, ``new_limit`` — для подписи
    в CLI. ``limit=None`` / ``new_limit=None`` — без ограничения.
    """
    # daily_plan(<дата>) тоже должен работать, как у остальных функций.
    if isinstance(db_path, (date, datetime)) and now is None:
        now, db_path = db_path, None
    elif _is_date_string(db_path) and now is None and path is None:
        now, db_path = db_path, None
    today = _to_date(now)
    try:
        limit_norm = None if limit is None else max(0, int(limit))
    except (TypeError, ValueError):
        limit_norm = 8
    try:
        new_limit_norm = None if new_limit is None else max(0, int(new_limit))
    except (TypeError, ValueError):
        new_limit_norm = 3

    conn = _connect(db_path, path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM cards
            WHERE due_at <= ?
            ORDER BY due_at ASC, id ASC
            """,
            (today.isoformat(),),
        ).fetchall()
        try:
            reviewed_rows = conn.execute(
                "SELECT DISTINCT card_id FROM review_log"
            ).fetchall()
            reviewed_ids = {int(r[0]) for r in reviewed_rows}
        except sqlite3.Error:
            reviewed_ids = set()
        next_due_raw = conn.execute(
            "SELECT MIN(due_at) FROM cards WHERE due_at > ?", (today.isoformat(),)
        ).fetchone()[0]
    finally:
        conn.close()

    due_cards_today: list[Card] = []
    new_cards_today: list[Card] = []
    for row in rows:
        card = _row_to_card(row)
        is_new = _is_new_card(card, reviewed_ids)
        card["is_new"] = is_new
        if is_new:
            new_cards_today.append(card)
        else:
            due_cards_today.append(card)

    # Сначала просроченные повторения, потом новые в остаток лимита.
    selected_due = due_cards_today if limit_norm is None else due_cards_today[:limit_norm]
    remaining = None if limit_norm is None else limit_norm - len(selected_due)
    if remaining is None:
        new_room = len(new_cards_today) if new_limit_norm is None else new_limit_norm
    else:
        if remaining <= 0:
            new_room = 0
        elif new_limit_norm is None:
            new_room = remaining
        else:
            new_room = min(remaining, new_limit_norm)
    selected_new = new_cards_today[:new_room]
    cards = selected_due + selected_new

    return {
        "cards": cards,
        "new_count": int(len(selected_new)),
        "due_count": int(len(selected_due)),
        "count": int(len(cards)),
        "total": int(len(cards)),
        "due_total": int(len(due_cards_today)),
        "new_total": int(len(new_cards_today)),
        "estimate_minutes": round(0.5 * len(cards), 1),
        "next_due": str(next_due_raw) if next_due_raw else None,
        "today": today.isoformat(),
        "limit": limit_norm,
        "new_limit": new_limit_norm,
    }


def week_report(db_path=None, now=None, path=None) -> dict:
    """Отчёт за последние 7 дней включая сегодня (окно: сегодня-6..сегодня).

    Повторения и точность считаются по журналу ``review_log``, который
    пишет ``record_result``: честно за неделю видны только ответы после
    появления журнала, старые ответы без журнала не придумываем.
    Новые карточки — по ``created_at`` (как ``last7`` в profile.snapshot).

    Возвращает dict: ``reviews`` (алиасы ``repeated``/``total_reviews``/
    ``reviewed``) — всего ответов за неделю; ``correct`` /``wrong``
    (алиас ``incorrect``); ``accuracy`` (алиас ``accuracy_percent``) —
    процент верных 0..100 с точностью до 0.1 или None, если ответов не
    было; ``new_cards`` (алиас ``new_count``); ``trend`` — список
    ``(YYYY-MM-DD, число повторений)`` за 7 дней, дни без ответов
    включаются с нулём; ``created_trend`` — последние 7 дней тренда
    ``profile.snapshot`` (созданные карточки по дням);
    ``top_weakness`` — из ``profile.snapshot`` или None на пустой базе;
    ``start``/``end`` (алиасы ``period_start``/``period_end``).
    ``profile`` импортируется лениво: profile сам импортирует drill,
    верхний импорт дал бы цикл.
    """
    # week_report(<дата>) / week_report(<путь>, <дата>) — как в stats().
    if isinstance(db_path, (date, datetime)) and now is None:
        now, db_path = db_path, None
    elif _is_date_string(db_path) and now is None and path is None:
        now, db_path = db_path, None
    today = _to_date(now)
    start = today - timedelta(days=6)

    conn = _connect(db_path, path)
    try:
        # Таблица журнала может отсутствовать только в базе, созданной
        # в обход init_db: тогда честно считаем, что ответов не было.
        has_log = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = ? AND name = ?",
            ("table", "review_log"),
        ).fetchone() is not None
        reviews = correct = wrong = 0
        trend_counts: dict[str, int] = {}
        if has_log:
            reviews = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_log "
                    "WHERE reviewed_at BETWEEN ? AND ?",
                    (start.isoformat(), today.isoformat()),
                ).fetchone()[0]
            )
            correct = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_log "
                    "WHERE reviewed_at BETWEEN ? AND ? AND success = 1",
                    (start.isoformat(), today.isoformat()),
                ).fetchone()[0]
            )
            wrong = int(
                conn.execute(
                    "SELECT COUNT(*) FROM review_log "
                    "WHERE reviewed_at BETWEEN ? AND ? AND success = 0",
                    (start.isoformat(), today.isoformat()),
                ).fetchone()[0]
            )
            for row in conn.execute(
                "SELECT reviewed_at, COUNT(*) FROM review_log "
                "WHERE reviewed_at BETWEEN ? AND ? GROUP BY reviewed_at",
                (start.isoformat(), today.isoformat()),
            ).fetchall():
                trend_counts[str(row[0])[:10]] = int(row[1])
        new_cards = int(
            conn.execute(
                "SELECT COUNT(*) FROM cards "
                "WHERE substr(created_at, 1, 10) BETWEEN ? AND ?",
                (start.isoformat(), today.isoformat()),
            ).fetchone()[0]
        )
        created_counts = {
            str(r[0])[:10]: int(r[1])
            for r in conn.execute(
                "SELECT substr(created_at, 1, 10), COUNT(*) FROM cards "
                "WHERE substr(created_at, 1, 10) BETWEEN ? AND ? "
                "GROUP BY substr(created_at, 1, 10)",
                (start.isoformat(), today.isoformat()),
            ).fetchall()
        }
    finally:
        conn.close()

    trend = []
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        trend.append((day.isoformat(), int(trend_counts.get(day.isoformat(), 0))))

    # Топ-слабость и тренд созданных карточек — из профиля, лениво и в
    # try/except: отчёт не должен падать из-за профиля на битой базе.
    resolved = _resolve_db_path(db_path, path)
    top_weakness = None
    created_trend = []
    try:
        from .profile import snapshot as _profile_snapshot

        try:
            snap = _profile_snapshot(db_path=resolved, now=today)
        except TypeError:
            snap = _profile_snapshot(resolved, today)
        top_weakness = snap.get("top_weakness")
        snap_trend = snap.get("trend") or []
        created_trend = [
            (str(d)[:10], int(c)) for d, c in snap_trend[-7:]
        ]
    except Exception:
        created_trend = []
    if len(created_trend) != 7:
        # Запасной путь без профиля: те же 7 дней по created_at.
        created_trend = [
            (
                (today - timedelta(days=offset)).isoformat(),
                int(created_counts.get((today - timedelta(days=offset)).isoformat(), 0)),
            )
            for offset in range(6, -1, -1)
        ]

    accuracy = round(100.0 * correct / reviews, 1) if reviews else None
    return {
        "reviews": int(reviews),
        "repeated": int(reviews),
        "total_reviews": int(reviews),
        "reviewed": int(reviews),
        "correct": int(correct),
        "wrong": int(wrong),
        "incorrect": int(wrong),
        "accuracy": accuracy,
        "accuracy_percent": accuracy,
        "new_cards": int(new_cards),
        "new_count": int(new_cards),
        "trend": trend,
        "created_trend": created_trend,
        "top_weakness": top_weakness,
        "start": start.isoformat(),
        "period_start": start.isoformat(),
        "end": today.isoformat(),
        "period_end": today.isoformat(),
    }
