"""Микро-уроки по мотивам из своих же ошибок, без движка и сети.

Модуль берёт карточки тренажёра (``coach/drill.py``), честно определяет
мотив лучшего хода детерминированными детекторами из ``coach/facts.py``
(вилка, связка, рентген, последняя горизонталь, открытое нападение,
висячая фигура) и собирает из них карточки-уроки: позицию, лучший и
сыгранный ходы хранятся как есть, а ``prompt`` описывает механизм мотива
по фактам после лучшего хода, ``hint`` — наводка уровня 1 без самого хода.

Категории мотивов здесь — стандартная шахматная тактическая таксономия
(как её показывают и разборы на Lichess/Chess.com в обобщённом виде:
тактика через мотивы), а не фазы партии. Фаза (opening/middlegame/endgame)
— отдельное измерение Lichess Insights; её считает ``coach/profile.py``
через ``facts.phase``, в уроки она не примешивается, чтобы карточка урока
осталась про один приём.

Про FSRS/SM-2: уроки только сортируют карточки (сначала тяжёлые грейды),
расписание повторений не трогают — оно живёт в ``coach/drill.py`` (SM-2).
Чистая кривая забывания FSRS лежит в ``coach/profile.py``
(``retrievability``); подставлять её сюда вместо сортировки по грейду было
бы нечестно без истории повторений и подобранных параметров.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import chess

from . import facts as F
from .drill import DEFAULT_DB_PATH

__all__ = ["detect_motif", "build", "summary"]

# Порядок приоритетов при совпадении нескольких мотивов за один ход.
_MOTIF_PRIORITY = [
    "вилка",
    "связка",
    "рентген",
    "последняя горизонталь",
    "открытое нападение",
    "висячая фигура",
]

# Английские и служебные синонимы -> русские названия мотивов этого модуля.
_MOTIF_ALIASES = {
    "fork": "вилка",
    "forks": "вилка",
    "pin": "связка",
    "pinned": "связка",
    "xray": "рентген",
    "back rank": "последняя горизонталь",
    "back_rank": "последняя горизонталь",
    "backrank": "последняя горизонталь",
    "last rank": "последняя горизонталь",
    "discovered": "открытое нападение",
    "discovered attack": "открытое нападение",
    "discovered_attack": "открытое нападение",
    "hanging": "висячая фигура",
    "hanging piece": "висячая фигура",
    "loose": "висячая фигура",
    "loose piece": "висячая фигура",
}

_TITLES = {
    "вилка": "Урок: вилка — двойной удар",
    "связка": "Урок: связка — фигура не может уйти",
    "рентген": "Урок: рентген — удар сквозь фигуру",
    "последняя горизонталь": "Урок: последняя горизонталь — мат по краю",
    "открытое нападение": "Урок: открытое нападение — ход открывает линию",
    "висячая фигура": "Урок: висячая фигура — фигура без защиты",
}

_HINTS = {
    "вилка": "Подсказка: ищи ход, который бьёт сразу две ценные фигуры соперника.",
    "связка": "Подсказка: ищи ход, после которого фигура соперника не сможет уйти с линии.",
    "рентген": "Подсказка: посмотри сквозь фигуры на одной линии — удар может идти через них.",
    "последняя горизонталь": "Подсказка: проверь последнюю горизонталь соперника — королю может некуда уходить.",
    "открытое нападение": "Подсказка: ход нужен не той фигуре, что бьёт, а той, что уводит фигуру с линии.",
    "висячая фигура": "Подсказка: есть фигура без достаточной защиты — её можно забрать, а свою такую фигуру придётся спасать.",
}

# Тяжесть грейда для сортировки: сначала зевки, потом ошибки и так далее.
_GRADE_PRIORITY = {
    "blunder": 4,
    "mistake": 3,
    "miss": 2,
    "inaccuracy": 1,
}

_UCI_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$")


def _normalize_motif(motif) -> str | None:
    """Приводит мотив (русский или английский) к каноническому русскому."""
    if motif is None:
        return None
    text = str(motif).strip().lower()
    if not text:
        return None
    if text in _MOTIF_PRIORITY:
        return text
    if text in _MOTIF_ALIASES:
        return _MOTIF_ALIASES[text]
    squashed = text.replace("_", " ").replace("-", " ")
    squashed = re.sub(r"\s+", " ", squashed).strip()
    if squashed in _MOTIF_ALIASES:
        return _MOTIF_ALIASES[squashed]
    if squashed in _MOTIF_PRIORITY:
        return squashed
    return None


def _coerce_board(board) -> chess.Board | None:
    """Приводит вход к доске; кривой FEN и прочий мусор превращает в None."""
    try:
        if isinstance(board, chess.Board):
            return board.copy()
        if isinstance(board, str):
            text = board.strip()
            if not text:
                return None
            return chess.Board(text)
        fen = getattr(board, "fen", None)
        if callable(fen):
            return chess.Board(fen())
    except Exception:
        return None
    return None


def _coerce_move(board: chess.Board, best_move) -> chess.Move | None:
    """Приводит лучший ход (Move, SAN или UCI) к легальному ходу или None."""
    if best_move is None:
        return None
    move = None
    try:
        if isinstance(best_move, chess.Move):
            move = best_move
        elif isinstance(best_move, str):
            text = best_move.strip()
            if not text:
                return None
            try:
                move = board.parse_san(text)
            except Exception:
                if _UCI_RE.match(text.lower()):
                    candidate = chess.Move.from_uci(text.lower())
                    if candidate in board.legal_moves:
                        move = candidate
                if move is None:
                    return None
        else:
            uci = getattr(best_move, "uci", None)
            if callable(uci):
                candidate = chess.Move.from_uci(uci())
                if candidate in board.legal_moves:
                    move = candidate
            if move is None:
                return None
    except Exception:
        return None
    try:
        if move not in board.legal_moves:
            return None
    except Exception:
        return None
    return move


def _xray_key(entry: dict):
    return (entry.get("attacker"), entry.get("through"), entry.get("target"))


def _detect_details(board: chess.Board, move: chess.Move):
    """(мотив, детали) лучшего хода; детали нужны только для текста урока."""
    mover = board.turn
    defender = not mover
    after = board.copy()
    after.push(move)

    # Вилка: фигура после хода бьёт две и более ценные фигуры соперника.
    targets = F.fork_targets(after, mover, move.to_square)
    if targets:
        return "вилка", {"targets": targets}

    # Связка: новая связка после хода или взятие уже связанной фигуры.
    pins = F.new_pins(board, after, defender)
    if pins:
        return "связка", {"pins": pins, "captured_pinned": False}
    if board.is_capture(move):
        victim = board.piece_at(move.to_square)
        if (
            victim is not None
            and victim.color == defender
            and board.is_pinned(defender, move.to_square)
        ):
            label = (
                f"{F.PIECE_RU[victim.piece_type]} "
                f"{chess.square_name(move.to_square)}"
            )
            return "связка", {"pins": [label], "captured_pinned": True}

    # Рентген: новая линия «сквозь» фигуру после хода.
    before_xray = {_xray_key(e) for e in F.xray_attacks(board, defender)}
    new_xray = [
        e for e in F.xray_attacks(after, defender)
        if _xray_key(e) not in before_xray
    ]
    if new_xray:
        return "рентген", {"xray": new_xray[0]}

    # Последняя горизонталь: слабость появилась или ход по ней бьёт шахом.
    weak_before = F.back_rank_weakness(board, defender).get("weak", False)
    weak_after = F.back_rank_weakness(after, defender).get("weak", False)
    if weak_after and (not weak_before or after.is_check()):
        return "последняя горизонталь", {"check": after.is_check()}

    # Открытое нападение: ход увёл фигуру и открыл линию другой фигуре.
    discovered = F.discovered_attack(board, after, mover)
    if discovered:
        return "открытое нападение", {"discovered": discovered[0]}

    # Висячая фигура: спасаем свою фигуру, уже стоящую под ударом.
    from_name = chess.square_name(move.from_square)
    rescued = [
        t for t in F.threats_against(board, mover)
        if t.get("square") == from_name
    ]
    if rescued:
        return "висячая фигура", {"rescued": rescued[0]}

    # Висячая фигура: забираем фигуру, которая уже висела до хода.
    if board.is_capture(move):
        victim = board.piece_at(move.to_square)
        if victim is not None and victim.color == defender:
            to_name = chess.square_name(move.to_square)
            captured = [
                t for t in F.threats_against(board, defender)
                if t.get("square") == to_name
            ]
            if captured:
                entry = dict(captured[0])
                entry.setdefault(
                    "piece_acc", F.PIECE_ACC.get(victim.piece_type, "фигуру")
                )
                return "висячая фигура", {"captured": entry}

    # Висячая фигура: ход создал новую угрозу с выигрышем материала.
    if not after.is_game_over():
        before_squares = {
            t.get("square") for t in F.threats_against(board, defender)
        }
        new_threats = [
            t for t in F.threats_against(after, defender)
            if t.get("square") not in before_squares
        ]
        if new_threats:
            return "висячая фигура", {"threat": new_threats[0]}

    return None, {}


def detect_motif(board, best_move) -> str | None:
    """Определяет мотив лучшего хода без движка, только детекторами фактов.

    ``board`` — позиция ДО хода (``chess.Board`` или FEN-строка),
    ``best_move`` — ход (``chess.Move``, SAN или UCI). Возвращает один из
    мотивов: «вилка», «связка», «рентген», «последняя горизонталь»,
    «открытое нападение», «висячая фигура» — или None, если мотив честно
    не нашёлся либо вход битый. Ни на кривом FEN, ни на битой нотации
    функция не падает.
    """
    board_obj = _coerce_board(board)
    if board_obj is None:
        return None
    move = _coerce_move(board_obj, best_move)
    if move is None:
        return None
    try:
        motif, _details = _detect_details(board_obj, move)
    except Exception:
        return None
    return motif


def _read_rows(db_path=None) -> list[dict]:
    """Только чтение: строки таблицы cards или пустой список без исключений.

    Отсутствующий файл не создаём (URI ``mode=ro``), отсутствующую таблицу
    и битую базу считаем пустой базой.
    """
    chosen = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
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


def _grade_priority(grade) -> int:
    return _GRADE_PRIORITY.get(str(grade or "").strip().lower(), 0)


def _prompt_for(motif: str, details: dict) -> str:
    """Текст задания по деталям мотива; самого лучшего хода в SAN тут нет."""
    if motif == "вилка":
        targets = details.get("targets") or []
        if targets:
            return (
                "Найди лучший ход: после него твоя фигура будет бить "
                + " и ".join(targets)
                + "."
            )
    elif motif == "связка":
        pins = details.get("pins") or []
        if pins:
            if details.get("captured_pinned"):
                return (
                    "Найди лучший ход: фигура соперника уже связана — "
                    f"{pins[0]} не может свободно уйти, ударь по ней."
                )
            return f"Найди лучший ход: после него появится связка — {pins[0]}."
    elif motif == "рентген":
        entry = details.get("xray") or {}
        if entry.get("attacker") and entry.get("target"):
            return (
                "Найди лучший ход: "
                f"{entry['attacker']} смотрит сквозь {entry.get('through', 'фигуру')} "
                f"на {entry['target']}."
            )
    elif motif == "последняя горизонталь":
        if details.get("check"):
            return (
                "Найди лучший ход: ударь по последней горизонтали с шахом — "
                "король соперника заперт своими фигурами и не может уйти."
            )
        return (
            "Найди лучший ход: используй слабость последней горизонтали — "
            "король соперника заперт своими фигурами и не может уйти."
        )
    elif motif == "открытое нападение":
        entry = details.get("discovered") or {}
        if entry.get("piece") and entry.get("targets"):
            return (
                "Найди лучший ход: этот ход открывает линию "
                f"({entry['piece']}: {' и '.join(entry['targets'])})."
            )
    elif motif == "висячая фигура":
        if details.get("rescued"):
            entry = details["rescued"]
            return (
                "Найди лучший ход: сначала спаси свою фигуру на "
                f"{entry.get('square', '?')} — она уже под ударом."
            )
        if details.get("captured"):
            entry = details["captured"]
            return (
                "Найди лучший ход: забери висячую фигуру на "
                f"{entry.get('square', '?')} — {entry.get('piece_acc', 'её')} "
                "никто нормально не защищает."
            )
        if details.get("threat"):
            entry = details["threat"]
            return (
                "Найди лучший ход: после него под ударом окажется "
                f"{entry.get('piece_acc', 'фигура')} на {entry.get('square', '?')}."
            )
    # Запасной путь: мотив известен, деталей для конкретики нет.
    return f"Найди лучший ход: посмотри на мотив «{motif}» в этой позиции."


def build(db_path=None, motif=None, limit=5) -> list[dict]:
    """Собирает карточки уроков из базы тренажёра.

    ``motif=None`` — все распознанные мотивы; иначе только указанный мотив
    (по-русски или английским синонимом). Дедуп — по ``fen + best_san``.
    Порядок детерминированный: сначала карточки с тяжёлыми грейдами
    (blunder, mistake, miss, inaccuracy), внутри одного грейда — по fen,
    лучшему и сыгранному ходам. ``limit=None`` — без ограничения,
    ``limit <= 0`` — пустой список. Отсутствующая или пустая база даёт
    пустой список, битые FEN читаются молча (карточка пропускается).

    Каждая карточка — ровно dict с ключами ``fen``, ``best_san``,
    ``played_san``, ``motif``, ``title``, ``prompt``, ``hint``; ни в prompt,
    ни в hint самого хода в нотации SAN нет.
    """
    if limit is not None:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 5
        if limit <= 0:
            return []
    wanted = _normalize_motif(motif) if motif is not None else None
    if motif is not None and wanted is None:
        return []

    candidates = []
    for row in _read_rows(db_path):
        fen = str(row.get("fen") or "")
        best_san = str(row.get("best_san") or "")
        board = _coerce_board(fen)
        if board is None:
            continue
        move = _coerce_move(board, best_san)
        if move is None:
            continue
        try:
            detected, details = _detect_details(board, move)
        except Exception:
            continue
        if detected is None:
            continue
        if wanted is not None and detected != wanted:
            continue
        candidates.append(
            {
                "grade_priority": _grade_priority(row.get("grade")),
                "fen": fen,
                "best_san": best_san,
                "played_san": str(row.get("played_san") or ""),
                "motif": detected,
                "details": details,
            }
        )

    # Детерминированная сортировка до дедупа: представитель пары
    # fen+best_san не зависит от порядка вставки в базу.
    candidates.sort(
        key=lambda c: (
            -c["grade_priority"],
            c["fen"],
            c["best_san"],
            c["played_san"],
            c["motif"],
        )
    )

    seen = set()
    cards = []
    for cand in candidates:
        key = (cand["fen"], cand["best_san"])
        if key in seen:
            continue
        seen.add(key)
        cards.append(
            {
                "fen": cand["fen"],
                "best_san": cand["best_san"],
                "played_san": cand["played_san"],
                "motif": cand["motif"],
                "title": _TITLES.get(cand["motif"], f"Урок: {cand['motif']}"),
                "prompt": _prompt_for(cand["motif"], cand["details"]),
                "hint": _HINTS.get(
                    cand["motif"],
                    "Подсказка: посмотри на фигуры соперника на одной линии.",
                ),
            }
        )
        if limit is not None and len(cards) >= limit:
            break
    return cards


def _plural_positions(count: int) -> str:
    """Форма слова «позиция» под число: 1 позиция, 3 позиции, 5 позиций."""
    if 11 <= count % 100 <= 14:
        return "позиций"
    last = count % 10
    if last == 1:
        return "позиция"
    if 2 <= last <= 4:
        return "позиции"
    return "позиций"


def summary(cards) -> str:
    """Одна строка про урок: «Урок: вилка (3 позиции)».

    Для однородных карточек — ровно такой формат. Для смешанного набора
    называем доминирующий мотив (при равенстве — по приоритету мотивов
    модуля) и общее число: «Урок: вилка (2 позиции), всего 3 позиции».
    Пустой набор даёт «Урок: нет позиций».
    """
    card_list = list(cards) if cards is not None else []
    motifs = []
    for card in card_list:
        motif = card.get("motif") if isinstance(card, dict) else getattr(
            card, "motif", None
        )
        normalized = _normalize_motif(motif)
        if normalized is not None:
            motifs.append(normalized)
    if not motifs:
        return "Урок: нет позиций"

    counts: dict[str, int] = {}
    for motif in motifs:
        counts[motif] = counts.get(motif, 0) + 1

    dominant = sorted(
        counts.items(),
        key=lambda item: (-item[1], _MOTIF_PRIORITY.index(item[0])),
    )[0][0]
    dominant_count = counts[dominant]
    if len(counts) == 1:
        return (
            f"Урок: {dominant} "
            f"({dominant_count} {_plural_positions(dominant_count)})"
        )
    total = len(motifs)
    return (
        f"Урок: {dominant} ({dominant_count} {_plural_positions(dominant_count)}), "
        f"всего {total} {_plural_positions(total)}"
    )
