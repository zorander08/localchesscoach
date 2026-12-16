"""Шаблонный тренер: текст из фактов без участия LLM.

Это fallback (LLM недоступна / соврала) и одновременно эталон стиля,
которому мы просим модель следовать.
"""
from __future__ import annotations

import hashlib
import re

from .winpct import GOOD, GRADE_RU


def _line_str(refutation: dict) -> str:
    """Линия опровержения с пометками, чей это ход: соперник / ты."""
    parts = []
    for i, item in enumerate((refutation or {}).get("line", [])[:3]):
        san = item.get("san", "")
        if not san or san == "#":
            continue
        who = "ты" if i % 2 == 1 else "соперник"
        s = f"{who}: {san}"
        if item.get("tags"):
            s += " (" + ", ".join(item["tags"]) + ")"
        parts.append(s)
    return ", ".join(parts)


# ------------------------------------------------------- антиповтор -----
_SAN_TOKEN_RE = re.compile(
    r"\b(?:O-O(?:-O)?|[KQRBN][a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?"
    r"|[a-h]x[a-h][1-8](?:=[QRBN])?[+#]?)\b"
)


def opener_of(text: str) -> str:
    """Ключ зачина для антиповтора: SAN и цифры заменены заглушками.

    Кто посчитает зачины одинаковыми: «Qh5 — зевок: ...» и «Nf3 — зевок: ...»
    (ключ «— зевок») повторяют один приём, а «После Qh5 ...» — другой.
    """
    if not text:
        return ""
    first = text.strip().split(".", 1)[0]
    head = first.split(":", 1)[0] if ":" in first else first
    head = _SAN_TOKEN_RE.sub("{san}", head)
    head = re.sub(r"\d+(?:[.,]\d+)?", "#", head)
    head = re.sub(r"\s+", " ", head).strip(" —-–").lower()
    return head


