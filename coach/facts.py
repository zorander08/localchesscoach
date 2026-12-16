"""Детерминированное извлечение шахматных фактов.

Здесь нет ИИ и нет догадок: только правила шахмат и арифметика по доске.
Именно этот модуль делает тренера честным — LLM потом лишь пересказывает эти факты.
"""
from __future__ import annotations

import chess

VAL = {
    chess.PAWN: 100,
    chess.KNIGHT: 320,
    chess.BISHOP: 330,
    chess.ROOK: 500,
    chess.QUEEN: 900,
    chess.KING: 20000,
}

PIECE_RU = {
    chess.PAWN: "пешка",
    chess.KNIGHT: "конь",
    chess.BISHOP: "слон",
    chess.ROOK: "ладья",
    chess.QUEEN: "ферзь",
    chess.KING: "король",
}

PIECE_ACC = {
    chess.PAWN: "пешку",
    chess.KNIGHT: "коня",
    chess.BISHOP: "слона",
    chess.ROOK: "ладью",
    chess.QUEEN: "ферзя",
    chess.KING: "короля",
}

CENTER = [chess.D4, chess.E4, chess.D5, chess.E5]


# ---------------------------------------------------------------- SEE ------
def _see_minimax(board: chess.Board, sq: int, depth: int = 0) -> int:
    """Сколько материала может выиграть сторона, чей ход, забирая на поле sq."""
    if depth > 8:
        return 0
    caps = [m for m in board.legal_moves if m.to_square == sq and board.is_capture(m)]
    if not caps:
        return 0
    best = 0
    victim = board.piece_at(sq)
    for m in caps:
        gain = VAL[board.piece_at(m.from_square).piece_type]
        if victim is not None:
            gain = VAL[victim.piece_type]
        board.push(m)
        best = max(best, gain - _see_minimax(board, sq, depth + 1))
        board.pop()
    return best


def see(board: chess.Board, move: chess.Move) -> int:
    """Static exchange evaluation в сантипешках для стороны, делающей ход."""
    if not board.is_capture(move):
        return 0
    b = board.copy(stack=False)
    victim = b.piece_at(move.to_square)
    gain = VAL[victim.piece_type] if victim else VAL[chess.PAWN]
    b.push(move)
    return gain - _see_minimax(b, move.to_square)


# ------------------------------------------------------- висячие фигуры ----
def best_capture_on(board: chess.Board, sq: int) -> int:
    """Максимальный чистый выигрыш (в сантипешках) при взятии на поле sq."""
    best = 0
    for m in board.legal_moves:
        if m.to_square == sq and board.is_capture(m):
            best = max(best, see(board, m))
    return best


def loose_pieces(board: chess.Board, color: chess.Color) -> list[dict]:
    """Фигуры `color`, которые соперник может забрать с выгодой прямо сейчас."""
    out: list[dict] = []
    if board.turn == color:
        return out  # для такой проверки ход должен быть у соперника
    for sq, piece in board.piece_map().items():
        if piece.color != color or piece.piece_type == chess.KING:
            continue
        gain = best_capture_on(board, sq)
        if gain >= 100:
            out.append(
                {
                    "square": chess.square_name(sq),
                    "piece": PIECE_RU[piece.piece_type],
                    "piece_acc": PIECE_ACC[piece.piece_type],
                    "gain_pawns": round(gain / 100, 2),
                    "defended": bool(board.attackers(color, sq)),
                }
            )
    out.sort(key=lambda x: -x["gain_pawns"])
    return out


def threats_against(board: chess.Board, color: chess.Color) -> list[dict]:
    """Что соперник угрожает забрать у `color` на следующем ходу.

    В отличие от loose_pieces, работает и когда ход сейчас у `color`:
    мы мысленно передаём ход сопернику.
    """
    b = board.copy(stack=False)
    b.turn = not color
    return loose_pieces(b, color)


# ------------------------------------------------------------ мотивы ------
def fork_targets(board: chess.Board, color: chess.Color, sq: int) -> list[str]:
    """Вилка: фигура `color` с поля sq бьёт 2+ ценные фигуры соперника."""
    piece = board.piece_at(sq)
    if piece is None:
        return []
    targets = []
    for t in board.attacks(sq):
        victim = board.piece_at(t)
        if victim is None or victim.color == color:
            continue
        if victim.piece_type == chess.KING or VAL[victim.piece_type] >= VAL[piece.piece_type]:
            targets.append(f"{PIECE_ACC[victim.piece_type]} {chess.square_name(t)}")
    return targets if len(targets) >= 2 else []


