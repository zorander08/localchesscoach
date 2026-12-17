"""Сводка позиции из проверяемых chess facts; без LLM и скрытых выводов."""
from __future__ import annotations

import chess

from . import facts as F
from .coach import position_hint_facts


_PHASE_RU = {"opening": "дебют", "middlegame": "миттельшпиль", "endgame": "эндшпиль"}


def candidate_options(board: chess.Board, analysis) -> list[dict]:
    """SAN/PV/оценка и только непосредственно подтверждённые тактические метки."""
    out = []
    for line in analysis.lines[:3]:
        if not line.pv or line.pv[0] not in board.legal_moves:
            continue
        cur = board.copy(stack=False)
        sans = []
        for move in line.pv[:4]:
            if move not in cur.legal_moves:
                break
            sans.append(cur.san(move))
            cur.push(move)
        annotations = F.annotate_pv(board, line.pv, limit=1)
        tags = (annotations[0].get("tags") or []) if annotations else []
        if line.mate is not None:
            mating = board.turn if line.mate > 0 else not board.turn
            score = f"мат в {abs(line.mate)} в пользу {'белых' if mating == chess.WHITE else 'чёрных'}"
        else:
            score = f"{line.score_cp / 100:+.2f} пешки"
        out.append({
            "move": board.san(line.pv[0]),
            "uci": line.pv[0].uci(),
            "line": " ".join(sans),
            "eval": score,
            "reason": "; ".join(tags),
        })
    return out


def position_overview(board: chess.Board, evaluation: str, candidates: list[dict]) -> str:
    """Понятный скан: оценка, материал, тактика, король/пешки, планы-кандидаты.

    Тексты описывают только вычисленные признаки; это не претендует на полный
    стратегический диагноз и не выводит план лишь из одной числовой метрики.
    """
    side = "белых" if board.turn == chess.WHITE else "чёрных"
    material = F.material(board)
    diff = material["diff"] / 100
    if abs(diff) < 0.5:
        material_text = "примерно равен"
    elif diff > 0:
        material_text = f"у белых примерно на {diff:.1f} пешки больше"
    else:
        material_text = f"у чёрных примерно на {abs(diff):.1f} пешки больше"

    facts = position_hint_facts(board)
    threats = facts["threats_against_me"][:2]
    targets = facts["loose_opponent"][:2]
    urgent = (
        "сразу под ударом " + ", ".join(f"{x['piece']} на {x['square']}" for x in threats)
        if threats else "явного выгодного взятия твоих фигур этим сканером не найдено"
    )
    targets_text = (
        "у соперника под боем " + ", ".join(f"{x['piece']} на {x['square']}" for x in targets)
        if targets else "немедленной материальной цели по детектору не найдено"
    )

    pawns = F.pawn_structure(board, board.turn)
    pawn_notes = []
    if pawns["isolated"]:
        pawn_notes.append(f"изолированных пешек: {pawns['isolated']}")
    if pawns["doubled"]:
        pawn_notes.append(f"сдвоенных пешечных вертикалей: {pawns['doubled']}")
    if pawns["passed"]:
        pawn_notes.append(f"проходных пешек: {pawns['passed']}")
    pawn_text = ", ".join(pawn_notes) if pawn_notes else "грубых изолированных/сдвоенных пешечных признаков нет"

    king = F.king_safety(board, board.turn)
    king_notes = []
    if king["back_rank"]:
        king_notes.append("есть риск последней горизонтали")
    if king["open_files"]:
        king_notes.append("открытые линии рядом с королём: " + ", ".join(king["open_files"]))
    king_text = "; ".join(king_notes) if king_notes else "проверка не отметила слабость последней горизонтали или открытых линий у короля"

    lines = [
        f"Сейчас ход {side}; оценка движка {evaluation}.",
        f"Материал: {material_text}.",
        f"Немедленные угрозы: {urgent}.",
        f"Цели для тебя: {targets_text}.",
        f"Структура твоих пешек: {pawn_text}.",
        f"Король: {king_text}.",
    ]
    if candidates:
        lines.append(
            f"Кандидаты Stockfish ({len(candidates)}): ниже короткие линии PV; "
            "тактические метки показываются только при прямом подтверждении линии."
        )
    lines.append("Учебная проверка: сначала перечисли все шахи, затем взятия, затем прямые угрозы; после каждого кандидата найди лучший ответ соперника. Скан фактов не заменяет этот расчёт.")
    return "\n".join(lines)