def _hash_index(text: str, size: int) -> int:
    if size <= 0:
        return 0
    digest = hashlib.sha256((text or "").encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % size


def _facts_seed_text(facts: dict) -> str:
    """Детерминированный seed из фактов, когда явный seed не передали."""
    played = (facts or {}).get("played") or {}
    tac = (facts or {}).get("tactics") or {}
    loose_sq = ",".join(
        str(x.get("square", ""))
        for x in (tac.get("loose_after") or [])
        if isinstance(x, dict)
    )
    parts = [
        str(played.get("san", "")),
        str(played.get("grade", "")),
        str(played.get("winpct_before", "")),
        str(played.get("winpct_after", "")),
        str((facts or {}).get("move_number", "")),
        loose_sq,
        str(((facts or {}).get("best") or {}).get("san", "")),
    ]
    return "|".join(parts)


def _seed_text(facts: dict, seed, salt: str = "") -> str:
    base = str(seed) if seed is not None else _facts_seed_text(facts or {})
    return f"{base}|{salt}" if salt else base


def _pick_variant(pool: list[str], seed_text: str, recent=None) -> str:
    """Выбор варианта пула по seed; зачин из `recent` пропускается.

    Если все варианты уже были среди последних зачинов, берётся самый
    давний из них — так пул начинает круг заново, а не зацикливается.
    Никакого random: один seed — один результат.
    """
    if not pool:
        return ""
    recent_list = list(recent or [])
    keys = [opener_of(x) for x in pool]
    start = _hash_index(seed_text, len(pool))
    for offset in range(len(pool)):
        idx = (start + offset) % len(pool)
        if keys[idx] not in recent_list:
            return pool[idx]
    return pool[min(range(len(pool)), key=lambda i: recent_list.index(keys[i]))]


def _pick_by_seed(pool: list[str], seed_text: str) -> str:
    if not pool:
        return ""
    return pool[_hash_index(seed_text, len(pool))]


# Направление метрик из LABELS: рост одних показателей — хорошо, других — плохо.
# Нужно, чтобы подсказка не называла улучшение ослаблением, а ухудшение — успехом.
_GOOD_UP = {
    "пространство",
    "открытые линии",
    "пара слонов",
    "продвинутые проходные пешки",
    "проходные пешки",
    "развитие фигур",
    "контроль центра",
    "активность фигур",
    "пешечное прикрытие короля",
}
_BAD_UP = {
    "слабые поля",
    "застрявшие фигуры",
    "сдвоенные пешки",
    "изолированные пешки",
    "плохие слоны",
    "открытые линии у короля",
    "давление на короля",
}


def _bad_change(changes: list) -> dict | None:
    """Первое изменение из changes, которое ухудшило позицию сделавшего ход."""
    for c in changes or []:
        delta = c.get("delta", 0)
        if c.get("factor") in _BAD_UP and delta > 0:
            return c
        if c.get("factor") in _GOOD_UP and delta < 0:
            return c
    return None


def _tactics_view(facts: dict) -> dict:
    """tactics плюс новые факты с верхнего уровня, если их туда положили."""
    view = dict(facts.get("tactics") or {})
    for key in (
        "weak_squares",
        "bishop_pair",
        "rook_open_files",
        "passed_pawns_advanced",
        "passed_advanced",
        "trapped_pieces",
        "trapped",
        "space_advantage",
    ):
        if key in facts and key not in view:
            view[key] = facts[key]
    return view


def _motif_str(tactics: dict) -> str:
    """Одна самая весомая тактическая деталь из новых детекторов."""
    disc = tactics.get("discovered") or []
    if disc:
        d = disc[0]
        return f"вскрытое нападение: {d['piece']} получил цель {', '.join(d['targets'])}"
    over = tactics.get("overloaded") or []
    if over:
        o = over[0]
        return (
            f"{o['piece']} на {o['square']} держит сразу {', '.join(o['targets'])} "
            f"и может не успеть"
        )
    xray = tactics.get("xray") or []
    if xray:
        x = xray[0]
        return (
            f"рентген: {x['attacker']} смотрит сквозь {x['through']} на {x['target']}"
        )
    trapped = tactics.get("trapped_pieces") or tactics.get("trapped") or []
    if trapped:
        t = trapped[0]
        safe = t.get("safe_squares") or []
        if safe:
            return (
                f"{t['piece']} на {t['square']} под ударом, и безопасно "
                f"отступать можно только на {', '.join(safe[:2])}"
            )
        return (
            f"{t['piece']} на {t['square']} под ударом, а безопасных "
            f"полей для отступления нет"
        )
    weak = tactics.get("weak_squares") or []
    if weak:
        return (
            f"у тебя слабые поля {', '.join(weak[:3])} — "
            f"их уже не прикрывает ни одна пешка"
        )
    king = tactics.get("king") or {}
    if king.get("back_rank"):
        return "король заперт на последней горизонтали без форточки"
    if king.get("open_files"):
        return "у твоего короля открыты линии " + ", ".join(king["open_files"])
    return ""


# ------------------------------------------------- подсказка по позиции --
def _fmt_items(items, limit: int = 3) -> str:
    return ", ".join(str(x) for x in list(items or [])[:limit] if x)


def _gain(entry) -> float:
    if not isinstance(entry, dict):
        return 0.0
    try:
        return float(entry.get("gain_pawns") or 0)
    except (TypeError, ValueError):
        return 0.0


def _entry_acc(entry) -> str:
    if isinstance(entry, dict):
        return entry.get("piece_acc") or entry.get("piece") or "фигуру"
    return str(entry)


def _entry_label(entry) -> str:
    """'конь c6' из записи факта (dict со square или готовой строки)."""
    if isinstance(entry, dict):
        piece = entry.get("piece") or entry.get("piece_acc") or ""
        square = entry.get("square") or ""
        return f"{piece} {square}".strip()
    return str(entry)


def _same_idea(first: str, second: str) -> bool:
    """Одна ли мысль двумя формулировками (сравнение по словам, не по буквам).

    Нужно, чтобы «что надо было заметить» не повторяло звено причинной
    цепочки: один факт — одно упоминание.
    """
    words_a = set(re.findall(r"[а-яёa-z0-9]+", first.lower()))
    words_b = set(re.findall(r"[а-яёa-z0-9]+", second.lower()))
    if len(words_a) < 3:
        return False
    return len(words_a & words_b) / len(words_a) >= 0.6


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def _your(piece_label: str) -> str:
    """«Твой конь c7» / «Твоя ладья d4» в зависимости от рода слова фигуры."""
    first = piece_label.split(" ", 1)[0].lower() if piece_label else ""
    return ("Твоя " if first in ("пешка", "ладья") else "Твой ") + piece_label


def _position_candidate(facts: dict):
    """(kind, entry) — самая заметная деталь позиции для стороны, чей ход.

    Порядок: шах у тебя, затем тактика (висячие и зажатые фигуры, перегрузка,
    рентген, связки, вилки) сначала соперника, потом твои угрозы, и только
    потом слабые поля у королей. Срочная угроза забрать твою дорогую фигуру
    важнее мелкого выигрыша у соперника, поэтому threats может обогнать loose.
    """
    if facts.get("in_check"):
        checkers = facts.get("checkers") or []
        return "in_check", checkers[0] if checkers else {}

    def first(*keys):
        for key in keys:
            value = facts.get(key)
            if value:
                return value[0] if isinstance(value, (list, tuple)) else value
        return None

    loose = first("loose_opponent", "loose_pieces_opponent", "loose")
    threats = first("threats_against_me", "threats_me", "threats")
    if (
        isinstance(threats, dict)
        and _gain(threats) >= 3
        and (loose is None or _gain(threats) >= _gain(loose))
    ):
        return "threats_me", threats

    for kind, keys in (
        ("loose_opponent", ("loose_opponent", "loose_pieces_opponent", "loose")),
        ("trapped_opponent", ("trapped_opponent", "trapped_opp")),
        ("overloaded_opponent", ("overloaded_opponent", "overloaded_opp", "overloaded")),
        ("xray_mine", ("xray_mine", "xray")),
        ("pins_opponent", ("pins_opponent", "pins_opp")),
        ("forks_mine", ("forks_mine", "forks")),
        ("threats_me", ("threats_against_me", "threats_me", "threats")),
        ("trapped_me", ("trapped_me",)),
        ("overloaded_me", ("overloaded_me",)),
        ("xray_against_me", ("xray_against_me", "xray_vs_me")),
        ("pins_me", ("pins_me",)),
        ("forks_against_me", ("forks_against_me", "forks_vs_me")),
    ):
        entry = first(*keys)
        if entry is not None:
            return kind, entry

    for kind, king_key, weak_keys, opp in (
        ("weak_opponent", "king_opponent", ("weak_squares_opponent", "weak_opp"), True),
        ("weak_me", "king_me", ("weak_squares_me", "weak_me"), False),
    ):
        king = facts.get(king_key) or {}
        weak = []
        for key in weak_keys:
            if facts.get(key):
                weak = list(facts[key])
                break
        if king.get("back_rank") or king.get("open_files") or weak:
            return kind, {"king": king, "weak_squares": weak, "opponent": opp}
    return "fallback", {}


def _king_weak_bits(entry: dict) -> list[str]:
    king = entry.get("king") or {}
    weak = entry.get("weak_squares") or []
    opp = entry.get("opponent", True)
    whose_king = "у короля соперника" if opp else "у твоего короля"
    own_pawns = "его пешка" if opp else "твоя пешка"
    bits: list[str] = []
    if king.get("back_rank"):
        bits.append(
            "король соперника заперт на последней горизонтали без форточки"
            if opp
            else "твой король заперт на последней горизонтали без форточки"
        )
    elif king.get("open_files"):
        bits.append(
            f"{whose_king} открыты вертикали {_fmt_items(king['open_files'], 3)}"
        )
    if weak:
        bits.append(
            f"поля {_fmt_items(weak, 3)} {whose_king} уже не прикрывает ни одна {own_pawns}"
        )
    return bits[:2]


def _trapped_tail(entry) -> str:
    safe = entry.get("safe_squares") if isinstance(entry, dict) else None
    if safe:
        return f"безопасно отступать можно только на {_fmt_items(safe, 2)}"
    return "безопасных полей для отступления нет"


_LEVEL1_QUESTIONS = {
    "in_check": (
        "Ты сейчас под шахом. Как ты можешь выйти из-под шаха: "
        "уйти королём, закрыться или забрать атакующую фигуру?"
    ),
    "loose_opponent": (
        "Какая фигура соперника сейчас стоит без надёжной защиты? "
        "Проверь, кто из твоих фигур на неё смотрит и чем соперник её прикрывает."
    ),
    "trapped_opponent": "Какая фигура соперника под ударом и почти не может безопасно отступить?",
    "overloaded_opponent": (
        "Какая одна фигура соперника держит сразу две фигуры под ударом "
        "и может не успеть?"
    ),
    "xray_mine": "Какая твоя длинная фигура смотрит сквозь фигуру соперника на фигуру за ней?",
    "pins_opponent": "Какая фигура соперника связана с его королём и не может свободно уйти?",
    "forks_mine": "Какая твоя фигура уже бьёт сразу две ценные фигуры соперника?",
    "threats_me": "Какая твоя фигура сейчас не защищена от следующего хода соперника?",
    "trapped_me": "Какая твоя фигура под ударом и почти не может безопасно отступить?",
    "overloaded_me": "Какая твоя фигура одна держит сразу две фигуры под ударом?",
    "xray_against_me": "Какая фигура соперника смотрит сквозь твою фигуру на фигуру за ней?",
    "pins_me": "Какая твоя фигура связана с твоим королём и не может свободно уйти?",
    "forks_against_me": "Какая фигура соперника уже бьёт сразу две твои ценные фигуры?",
    "weak_opponent": "Где у короля соперника слабое поле или открытая вертикаль?",
    "weak_me": "Где у твоего короля слабое поле или открытая вертикаль?",
    "fallback": (
        "Проверь форсирующие продолжения: какая фигура соперника не защищена "
        "и где у его короля слабое поле?"
    ),
}


def _level2_motif(kind: str, entry) -> str:
    if kind == "in_check":
        if isinstance(entry, dict) and entry.get("square"):
            return (
                f"Смотри на {_entry_acc(entry)} на {entry['square']} соперника: "
                f"эта фигура даёт шах твоему королю. Сначала выйди из-под шаха: "
                f"уйди королём, закройся или забери её."
            )
        return (
            "Ты под шахом. Сначала выйди из-под шаха: "
            "уйди королём, закройся или забери атакующую фигуру."
        )
    if kind == "loose_opponent":
        gain = f" с выгодой около {_gain(entry):.1f}" if _gain(entry) else ""
        return (
            f"Смотри на {_entry_acc(entry)} на {entry.get('square', '')} соперника: "
            f"фигура стоит без надёжной защиты{gain}."
        )
    if kind == "threats_me":
        gain = f" с выгодой около {_gain(entry):.1f}" if _gain(entry) else ""
        return (
            f"Смотри на свою {_entry_acc(entry)} на {entry.get('square', '')}: "
            f"соперник грозит забрать её{gain} на следующем ходу."
        )
    if kind == "trapped_opponent":
        return (
            f"Смотри на {_entry_acc(entry)} на {entry.get('square', '')} соперника: "
            f"фигура под ударом, а {_trapped_tail(entry)}."
        )
    if kind == "trapped_me":
        return (
            f"Смотри на свою {_entry_acc(entry)} на {entry.get('square', '')}: "
            f"фигура под ударом, а {_trapped_tail(entry)}."
        )
    if kind == "overloaded_opponent":
        return (
            f"Смотри на {_entry_acc(entry)} на {entry.get('square', '')} соперника: "
            f"только эта фигура держит {_fmt_items(entry.get('targets'), 3)} и может не успеть."
        )
    if kind == "overloaded_me":
        return (
            f"Смотри на свою {_entry_acc(entry)} на {entry.get('square', '')}: "
            f"только она держит {_fmt_items(entry.get('targets'), 3)}, "
            f"и соперник может надавить на вторую фигуру."
        )
    if kind == "xray_mine":
        return (
            f"{_your(entry.get('attacker', 'фигура'))} смотрит сквозь {entry.get('through', '')} "
            f"на {entry.get('target', '')} соперника: задняя фигура уже под прицелом, "
            f"если переднюю убрать или отвлечь."
        )
    if kind == "xray_against_me":
        return (
            f"{_cap(entry.get('attacker', 'Фигура'))} соперника смотрит сквозь "
            f"{entry.get('through', '')} на {entry.get('target', '')}: твоя задняя фигура "
            f"уже под прицелом, если переднюю убрать или отвлечь."
        )
    if kind == "pins_opponent":
        square = entry.get("square") if isinstance(entry, dict) else ""
        label = _entry_label(entry)
        where = f"на поле {square}" if square else label
        return (
            f"Смотри {where}: стоящая там фигура соперника связана и не может уйти "
            f"с линии, не подставив своего короля."
        )
    if kind == "pins_me":
        square = entry.get("square") if isinstance(entry, dict) else ""
        label = _entry_label(entry)
        where = f"на поле {square}" if square else label
        return (
            f"Смотри {where}: стоящая там фигура связана и не может уйти "
            f"с линии, не подставив твоего короля."
        )
    if kind == "forks_mine":
        return (
            f"{_cap(_entry_label(entry))} уже бьёт сразу две фигуры соперника: "
            f"{_fmt_items(entry.get('targets'), 3) if isinstance(entry, dict) else ''}."
        )
    if kind == "forks_against_me":
        return (
            f"{_cap(_entry_label(entry))} соперника уже бьёт сразу две твои фигуры: "
            f"{_fmt_items(entry.get('targets'), 3) if isinstance(entry, dict) else ''}."
        )
    if kind in ("weak_opponent", "weak_me"):
        bits = _king_weak_bits(entry if isinstance(entry, dict) else {})
        if bits:
            return "Смотри: " + "; ".join(bits) + "."
    return (
        "Смотри на фигуры под ударом и на поля у короля соперника: "
        "ищи, где защита соперника тоньше всего."
    )


def position_hint(
    facts: dict | None = None,
    level: int = 1,
    recent=None,
    seed=None,
    tone: str = "normal",
    length: str = "normal",
) -> str:
    """Подсказка по позиции без хода: уровень 1 — вопрос, уровень 2 — мотив.

    `facts` — словарь фактов вида `position_hint_facts` из coach.py
    (ключи loose_opponent, threats_against_me, trapped_*, overloaded_*,
    xray_*, pins_*, forks_*, weak_squares_*, king_*, in_check/checkers)
    или синтетика с теми же ключами. Уровень >= 2 трактуется как мотив:
    конкретный ход движка добавляет только coach.hint_position (уровень 3).

    Без `seed` и `recent` текст прежний, дословно. С seed/recent зачин
    выбирается из пула детерминированно (см. _pick_variant), сама суть
    вопроса/мотива не меняется.
    """
    kind, entry = _position_candidate(facts or {})
    if level <= 1:
        text = _LEVEL1_QUESTIONS.get(kind, _LEVEL1_QUESTIONS["fallback"])
    else:
        text = _level2_motif(kind, entry)
    if seed is None and recent is None:
        return text
    seed_text = _seed_text(facts or {}, seed, f"position|{level}")
    if level <= 1:
        pool = [
            "Подумай: " + text,
            "Сначала проверь: " + text,
            "Посмотри на позицию и ответь: " + text,
            "Вопрос такой: " + text,
        ]
    else:
        lowered = text[:1].lower() + text[1:] if text else text
        pool = [
            "Вот деталь: " + lowered,
            "Обрати внимание: " + lowered,
            "Важный момент: " + lowered,
            "Суть позиции: " + lowered,
        ]
    return _pick_variant(pool, seed_text, recent)


def _hint_base(facts: dict, level: int = 1) -> str:
    played = facts["played"]["san"]
    tactics = _tactics_view(facts)
    if level <= 1:
        loose = tactics.get("loose_after", [])
        pins = tactics.get("new_pins", [])
        motif = _motif_str(tactics)
        if loose:
            p = loose[0]
            return (
                f"Стоп. {played} — {GRADE_RU[facts['played']['grade']]}: "
                f"ты теряешь около {facts['played']['winpct_loss']:.0f}% шансов на победу. "
                f"Посмотри на {p['piece_acc']} на {p['square']} — соперник забирает "
                f"с выгодой {p['gain_pawns']:.1f}. Найди ход, который это предотвращает."
            )
        if motif:
            return (
                f"Стоп. {played} — {GRADE_RU[facts['played']['grade']]} "
                f"(−{facts['played']['winpct_loss']:.0f}% шансов). Обрати внимание: {motif}. "
                f"Найди ход, который это устраняет."
            )
        if pins:
            return (
                f"Стоп. {played} — {GRADE_RU[facts['played']['grade']]}. "
                f"Обрати внимание: {pins[0]} оказался связан. Подумай, какая фигура должна "
                f"уйти или прикрыть его."
            )
        bad = _bad_change(facts.get("changes", []))
        if bad:
            return (
                f"Стоп. {played} — {GRADE_RU[facts['played']['grade']]} "
                f"(−{facts['played']['winpct_loss']:.0f}% шансов). "
                f"Твой ход ухудшил показатель «{bad['factor']}» "
                f"({bad['before']} → {bad['after']}). "
                f"Найди ход, который этого не допускает."
            )
        return (
            f"Стоп. {played} — {GRADE_RU[facts['played']['grade']]} "
            f"(−{facts['played']['winpct_loss']:.0f}% шансов). "
            f"Есть более сильное продолжение: проверь фигуры под ударом, "
            f"поля для их отступления и слабые поля около твоего короля."
        )
    # level 2 — называем мотив, но не ход
    loose = tactics.get("loose_after", [])
    if loose:
        p = loose[0]
        return (
            f"Ошибка в том, что после {played} {p['piece']} на {p['square']} остаётся "
            f"без надёжной защиты. Прежде чем ходить, проверяй все фигуры, которые "
            f"перестали быть защищёнными."
        )
    motif = _motif_str(tactics)
    if motif:
        return f"Мотив ошибки: {motif}. Прежде чем ходить, проверь это."
    bad = _bad_change(facts.get("changes", []))
    if bad:
        return (
            f"Твой ход ухудшил показатель «{bad['factor']}» "
            f"({bad['before']} → {bad['after']}). "
            f"Ищи ход, который этого не допускает."
        )
    changes = facts.get("changes", [])
    if changes:
        c = changes[0]
        return (
            f"Твой ход ослабил {c['factor']} ({c['before']} → {c['after']}). "
            f"Ищи ход, который сохраняет этот фактор."
        )
    return (
        f"{played} даёт сопернику удобную игру. Сравни оценку до и после: "
        f"{facts['played']['eval_before_pawns']:+.2f} → {facts['played']['eval_after_pawns']:+.2f}."
    )


def hint(
    facts: dict,
    level: int = 1,
    recent=None,
    seed=None,
    tone: str = "normal",
    length: str = "normal",
) -> str:
    """Подсказка по сыгранному ходу. Без seed/recent — прежний текст дословно.

    С seed/recent зачин («Стоп.» и т.п.) выбирается из пула детерминированно,
    чтобы соседние реплики в партии не начинались одинаково.
    """
    if not facts or not ((facts.get("played") or {}).get("san")):
        return ""
    text = _hint_base(facts, level=level)
    if seed is None and recent is None:
        return text
    seed_text = _seed_text(facts, seed, f"hint|{level}")
    if level <= 1 and text.startswith("Стоп."):
        rest = text[len("Стоп."):]
        pool = [p + rest for p in ("Стоп.", "Пауза.", "Смотри сюда.", "Не спеши.")]
        return _pick_variant(pool, seed_text, recent)
    lowered = text[:1].lower() + text[1:] if text else text
    pool = [
        "Смотри: " + lowered,
        "Обрати внимание: " + lowered,
        "Важный момент: " + lowered,
        "Суть ошибки: " + lowered,
    ]
    return _pick_variant(pool, seed_text, recent)


# --------------------------------------------- причинная цепочка и идея --
_SQUARE_RE = re.compile(r"^[a-h][1-8]$")
_DEST_TAIL_RE = re.compile(r"([a-h][1-8])(?:=[QRBN])?[+#]?$")
_PIECE_ACC_FROM_SAN = {
    "K": "короля",
    "Q": "ферзя",
    "R": "ладью",
    "B": "слона",
    "N": "коня",
}


def _played_dest(facts: dict) -> str:
    played = (facts or {}).get("played") or {}
    to_sq = played.get("to_square") or ""
    if _SQUARE_RE.match(str(to_sq)):
        return str(to_sq)
    m = _DEST_TAIL_RE.search(played.get("san", "") or "")
    return m.group(1) if m else ""


def _played_from(facts: dict) -> str:
    played = (facts or {}).get("played") or {}
    from_sq = played.get("from_square") or ""
    if _SQUARE_RE.match(str(from_sq)):
        return str(from_sq)
    uci = played.get("uci") or ""
    return uci[:2] if len(uci) >= 4 and _SQUARE_RE.match(uci[:2]) else ""


def _piece_acc_from_san(san: str) -> str:
    if not san:
        return "фигуру"
    if san[0] in _PIECE_ACC_FROM_SAN:
        return _PIECE_ACC_FROM_SAN[san[0]]
    if san.startswith("O-O"):
        return "короля"
    return "пешку"


def _num_text(value, digits: int = 1) -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return ""


def _facts_lists(facts: dict) -> dict:
    """Списки фактов из tactics (и верхних ключей синтетики) одним словарём."""
    tac = _tactics_view(facts or {})

    def pick(*keys):
        for src in (tac, facts or {}):
            for key in keys:
                value = src.get(key)
                if value:
                    return list(value) if isinstance(value, (list, tuple)) else [value]
        return []

    king = tac.get("king") or (facts or {}).get("king_me") or {}
    return {
        "loose": pick("loose_after", "loose_pieces", "threats_against", "threats", "loose"),
        "trapped": pick("trapped_pieces", "trapped", "trapped_me"),
        "xray": pick("xray", "xray_against_me"),
        "overloaded": pick("overloaded", "overloaded_me", "overloaded_defenders"),
        "pins": pick("new_pins"),
        "discovered": pick("discovered"),
        "threats_created": pick("threats_created"),
        "king": king if isinstance(king, dict) else {},
    }


def _by_square(entries, square: str):
    for entry in entries or []:
        if isinstance(entry, dict) and square and entry.get("square") == square:
            return entry
    return None


def _match_xray(lists: dict, square: str):
    for x in lists["xray"]:
        if not isinstance(x, dict):
            continue
        target = str(x.get("target", ""))
        if square and (x.get("square") == square or square in target.split()):
            return x
    return lists["xray"][0] if lists["xray"] and isinstance(lists["xray"][0], dict) else None


def _match_overloaded(lists: dict, square: str):
    for o in lists["overloaded"]:
        if not isinstance(o, dict):
            continue
        targets = [str(t) for t in (o.get("targets") or [])]
        if square and any(square in t.split() for t in targets):
            return o
    return None


def _match_pin(lists: dict, square: str) -> str:
    for pin in lists["pins"]:
        if square and square in str(pin).split():
            return str(pin)
    return ""


def _trapped_link(entry: dict, square: str) -> str:
    safe = entry.get("safe_squares") or []
    piece = entry.get("piece") or "фигура"
    if safe:
        return f"безопасно отступать можно только на {_fmt_items(safe, 2)}"
    return f"{piece} на {square} в ловушке: безопасных полей отхода нет"


def _xray_link(entry: dict) -> str:
    return (
        f"рентген: {entry.get('attacker', '')} смотрит сквозь "
        f"{entry.get('through', '')} на {entry.get('target', '')}"
    ).strip()


def _king_bits(facts: dict, lists: dict) -> list[str]:
    return _king_weak_bits(
        {"king": lists["king"], "weak_squares": [], "opponent": False}
    )


def _played_see(facts: dict, lists: dict) -> float:
    for src in (_tactics_view(facts or {}), facts or {}):
        for key in ("played_see_pawns", "played_see", "see_pawns"):
            if src.get(key) is not None:
                try:
                    return float(src[key])
                except (TypeError, ValueError):
                    return 0.0
    return 0.0


def _causal_chain(facts: dict, lists: dict):
    """(звенья цепочки, вид причины, поле-цель). Каждое звено — из факта.

    Цепочка строится только когда факты смотрят на одну цель (поле сыгранного
    хода / висящей фигуры). Нет совпадающих фактов — звеньев нет, вызывающий
    код оставит прежнюю причину (мотив или позиционное изменение).
    """
    played = facts.get("played") or {}
    san = played.get("san", "")
    dest = _played_dest(facts)
    from_sq = _played_from(facts)
    loose = lists["loose"][0] if lists["loose"] and isinstance(lists["loose"][0], dict) else None
    sq = (loose or {}).get("square", "") if loose else ""
    trap = _by_square(lists["trapped"], sq) if sq else None
    if trap is None and lists["trapped"] and isinstance(lists["trapped"][0], dict):
        trap = lists["trapped"][0]
        sq = sq or trap.get("square", "")
    bad = _bad_change(facts.get("changes", []))
    links: list[str] = []

    if loose:
        piece_acc = loose.get("piece_acc") or loose.get("piece") or "фигуру"
        gain = _num_text(loose.get("gain_pawns"))
        if dest == sq and san:
            if from_sq and from_sq != sq:
                links.append(f"ход {san} ведёт {piece_acc} с {from_sq} на {sq}")
            else:
                links.append(f"ход {san} ведёт {piece_acc} на {sq}")
        else:
            links.append(f"после хода {piece_acc} на {sq} под ударом")
        if loose.get("defended"):
            cover = "прикрыто слабо"
        else:
            cover = "без надёжной защиты"
        if gain:
            links.append(f"поле {sq} {cover}: соперник выигрывает около {gain} по обмену")
        else:
            links.append(f"поле {sq} {cover}")
        kind = "loose"
        xr = _match_xray(lists, sq)
        if xr is not None and sq:
            links.append(_xray_link(xr))
        over = _match_overloaded(lists, sq)
        if over is not None:
            links.append(
                f"держит его только {over.get('piece', 'защитник')} на "
                f"{over.get('square', '')} ({_fmt_items(over.get('targets'), 3)}), "
                f"и этот защитник может не успеть"
            )
            kind = "overloaded"
        pin = _match_pin(lists, sq)
        if pin:
            links.append(f"связка «{pin}» не даёт фигуре свободно уйти")
            kind = "pin"
        if trap is not None:
            links.append(_trapped_link(trap, sq))
            kind = "trapped"
        return links, kind, sq
    if trap is not None:
        piece_acc = trap.get("piece_acc") or trap.get("piece") or "фигуру"
        if dest == sq and san:
            links.append(f"ход {san} ведёт {piece_acc} на {sq}")
        links.append(_trapped_link(trap, sq))
        return links, "trapped", sq
    if lists["overloaded"] and isinstance(lists["overloaded"][0], dict):
        o = lists["overloaded"][0]
        links.append(
            f"{o.get('piece', 'защитник')} на {o.get('square', '')} один держит "
            f"{_fmt_items(o.get('targets'), 3)} и может не успеть"
        )
        links.append("вторая цель останется без прикрытия, если соперник надавит на неё")
        return links, "overloaded", o.get("square", "")
    if lists["xray"] and isinstance(lists["xray"][0], dict):
        x = lists["xray"][0]
        return [_xray_link(x)], "xray", x.get("square", "")
    if lists["pins"]:
        links.append(f"появилась связка: {lists['pins'][0]}")
        links.append("связанная фигура не может свободно уйти с линии")
        return links, "pin", dest
    king_bits = _king_bits(facts, lists)
    if king_bits:
        return king_bits, "king", dest
    see = _played_see(facts, lists)
    if see < -0.001 and dest:
        return [f"взятие на {dest} проигрывает обмен около {abs(see):.1f}"], "see", dest
    if bad:
        return [
            f"твой ход ухудшил показатель «{bad['factor']}» "
            f"({bad.get('before')} → {bad.get('after')})"
        ], "positional", dest
    return [], "generic", dest


def _notice_think(facts: dict, lists: dict, kind: str, target: str, seed_text: str):
    """Третий слой: что заметить (из фактов) и как думать (чек-лист).

    Чек-листы — не вода: тактика — проверка ходов соперника (шахи, взятия,
    угрозы) и поля назначения; позиционная ошибка — дисбалансы Сильмана;
    упущенный шанс — кандидаты Котова с проверкой по сильнейшему ответу.
    """
    bad = _bad_change(facts.get("changes", []))
    motif = _motif_str(_tactics_view(facts))
    trap = _by_square(lists["trapped"], target)
    if trap is None and lists["trapped"] and isinstance(lists["trapped"][0], dict):
        trap = lists["trapped"][0]
    loose = lists["loose"][0] if lists["loose"] and isinstance(lists["loose"][0], dict) else None
    xr = _match_xray(lists, target) if target else None
    over = _match_overloaded(lists, target) or (
        lists["overloaded"][0]
        if kind == "overloaded" and lists["overloaded"] and isinstance(lists["overloaded"][0], dict)
        else None
    )
    pin = _match_pin(lists, target) or (str(lists["pins"][0]) if kind == "pin" and lists["pins"] else "")

    if trap is not None and not trap.get("safe_squares"):
        notice = f"у фигуры на {trap.get('square', target)} нет безопасных полей отхода"
    elif trap is not None:
        notice = (
            f"безопасно отступать можно только на "
            f"{_fmt_items(trap.get('safe_squares'), 2)}"
        )
    elif xr is not None and target:
        notice = _xray_link(xr).removeprefix("рентген: ")
    elif over is not None:
        notice = (
            f"{over.get('piece', 'защитник')} на {over.get('square', '')} один держит "
            f"{_fmt_items(over.get('targets'), 3)}"
        )
    elif pin:
        notice = f"появилась связка: {pin}"
    elif loose is not None:
        gain = _num_text(loose.get("gain_pawns"))
        notice = f"{loose.get('piece_acc') or 'фигура'} на {loose.get('square', '')} без надёжной защиты"
        if gain:
            notice += f": соперник выигрывает около {gain} по обмену"
    elif kind == "king":
        notice = "; ".join(_king_bits(facts, lists))
    elif kind == "see":
        notice = f"взятие на {target} проигрывает обмен"
    elif bad:
        notice = (
            f"твой ход ухудшил показатель «{bad['factor']}» "
            f"({bad.get('before')} → {bad.get('after')})"
        )
    elif (facts.get("played") or {}).get("grade") == "miss":
        notice = "был вариант сильнее сыгранного — сравни его конечную позицию со своей линией"
    elif motif:
        notice = motif
    else:
        notice = "после хода соперник получил более удобную игру"

    if kind == "king":
        think_pool = [
            "перед форсирующим ходом проверяй форточку у своего короля и слабые поля рядом с ним",
            "сначала проверь, куда твой король может уйти и закрыта ли для соперника последняя горизонталь",
            "открытые линии у короля проверяй до жертвы и форсирующего продолжения, а не после",
        ]
    elif kind == "positional" or (kind == "generic" and bad):
        think_pool = [
            "перебери дисбалансы перед ходом: материал, структуру пешек, слабые поля, открытые линии, развитие и безопасность короля",
            "сравни позицию до и после хода по дисбалансам, а не только по угрозе, которую ты создал",
            "назови, какой дисбаланс твой ход меняет в худшую сторону, и проверь, не перевешивает ли это твою идею",
        ]
    elif kind == "generic" and (facts.get("best") or {}).get("san"):
        think_pool = [
            "выпиши несколько ходов-кандидатов и проверь каждый по сильнейшему ответу соперника",
            "сравни свой ход с лучшим по конечной позиции, а не по первой увиденной угрозе",
            "прежде чем выбрать ход, дай сопернику ход в уме и найди его сильнейший ответ",
        ]
    else:
        think_pool = [
            "перед ходом посмотри на позицию глазами соперника: какие у него шахи, взятия и угрозы",
            "сделай проверку на зевок: после своего хода найди, что соперник сможет забрать и чем он это заберёт",
            "посчитай поле назначения: кто фигуру бьёт, кто защищает и куда она отступит, если удар дойдёт",
        ]
    # Обобщённый принцип на случай, когда конкретное «что заметить» уже
    # прозвучало в цепочке: повторять один факт дважды не нужно, а слою
    # «что надо было заметить» нужна мысль, которую можно перенести.
    if trap is not None:
        principle = "у выводимой фигуры должны быть поля отхода — проверяй это до хода"
    elif xr is not None:
        principle = "за передней фигурой на линии может стоять вторая — смотри на линию целиком"
    elif over is not None:
        principle = "защитник, который держит две цели, может не успеть — сначала займи его"
    elif pin:
        principle = "связка держит фигуру только пока она сама не под ударом"
    elif loose is not None:
        principle = "взятие отдавало больше, чем забирало — считай размен до хода"
    elif kind == "king":
        principle = "считай, какие линии откроются у короля после твоего хода"
    else:
        principle = "проверь сильнейший ответ соперника прежде, чем делать свой ход"
    return notice, _pick_by_seed(think_pool, seed_text + "|think"), principle


def _intent_sentence(facts: dict, lists: dict, kind: str, target: str):
    """(предложение «ход рассчитывал на …, но …», лучший ход уже назван?).

    Намерение берётся только из фактов: что ход создал (угроза, вскрытие,
    связка, выигрыш материала, улучшение показателя) или, если такого нет,
    из самого хода — фигура на поле назначения должна была устоять.
    """
    played = facts.get("played") or {}
    san = played.get("san", "")
    dest = _played_dest(facts)
    best_san = (facts.get("best") or {}).get("san", "")

    expected = ""
    created = lists["threats_created"]
    if created and isinstance(created[0], dict):
        t = created[0]
        expected = f"нападение на {t.get('piece_acc') or 'фигуру'} {t.get('square', '')} соперника"
    if not expected and lists["discovered"] and isinstance(lists["discovered"][0], dict):
        d = lists["discovered"][0]
        expected = (
            f"открытую линию для фигуры {d.get('piece', '')} "
            f"(цели: {_fmt_items(d.get('targets'), 3)})"
        )
    swing = facts.get("material_swing") or 0
    if not expected and "x" in san and dest:
        try:
            # Пешки (swing ~1) за «идею» не считаем: после Qxf7+ фраза
            # «рассчитывал на выигрыш материала» звучит издевательски.
            if float(swing) >= 2:
                expected = f"выигрыш материала на {dest}"
        except (TypeError, ValueError):
            pass

    breakage = ""
    trap = _by_square(lists["trapped"], target)
    if trap is None and lists["trapped"] and isinstance(lists["trapped"][0], dict):
        trap = lists["trapped"][0]
    loose = lists["loose"][0] if lists["loose"] and isinstance(lists["loose"][0], dict) else None
    xr = _match_xray(lists, target) if target else None
    over = _match_overloaded(lists, target)
    pin = _match_pin(lists, target)
    if trap is not None:
        safe = trap.get("safe_squares") or []
        breakage = (
            f"отступать безопасно можно только на {_fmt_items(safe, 2)}"
            if safe
            else "безопасных полей отхода нет"
        )
    elif loose is not None:
        gain = _num_text(loose.get("gain_pawns"))
        breakage = (
            f"соперник выигрывает {loose.get('piece_acc') or 'фигуру'} на "
            f"{loose.get('square', '')} около {gain} по обмену"
            if gain
            else f"{loose.get('piece_acc') or 'фигура'} на {loose.get('square', '')} без надёжной защиты"
        )
    elif over is not None:
        breakage = (
            f"{over.get('piece', 'защитник')} на {over.get('square', '')} держит "
            f"{_fmt_items(over.get('targets'), 3)} и может не успеть"
        )
    elif xr is not None and target:
        breakage = _xray_link(xr).removeprefix("рентген: ")
    elif pin:
        breakage = f"появилась связка: {pin}"
    elif kind == "king":
        breakage = "; ".join(_king_bits(facts, lists))
    elif _played_see(facts, lists) < -0.001 and dest:
        breakage = f"обмен на {dest} проигрывает около {abs(_played_see(facts, lists)):.1f}"
    else:
        bad = _bad_change(facts.get("changes", []))
        if bad:
            breakage = (
                f"показатель «{bad['factor']}» ухудшился "
                f"({bad.get('before')} → {bad.get('after')})"
            )

    # Здесь только намерение: причину неудачи называет цепочка ниже, иначе
    # один довод («выигрывает ферзя ~9.0») звучал бы в тексте дважды.
    if expected:
        return f"Ход рассчитывал на {expected}.", False
    if breakage and dest:
        # «фигура на f7», а не «ферзя … устоит»: родительный падеж из SAN
        # в этой конструкции даёт несогласованное предложение.
        return f"Ход рассчитывал, что фигура на {dest} устоит.", False
    if played.get("grade") == "miss" and best_san and dest:
        piece_acc = _piece_acc_from_san(san)
        return f"Ход ставил {piece_acc} на {dest}, но сильнее было {best_san}.", True
    return "", False


def explain(
    facts: dict,
    recent=None,
    seed=None,
    tone: str = "normal",
    length: str = "normal",
) -> str:
    """Разбор плохого хода тремя слоями в одну строку (без переводов строк):

    что случилось (ход, вердикт, падение шансов) → твоя идея и почему она не
    сработала → причинная цепочка из фактов (плюс помеченная линия движка) →
    «Что надо было заметить: …; Как думать: …» с лучшим ходом в конце.
    Всего не больше пяти предложений, обычно четыре. Хорошие ходы не
    раздуваются: для них остаётся одна строка-вердикт, как раньше.

    `length="short"` только убирает линию опровержения. `tone` пока не
    меняет факты и оставлен для совместимости сигнатуры.
    """
    if not facts or not ((facts.get("played") or {}).get("san")):
        return ""
    played = facts.get("played") or {}
    san = played["san"]
    grade = played.get("grade", "")
    grade_ru = GRADE_RU.get(grade, grade)
    if grade in GOOD:
        try:
            ev = float(played.get("eval_after_pawns", 0))
        except (TypeError, ValueError):
            ev = 0.0
        return f"{san} — {grade_ru}, позиция {ev:+.2f}."

    def pct(value) -> str:
        try:
            return f"{float(value):.0f}%"
        except (TypeError, ValueError):
            return "0%"

    seed_text = _seed_text(facts, seed, "explain")
    lists = _facts_lists(facts)
    links, kind, target = _causal_chain(facts, lists)
    bad = _bad_change(facts.get("changes", []))

    head_pool = [
        f"{san} — {grade_ru}: шансы на победу упали с {pct(played.get('winpct_before'))} "
        f"до {pct(played.get('winpct_after'))}.",
        f"После {san} ({grade_ru}) шансы на победу падают с {pct(played.get('winpct_before'))} "
        f"до {pct(played.get('winpct_after'))}.",
        f"{san} ({grade_ru}): твои шансы на победу падают с {pct(played.get('winpct_before'))} "
        f"до {pct(played.get('winpct_after'))}.",
        f"Шансы после {san} ({grade_ru}) падают с {pct(played.get('winpct_before'))} "
        f"до {pct(played.get('winpct_after'))}.",
    ]
    parts = [_pick_variant(head_pool, seed_text + "|head", recent)]

    intent, best_named = _intent_sentence(facts, lists, kind, target)
    if intent:
        parts.append(intent)

    if links:
        chain = " → ".join(links)
    else:
        chain = _motif_str(_tactics_view(facts))
        if not chain and bad:
            chain = (
                f"твой ход ухудшил показатель «{bad['factor']}» "
                f"({bad.get('before')} → {bad.get('after')})"
            )
    if chain:
        connector = _pick_by_seed(
            ["Причина:", "Почему это плохо:", "Дело вот в чём:"], seed_text + "|why"
        )
        why = f"{connector} {chain}"
        if length != "short":
            ref_line = _line_str(facts.get("refutation") or {})
            if ref_line:
                ref_conn = _pick_by_seed(
                    ["в линии движка", "как это выглядит в игре", "по линии движка"],
                    seed_text + "|ref",
                )
                why += f"; {ref_conn}: {ref_line}"
        parts.append(why + ".")

    notice, think, principle_fallback = _notice_think(facts, lists, kind, target, seed_text)
    if notice and chain and _same_idea(notice, chain):
        notice = principle_fallback
    principle = f"Что надо было заметить: {notice}; Как думать: {think}"
    best_san = (facts.get("best") or {}).get("san", "")
    if best_san and not best_named:
        ending = _pick_by_seed(
            [
                f"сильнее было {best_san}",
                f"лучший вариант по движку — {best_san}",
                f"движок сильнее оценивает {best_san}",
            ],
            seed_text + "|end",
        )
        principle += f"; {ending}"
    parts.append(principle + ".")
    return " ".join(parts).replace("\n", " ")


def praise(
    facts: dict,
    recent=None,
    seed=None,
    tone: str = "normal",
    length: str = "normal",
) -> str:
    """Похвала хорошему ходу. Без seed/recent — прежний текст; с ними зачин
    выбирается из пула, факты (материал, вскрытия, угрозы) те же."""
    if not facts or not ((facts.get("played") or {}).get("san")):
        return ""
    played = facts["played"]
    tac = _tactics_view(facts)
    vary = seed is not None or recent is not None
    seed_text = _seed_text(facts, seed, "praise")
    if played.get("grade") == "book":
        op = facts.get("opening") or {}
        name, eco = op.get("name", ""), op.get("eco", "")
        if not vary:
            return f"{played['san']} — теория: {name} ({eco})."
        pool = [
            f"{played['san']} — теория: {name} ({eco}).",
            f"По теории {played['san']}: {name} ({eco}).",
            f"{played['san']} ({eco}) — теория, {name}.",
        ]
        return _pick_variant(pool, seed_text + "|book", recent)
    grade_ru = GRADE_RU.get(played.get("grade", ""), played.get("grade", ""))
    text = f"{played['san']} — {grade_ru}."
    if played.get("grade") == "brilliant":
        text = (
            f"{played['san']} — {GRADE_RU['brilliant']}: "
            f"ты отдал материал, и позиция это оправдывает."
        )
        if vary:
            pool = [
                text,
                f"{played['san']} ({grade_ru}): ты пожертвовал материалом, и позиция это оправдывает.",
                f"{grade_ru.capitalize()}: {played['san']} — ты отдал материал, и позиция это оправдывает.",
            ]
            text = _pick_variant(pool, seed_text + "|brilliant", recent)
    elif vary:
        pool = [
            text,
            f"{played['san']} ({grade_ru}) — так держать.",
            f"Хорошо сыграно: {played['san']} — {grade_ru}.",
            f"{grade_ru.capitalize()}: {played['san']}.",
        ]
        text = _pick_variant(pool, seed_text + "|good", recent)

    bits: list[str] = []
    swing = facts.get("material_swing") or 0
    if swing >= 1:
        bits.append(f"ты выиграл {swing:.1f} материала")
    elif swing <= -1 and played["grade"] != "brilliant":
        bits.append(f"ты отдал {abs(swing):.1f} материала")
    if facts.get("refutation", {}).get("mate_for_opponent_in"):
        bits.append("у соперника нет защиты от мата")
    disc = tac.get("discovered") or []
    if disc:
        bits.append(f"вскрытое нападение на {', '.join(disc[0]['targets'])}")
    created = tac.get("threats_created") or []
    if created:
        t = created[0]
        bits.append(f"под ударом {t['piece']} соперника на {t['square']}")
    xray = tac.get("xray") or []
    if xray:
        bits.append(f"рентген на {xray[0]['target']}")
    over = tac.get("overloaded") or []
    if over:
        bits.append(f"{over[0]['piece']} на {over[0]['square']} держит сразу {len(over[0]['targets'])} цели")

    passed = tac.get("passed_pawns_advanced") or tac.get("passed_advanced") or []
    if passed:
        p = passed[0]
        if isinstance(p, dict):
            bits.append(f"у тебя проходная пешка на {p['square']} уже на {p['rank']}-й горизонтали")
        else:
            bits.append(f"у тебя проходная пешка на {p}")
    rooks = tac.get("rook_open_files") or []
    if rooks:
        if len(rooks) == 1:
            bits.append(f"твоя ладья на {rooks[0]} не заперта своими пешками")
        else:
            bits.append(f"твои ладьи на {', '.join(rooks[:2])} не заперты своими пешками")
    if tac.get("bishop_pair"):
        bits.append("у тебя пара слонов")
    for c in facts.get("changes", []) or []:
        if c.get("factor") == "пространство" and c.get("delta", 0) > 0:
            bits.append(f"ты увеличил пространство ({c['before']} → {c['after']})")
            break

    opp = tac.get("opp_king") or {}
    if opp.get("back_rank"):
        bits.append("король соперника заперт на последней горизонтали")
    elif opp.get("open_files"):
        bits.append("у короля соперника открыты линии " + ", ".join(opp["open_files"]))

    if bits:
        limit = 1 if length == "short" else 2
        text += " " + "; ".join(bits[:limit]) + "."
    if facts.get("opening_left"):
        text += " Это был последний теоретический ход — дальше играешь сам."
    return text