def _pinned_squares(board: chess.Board, color: chess.Color) -> set[int]:
    return {
        sq
        for sq, p in board.piece_map().items()
        if p.color == color and p.piece_type != chess.KING and board.is_pinned(color, sq)
    }


def new_pins(board_before: chess.Board, board_after: chess.Board, color: chess.Color) -> list[str]:
    """Появившиеся связки фигур `color`."""
    before = _pinned_squares(board_before, color)
    after = _pinned_squares(board_after, color)
    return [
        f"{PIECE_RU[board_after.piece_at(sq).piece_type]} {chess.square_name(sq)}"
        for sq in sorted(after - before)
        if board_after.piece_at(sq)
    ]


# ------------------------------------------------- перегрузка защиты ------
def overloaded_defenders(board: chess.Board, color: chess.Color) -> list[dict]:
    """Фигуры `color`, которые в одиночку держат две и более атакованные фигуры.

    Это «перегрузка»: стоит убрать/отвлечь одну такую фигуру — и вторая
    защищённая цель сразу теряется. Чистая арифметика по атакам, без догадок.
    """
    enemy = not color
    only_defender: dict[int, list[int]] = {}
    for sq, p in board.piece_map().items():
        if p.color != color or p.piece_type == chess.KING:
            continue
        if not board.attackers(enemy, sq):
            continue
        defenders = {d for d in board.attackers(color, sq) if d != sq}
        if len(defenders) == 1:
            only_defender.setdefault(next(iter(defenders)), []).append(sq)

    out: list[dict] = []
    for square, targets in only_defender.items():
        if len(targets) < 2:
            continue
        guard = board.piece_at(square)
        if guard is None:
            continue
        out.append(
            {
                "square": chess.square_name(square),
                "piece": PIECE_RU[guard.piece_type],
                "piece_acc": PIECE_ACC[guard.piece_type],
                "targets": [
                    f"{PIECE_RU[board.piece_at(t).piece_type]} {chess.square_name(t)}"
                    for t in sorted(targets)
                    if board.piece_at(t)
                ],
            }
        )
    return out


# ------------------------------------------------------- рентген ----------
RAYS = {
    chess.BISHOP: ((1, 1), (1, -1), (-1, 1), (-1, -1)),
    chess.ROOK: ((1, 0), (-1, 0), (0, 1), (0, -1)),
    chess.QUEEN: ((1, 1), (1, -1), (-1, 1), (-1, -1), (1, 0), (-1, 0), (0, 1), (0, -1)),
}


def xray_attacks(board: chess.Board, color: chess.Color) -> list[dict]:
    """Рентген: фигура соперника бьёт сквозь стоящую на линии фигуру."""
    enemy = not color
    out: list[dict] = []
    for sq, p in board.piece_map().items():
        if p.color != enemy or p.piece_type not in RAYS:
            continue
        for df, dr in RAYS[p.piece_type]:
            f, r = chess.square_file(sq) + df, chess.square_rank(sq) + dr
            blocker: tuple[int, chess.Piece] | None = None
            while 0 <= f <= 7 and 0 <= r <= 7:
                s = chess.square(f, r)
                q = board.piece_at(s)
                if q is not None:
                    if blocker is None:
                        blocker = (s, q)
                    else:
                        if q.color == color and VAL[q.piece_type] >= VAL[chess.KNIGHT]:
                            out.append(
                                {
                                    "attacker": f"{PIECE_RU[p.piece_type]} {chess.square_name(sq)}",
                                    "through": f"{PIECE_ACC[blocker[1].piece_type]} {chess.square_name(blocker[0])}",
                                    "target": f"{PIECE_ACC[q.piece_type]} {chess.square_name(s)}",
                                    "square": chess.square_name(s),
                                }
                            )
                        break
                f += df
                r += dr
    return out


# ------------------------------------------------- вскрытое нападение -----
def discovered_attack(
    board_before: chess.Board, board_after: chess.Board, color: chess.Color
) -> list[dict]:
    """Ход открыл линию: фигура, которая не двигалась, получила новую цель."""
    moved_to = None
    if board_after.move_stack:
        moved_to = board_after.move_stack[-1].to_square
    out: list[dict] = []
    for sq, p in board_after.piece_map().items():
        if p.color != color or p.piece_type in (chess.PAWN, chess.KING):
            continue
        if sq == moved_to:
            continue  # это и есть сходившая фигура, не «вскрытие»
        before_piece = board_before.piece_at(sq)
        if before_piece is None or before_piece.piece_type != p.piece_type:
            continue
        new_targets = []
        for t in board_after.attacks(sq) - board_before.attacks(sq):
            victim = board_after.piece_at(t)
            if victim is not None and victim.color != color and VAL[victim.piece_type] >= VAL[chess.KNIGHT]:
                new_targets.append(f"{PIECE_RU[victim.piece_type]} {chess.square_name(t)}")
        if new_targets:
            out.append(
                {
                    "piece": f"{PIECE_RU[p.piece_type]} {chess.square_name(sq)}",
                    "targets": new_targets[:3],
                }
            )
    return out


# ------------------------------------------------------ король и пешки -----
def king_shield(board: chess.Board, color: chess.Color) -> dict:
    king = board.king(color)
    if king is None:
        return {"shield": 0, "open_files": [], "castled": False}
    kf, kr = chess.square_file(king), chess.square_rank(king)
    direction = 1 if color == chess.WHITE else -1
    files = [f for f in (kf - 1, kf, kf + 1) if 0 <= f <= 7]
    shield = 0
    open_files = []
    for f in files:
        own = False
        for dr in (1, 2):
            r = kr + dr * direction
            if 0 <= r <= 7 and board.piece_at(chess.square(f, r)) == chess.Piece(chess.PAWN, color):
                own = True
                shield += 1
                break
        if not own:
            open_files.append(chess.FILE_NAMES[f])
    return {
        "shield": shield,
        "open_files": open_files,
        "castled": kf in (2, 6) and kr in (0, 7),
    }


def back_rank_weakness(board: chess.Board, color: chess.Color) -> dict:
    """Слабость последней горизонтали: король на родной линии, форточки нет,
    и уйти с линии ему некуда (проверяем реальные ходы короля), а у соперника
    есть ладья или ферзь, которым эта линия доступна.
    """
    king = board.king(color)
    if king is None:
        return {"weak": False, "luft": False}
    home = 0 if color == chess.WHITE else 7
    fwd = 1 if color == chess.WHITE else -1
    if chess.square_rank(king) != home:
        return {"weak": False, "luft": False}
    kf = chess.square_file(king)
    luft = any(
        board.piece_at(chess.square(f, home + fwd)) is None
        for f in (kf - 1, kf, kf + 1)
        if 0 <= f <= 7
    )
    # куда король реально может уйти, если дать ему ход
    b = board.copy(stack=False)
    b.turn = color
    escapes = [m for m in b.legal_moves if m.from_square == king]
    # реальная угроза: тяжёлая фигура соперника уже простреливает последнюю горизонталь
    enemy = not color
    home_rank = 0 if color == chess.WHITE else 7
    home_squares = {chess.square(f, home_rank) for f in range(8)}
    heavy_threat = False
    for sq in set(board.pieces(chess.ROOK, enemy)) | set(board.pieces(chess.QUEEN, enemy)):
        if board.attacks(sq) & home_squares:
            heavy_threat = True
            break
    weak = (not luft) and (not escapes) and heavy_threat
    return {"weak": weak, "luft": luft}


def king_safety(board: chess.Board, color: chess.Color) -> dict:
    shield = king_shield(board, color)
    back = back_rank_weakness(board, color)
    return {
        "castled": shield["castled"],
        "shield": shield["shield"],
        "open_files": shield["open_files"],
        "back_rank": back["weak"],
        "luft": back["luft"],
    }


def pawn_structure(board: chess.Board, color: chess.Color) -> dict:
    pawns = list(board.pieces(chess.PAWN, color))
    files = [chess.square_file(sq) for sq in pawns]
    doubled = sum(1 for f in set(files) if files.count(f) > 1)
    isolated = 0
    passed = 0
    for sq in pawns:
        f = chess.square_file(sq)
        if not any(abs(f - g) == 1 for g in files):
            isolated += 1
        if is_passed(board, sq, color):
            passed += 1
    return {"doubled": doubled, "isolated": isolated, "passed": passed, "count": len(pawns)}


def is_passed(board: chess.Board, sq: int, color: chess.Color) -> bool:
    f, r = chess.square_file(sq), chess.square_rank(sq)
    enemy = not color
    ranks = range(r + 1, 8) if color == chess.WHITE else range(0, r)
    for ef in (f - 1, f, f + 1):
        if not 0 <= ef <= 7:
            continue
        for er in ranks:
            p = board.piece_at(chess.square(ef, er))
            if p and p.color == enemy and p.piece_type == chess.PAWN:
                return False
    return True


def _is_light(sq: int) -> bool:
    return (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1


def bad_bishops(board: chess.Board, color: chess.Color) -> int:
    pawns = list(board.pieces(chess.PAWN, color))
    bad = 0
    for bsq in board.pieces(chess.BISHOP, color):
        light = _is_light(bsq)
        same = sum(1 for p in pawns if _is_light(p) == light)
        if pawns and same / len(pawns) >= 0.6:
            bad += 1
    return bad


def center_control(board: chess.Board, color: chess.Color) -> int:
    score = 0
    for sq in CENTER:
        score += len(board.attackers(color, sq))
        p = board.piece_at(sq)
        if p and p.color == color:
            score += 1
    return score


def mobility(board: chess.Board, color: chess.Color) -> int:
    total = 0
    for sq, p in board.piece_map().items():
        if p.color == color and p.piece_type not in (chess.PAWN, chess.KING):
            total += len(board.attacks(sq))
    return total


def development(board: chess.Board, color: chess.Color) -> int:
    """Сколько коней и слонов уведено с начальных полей."""
    home = (
        {chess.B1, chess.G1, chess.C1, chess.F1}
        if color == chess.WHITE
        else {chess.B8, chess.G8, chess.C8, chess.F8}
    )
    minors = list(board.pieces(chess.KNIGHT, color)) + list(board.pieces(chess.BISHOP, color))
    return sum(1 for sq in minors if sq not in home)


# ------------------------------------------- слабые поля и пространство -
def weak_squares(board: chess.Board, color: chess.Color) -> list[str]:
    """Пустые поля около короля и в центре своей половины, которые пешка уже не прикрывает.

    Это «дыры» в пешечном прикрытии: соперник может занять такое поле
    фигурой, а выбить её оттуда своей пешкой уже не получится. Поле
    ещё может прикрыть пешка на соседней вертикали, стоящая позади него
    (она в принципе может подняться на нужную горизонталь). Если таких
    пешек нет — соседи уже ушли вперёд или их нет вовсе, — поле уже
    не защищается пешками. Для краткости смотрим только поля, соседние
    с королём, и центральные поля своей половины (белым — до 4-й
    горизонтали, чёрным — от 5-й).
    """
    pawns = [
        (chess.square_file(sq), chess.square_rank(sq))
        for sq in board.pieces(chess.PAWN, color)
    ]

    def pawn_behind(sq: int) -> bool:
        file, rank = chess.square_file(sq), chess.square_rank(sq)
        for pawn_file, pawn_rank in pawns:
            if abs(pawn_file - file) != 1:
                continue
            if color == chess.WHITE and pawn_rank < rank:
                return True
            if color == chess.BLACK and pawn_rank > rank:
                return True
        return False

    candidates: set[int] = set()
    king = board.king(color)
    if king is not None:
        candidates.update(board.attacks(king))
    for sq in CENTER:
        rank = chess.square_rank(sq)
        if color == chess.WHITE and rank <= 3:
            candidates.add(sq)
        elif color == chess.BLACK and rank >= 4:
            candidates.add(sq)
    return sorted(
        chess.square_name(sq)
        for sq in candidates
        if board.piece_at(sq) is None and not pawn_behind(sq)
    )


def bishop_pair(board: chess.Board, color: chess.Color) -> bool:
    """Есть ли у стороны пара слонов (два слона или больше)."""
    return len(board.pieces(chess.BISHOP, color)) >= 2


def rook_open_files(board: chess.Board, color: chess.Color) -> list[str]:
    """Ладьи `color` на открытых и полуоткрытых для неё вертикалях.

    Вертикаль считается открытой, если на ней нет пешек вовсе, и
    полуоткрытой, если на ней нет своих пешек (чужие пешки допустимы).
    Возвращаем поля самих ладей, отсортированные по названию поля.
    """
    own_pawn_files = {chess.square_file(sq) for sq in board.pieces(chess.PAWN, color)}
    return sorted(
        chess.square_name(sq)
        for sq in board.pieces(chess.ROOK, color)
        if chess.square_file(sq) not in own_pawn_files
    )


def passed_pawns_advanced(board: chess.Board, color: chess.Color) -> list[dict]:
    """Проходные пешки `color`, ушедшие дальше четвёртой своей горизонтали.

    Для белых это пешки на 4-й горизонтали и выше, для чёрных — на 5-й
    и ниже по доске (зеркально). Проходные пешки, ещё стоящие у своего
    лагеря, сюда не попадают — они пока не «продвинутые».
    """
    out: list[dict] = []
    for sq in board.pieces(chess.PAWN, color):
        if not is_passed(board, sq, color):
            continue
        rank = chess.square_rank(sq) + 1
        if color == chess.WHITE and rank < 4:
            continue
        if color == chess.BLACK and rank > 5:
            continue
        out.append({"square": chess.square_name(sq), "rank": rank})
    out.sort(key=lambda x: x["square"])
    return out


def trapped_pieces(board: chess.Board, color: chess.Color) -> list[dict]:
    """Фигуры `color` (кроме короля и пешек) под ударом почти без отступления.

    Фигура попадает в список, если соперник её бьёт, а безопасных полей
    для отступления у неё ноль или одно. Безопасное поле — клетка, куда
    фигура ходит (свои фигуры там не стоят) и которую не бьёт соперник.
    """
    enemy = not color
    out: list[dict] = []
    for sq, piece in board.piece_map().items():
        if piece.color != color or piece.piece_type in (chess.KING, chess.PAWN):
            continue
        if not board.attackers(enemy, sq):
            continue
        safe = [
            chess.square_name(t)
            for t in board.attacks(sq)
            if not (board.piece_at(t) is not None and board.piece_at(t).color == color)
            and not board.attackers(enemy, t)
        ]
        if len(safe) <= 1:
            out.append(
                {
                    "square": chess.square_name(sq),
                    "piece": PIECE_RU[piece.piece_type],
                    "piece_acc": PIECE_ACC[piece.piece_type],
                    "safe_squares": sorted(safe),
                    "safe_count": len(safe),
                }
            )
    out.sort(key=lambda x: (x["safe_count"], x["square"]))
    return out


def space_advantage(board: chess.Board, color: chess.Color) -> int:
    """Сколько полей от своего края до своих пешек, максимум до 4-й своей горизонтали.

    По каждой вертикали берём самую продвинутую свою пешку и считаем
    клетки от своего края до неё включительно, но не дальше четвёртой
    горизонтали от своего края: для белых — до 4-й, для чёрных — до 5-й.
    Вертикали без своих пешек не считаются. Чем дальше ушли пешки,
    тем больше у тебя пространства за ними.
    """
    best_by_file: dict[int, int] = {}
    for sq in board.pieces(chess.PAWN, color):
        rank = chess.square_rank(sq)
        depth = rank + 1 if color == chess.WHITE else 8 - rank
        depth = min(depth, 4)
        file = chess.square_file(sq)
        best_by_file[file] = max(best_by_file.get(file, 0), depth)
    return sum(best_by_file.values())


def king_attackers(board: chess.Board, color: chess.Color) -> int:
    """Сколько разных фигур соперника бьют клетки вокруг короля."""
    king = board.king(color)
    if king is None:
        return 0
    enemy = not color
    zone = chess.SquareSet(chess.BB_KING_ATTACKS[king])
    attackers: set[int] = set()
    for sq in zone:
        attackers.update(board.attackers(enemy, sq))
    return len(attackers)


def material(board: chess.Board) -> dict:
    w = sum(VAL[p.piece_type] for p in board.piece_map().values() if p.color == chess.WHITE and p.piece_type != chess.KING)
    b = sum(VAL[p.piece_type] for p in board.piece_map().values() if p.color == chess.BLACK and p.piece_type != chess.KING)
    return {"white": w, "black": b, "diff": w - b}


def phase(board: chess.Board) -> str:
    mat = sum(VAL[p.piece_type] for p in board.piece_map().values() if p.piece_type not in (chess.PAWN, chess.KING))
    if mat >= 6000:
        return "opening" if board.fullmove_number <= 10 else "middlegame"
    if mat >= 2000:
        return "middlegame"
    return "endgame"


# --------------------------------------------------------- метрики --------
def metrics(board: chess.Board, color: chess.Color) -> dict:
    ks = king_shield(board, color)
    ps = pawn_structure(board, color)
    mat = material(board)
    mine = mat["white"] if color == chess.WHITE else mat["black"]
    theirs = mat["black"] if color == chess.WHITE else mat["white"]
    return {
        "material": round((mine - theirs) / 100, 2),
        "king_shield": ks["shield"],
        "king_open_files": len(ks["open_files"]),
        "castled": ks["castled"],
        "doubled": ps["doubled"],
        "isolated": ps["isolated"],
        "passed": ps["passed"],
        "bad_bishops": bad_bishops(board, color),
        "center": center_control(board, color),
        "mobility": mobility(board, color),
        "development": development(board, color),
        "king_attack": king_attackers(board, color),
        "weak_squares": len(weak_squares(board, color)),
        "bishop_pair": int(bishop_pair(board, color)),
        "rook_open_files": len(rook_open_files(board, color)),
        "passed_pawns_advanced": len(passed_pawns_advanced(board, color)),
        "trapped_pieces": len(trapped_pieces(board, color)),
        "space_advantage": space_advantage(board, color),
    }


LABELS = {
    "king_shield": "пешечное прикрытие короля",
    "king_open_files": "открытые линии у короля",
    "doubled": "сдвоенные пешки",
    "isolated": "изолированные пешки",
    "passed": "проходные пешки",
    "bad_bishops": "плохие слоны",
    "center": "контроль центра",
    "mobility": "активность фигур",
    "development": "развитие фигур",
    "king_attack": "давление на короля",
    "weak_squares": "слабые поля",
    "bishop_pair": "пара слонов",
    "rook_open_files": "открытые линии",
    "passed_pawns_advanced": "продвинутые проходные пешки",
    "trapped_pieces": "застрявшие фигуры",
    "space_advantage": "пространство",
}


def diff_metrics(before: dict, after: dict, min_delta: int = 1) -> list[dict]:
    """Что изменилось в позиции с точки зрения сделавшего ход."""
    out = []
    for key, label in LABELS.items():
        if key not in before:
            continue
        d = after[key] - before[key]
        if abs(d) >= min_delta:
            out.append({"factor": label, "delta": d, "before": before[key], "after": after[key]})
    return out


# ------------------------------------------- аннотация линии движка -------
def annotate_pv(board: chess.Board, pv: list[chess.Move], limit: int = 6) -> list[dict]:
    """Раскладываем линию движка на понятные события."""
    b = board.copy(stack=False)
    out = []
    for i, move in enumerate(pv[:limit]):
        if move not in b.legal_moves:
            break
        san = b.san(move)
        tags: list[str] = []
        capture_gain = see(b, move) if b.is_capture(move) else 0
        mover = b.piece_at(move.from_square)
        defender = not mover.color if mover else b.turn
        # если сторона под шахом, она обязана отвечать на шах — «угрозы» считать нельзя
        in_check = b.is_check()
        pre = set() if in_check else {t["square"] for t in threats_against(b, defender)}
        if b.is_capture(move):
            victim = b.piece_at(move.to_square)
            name = PIECE_ACC[victim.piece_type] if victim else "пешку"
            if capture_gain > 0:
                tags.append(f"выигрывает {name}")
            elif capture_gain == 0:
                tags.append(f"размен на {chess.square_name(move.to_square)}")
            else:
                tags.append(f"жертвует {name}")
        b.push(move)
        if b.is_checkmate():
            tags.append("мат")
        elif b.is_check():
            tags.append("шах")
        fork = fork_targets(b, mover.color if mover else b.turn, move.to_square)
        if fork:
            tags.append("вилка на " + " и ".join(fork))
        if b.is_castling(move):
            tags.append("рокировка")
        # новые угрозы: что появилось из-за этого хода
        if not b.is_game_over() and not in_check:
            new_threats = [t for t in threats_against(b, defender) if t["square"] not in pre][:2]
            if new_threats:
                targets = " и ".join(f"{t['piece_acc']} {t['square']}" for t in new_threats)
                tags.append(f"нападает на {targets}")
        out.append({"ply": i + 1, "san": san, "tags": tags})
        if b.is_game_over():
            break
    return out


# --------------------------------------------------------- FactSheet ------
class FactSheet(dict):
    """Обычный dict, но с гарантией JSON-сериализуемости."""

    def to_json(self) -> str:
        import json

        return json.dumps(self, ensure_ascii=False, indent=2)
