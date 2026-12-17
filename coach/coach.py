"""Оркестратор: движок -> факты -> LLM -> валидация -> текст."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import chess
import chess.pgn

from . import config, facts as F, openings, prompts, template, validator
from .engine import MATE_CP, Analysis, Engine
from .llm import LLM
from .winpct import GOOD as GOOD_GRADES, cp_to_winpct, grade as grade_move


@dataclass
class MoveReport:
    san: str
    grade: str
    winpct_before: float
    winpct_after: float
    eval_pawns: float
    text: str
    facts: dict
    color: str = "white"
    source: str = "template"          # llm | template
    elapsed_ms: int = 0
    forbidden_found: list[str] = field(default_factory=list)

    @property
    def winpct_loss(self) -> float:
        return max(0.0, self.winpct_before - self.winpct_after)


def position_hint_facts(board: chess.Board) -> dict:
    """Факты для подсказки по позиции — только детекторы, без движка и LLM.

    Сторона, чей ход, считается «твоей»: ключи *_opponent — про фигуры
    соперника, которыми ты сейчас можешь воспользоваться, *_me — про то,
    что соперник угрожает тебе. Словарь можно подставить в `hint_motif_text`
    или `template.position_hint` руками в тестах.
    """
    me = board.turn
    opp = not me

    def pinned(color: chess.Color) -> list[dict]:
        out: list[dict] = []
        for sq, piece in sorted(board.piece_map().items()):
            if (
                piece.color == color
                and piece.piece_type != chess.KING
                and board.is_pinned(color, sq)
            ):
                out.append(
                    {
                        "square": chess.square_name(sq),
                        "piece": F.PIECE_RU[piece.piece_type],
                        "piece_acc": F.PIECE_ACC[piece.piece_type],
                    }
                )
        return out

    def forks(color: chess.Color) -> list[dict]:
        out: list[dict] = []
        for sq, piece in sorted(board.piece_map().items()):
            if piece.color != color or piece.piece_type == chess.KING:
                continue
            targets = F.fork_targets(board, color, sq)
            if targets:
                out.append(
                    {
                        "piece": f"{F.PIECE_RU[piece.piece_type]} {chess.square_name(sq)}",
                        "square": chess.square_name(sq),
                        "targets": targets,
                    }
                )
        return out

    checkers: list[dict] = []
    for sq in board.checkers():
        piece = board.piece_at(sq)
        if piece is not None:
            checkers.append(
                {
                    "square": chess.square_name(sq),
                    "piece": F.PIECE_RU[piece.piece_type],
                    "piece_acc": F.PIECE_ACC[piece.piece_type],
                }
            )

    return {
        "in_check": board.is_check(),
        "checkers": checkers,
        "loose_opponent": F.loose_pieces(board, opp),
        "threats_against_me": F.threats_against(board, me),
        "trapped_opponent": F.trapped_pieces(board, opp),
        "trapped_me": F.trapped_pieces(board, me),
        "overloaded_opponent": F.overloaded_defenders(board, opp),
        "overloaded_me": F.overloaded_defenders(board, me),
        "xray_mine": F.xray_attacks(board, opp),
        "xray_against_me": F.xray_attacks(board, me),
        "pins_opponent": pinned(opp),
        "pins_me": pinned(me),
        "forks_mine": forks(me),
        "forks_against_me": forks(opp),
        "weak_squares_opponent": F.weak_squares(board, opp),
        "weak_squares_me": F.weak_squares(board, me),
        "king_opponent": F.king_safety(board, opp),
        "king_me": F.king_safety(board, me),
    }


def hint_motif_text(
    board: chess.Board,
    facts_like: dict | None = None,
    level: int = 1,
    recent=None,
    seed=None,
) -> str:
    """Подсказка уровней 1-2 по позиции, без Stockfish и без конкретного хода.

    Если `facts_like` не дан, факты строятся детерминированно из `board`
    (`position_hint_facts`); уровень 1 — наводящий вопрос, уровень 2 —
    мотив с названной фигурой/полем. Конкретный ход — только уровень 3
    в `Coach.hint_position`.
    """
    if facts_like is None:
        if board.is_game_over():
            return "Ходить некуда: партия окончена."
        facts_like = position_hint_facts(board)
    return template.position_hint(facts_like, level=level, recent=recent, seed=seed)


def engine_hint_text(board: chess.Board, pv, mate: int | None = None) -> str:
    """Уровень 3: сильнейший ход и короткая линия только из PV движка.

    Ходы проверяются на легальность в копии доски; пояснение («что он
    делает») собирается по фактам первой позиции PV (`facts.annotate_pv`
    и `new_pins`), ничего не выдумывается.
    """
    pv = list(pv or [])
    sans: list[str] = []
    cur = board.copy(stack=False)
    for move in pv[:3]:
        if move not in cur.legal_moves:
            break
        sans.append(cur.san(move))
        cur.push(move)
    if not sans:
        return "Движок не видит продолжения (мат или пат)."

    bits: list[str] = []
    annotated = F.annotate_pv(board, pv, limit=1)
    if annotated:
        bits.extend(annotated[0].get("tags") or [])

    after = board.copy(stack=False)
    after.push(pv[0])
    pins = F.new_pins(board, after, not board.turn)
    if pins:
        bits.append(f"появляется связка: {pins[0]}")
    if mate is not None and mate > 0 and "мат" not in bits:
        bits.append(f"линия ведёт к мату в {mate}")

    seen: set[str] = set()
    unique_bits: list[str] = []
    for bit in bits:
        if bit and bit not in seen:
            seen.add(bit)
            unique_bits.append(bit)

    text = f"Сильнейший ход движка — {sans[0]}"
    if len(sans) > 1:
        text += f", линия: {' '.join(sans)}"
    text += "."
    if unique_bits:
        text += " Что он делает: " + "; ".join(unique_bits[:2]) + "."
    return text


class Coach:
    def __init__(
        self,
        engine: Engine | None = None,
        llm: LLM | None = None,
        user_elo: int | None = None,
        multipv: int = 3,
        use_llm: bool = True,
    ):
        self.engine = engine or Engine()
        self.llm = llm if llm is not None else LLM()
        self.user_elo = user_elo or config.USER_ELO
        self.multipv = multipv
        self.use_llm = use_llm and self.llm.enabled
        # последние зачины реплик — для антиповтора в template (максимум 8)
        self._recent_openers: list[str] = []

    # ------------------------------------------------------------------
    def analyse_move(self, board: chess.Board, move: chess.Move, level: int = 3) -> MoveReport:
        t0 = time.perf_counter()
        if move not in board.legal_moves:
            raise ValueError(f"Недопустимый ход {move} в позиции {board.fen()}")

        mover = board.turn
        san = board.san(move)

        a_before = self.engine.analyse(board, multipv=self.multipv)
        after = board.copy(stack=False)
        after.push(move)
        a_after = None
        if not after.is_game_over():
            a_after = self.engine.analyse(after, multipv=self.multipv)

        cp_before = a_before.eval_cp(0)
        cp_after_user = -a_after.eval_cp(0) if a_after else (
            MATE_CP if after.is_checkmate() else 0
        )

        wp_before = cp_to_winpct(cp_before)
        wp_after = cp_to_winpct(cp_after_user)
        loss = max(0.0, wp_before - wp_after)

        best_line = a_before.lines[0] if a_before.lines else None
        best_move = best_line.pv[0] if best_line and best_line.pv else None
        is_best = best_move == move
        grade = grade_move(loss, is_best)
        grade = self._refine_grade(board, move, grade, is_best, a_before, wp_before, wp_after)

        facts = self._build_facts(
            board, move, san, mover, a_before, a_after,
            wp_before=wp_before, wp_after=wp_after,
            cp_before=cp_before, cp_after_user=cp_after_user,
            loss=loss, grade=grade,
        )

        # seed антиповтора: позиция + ход — детерминирован, без random
        seed = f"{board.fen()}|{board.fullmove_number}|{san}"
        text, source = self._narrate(facts, level, grade, seed=seed)

        return MoveReport(
            san=san,
            grade=grade,
            winpct_before=wp_before,
            winpct_after=wp_after,
            eval_pawns=cp_after_user / 100,
            text=text,
            facts=facts,
            color="white" if mover == chess.WHITE else "black",
            source=source,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )

    # ------------------------------------------------------------------
    def _refine_grade(
        self,
        board: chess.Board,
        move: chess.Move,
        grade: str,
        is_best: bool,
        a_before: Analysis,
        wp_before: float,
        wp_after: float,
    ) -> str:
        """Уточняет грейд мотивами: brilliant / great / miss.

        Всё проверяется по фактам, никаких догадок:
        * miss      — был форсированный мат (или выигрыш фигуры) в лучшей линии, а ход его не делает;
        * brilliant  — лучший ход, но ты отдаёшь материал (жертва), и позиция всё равно выигрышная;
        * great      — лучший ход, и второй по силе вариант резко хуже (единственный ход);
        """
        best = a_before.best
        if best is None:
            return grade

        # ход из книги дебютов
        book_after = board.copy(stack=False)
        book_after.push(move)
        opening = openings.lookup(book_after)
        if opening is not None and grade in GOOD_GRADES:
            return "book"

        # упущенный шанс: в лучшей линии был мат в ≤5 или выигрыш ≥3 пешек
        mate_available = best.mate is not None and best.mate > 0 and best.mate <= 5
        big_gain = best.score_cp >= 300
        if not is_best and (mate_available or (big_gain and wp_after < 80)):
            return "miss"

        if not is_best:
            return grade

        # единственный сильный ход?
        if len(a_before.lines) >= 2:
            second = a_before.lines[1].score_cp
            if cp_to_winpct(best.score_cp) - cp_to_winpct(second) >= 12:
                return "great"

        # жертва при выигрышной позиции
        if wp_after >= 60:
            if board.is_capture(move):
                if F.see(board, move) <= -200:
                    return "brilliant"
            else:
                after = board.copy(stack=False)
                after.push(move)
                loose = F.loose_pieces(after, board.turn)
                if loose and loose[0]["gain_pawns"] >= 2:
                    return "brilliant"
        return grade

    # ------------------------------------------------------------------
    def _build_facts(
        self,
        board: chess.Board,
        move: chess.Move,
        san: str,
        mover: chess.Color,
        a_before: Analysis,
        a_after: Analysis | None,
        wp_before: float,
        wp_after: float,
        cp_before: int,
        cp_after_user: int,
        loss: float,
        grade: str,
    ) -> dict:
        after = board.copy(stack=False)
        after.push(move)

        best = a_before.best
        best_san = ""
        best_uci = None
        best_pv_sans: list[str] = []
        if best and best.pv:
            best_uci = best.pv[0].uci()
            cur = board.copy(stack=False)
            for m in best.pv[:5]:
                if m not in cur.legal_moves:
                    break
                best_pv_sans.append(cur.san(m))
                cur.push(m)
            best_san = best_pv_sans[0]

        # Теги лучшей линии: чем именно хорош лучший ход (нападает на ..., шах,
        # мат, вилка). Нужны для человеческого «а надо было вот так».
        best_line_note = (
            F.annotate_pv(board, best.pv[:3], limit=3) if best and best.pv else []
        )

        refut = {"line": [], "eval_pawns": None, "first_uci": None}
        if a_after and a_after.best:
            refut["line"] = F.annotate_pv(after, a_after.best.pv, limit=5)
            refut["eval_pawns"] = round(-a_after.eval_cp(0) / 100, 2)
            if a_after.best.pv:
                refut["first_uci"] = a_after.best.pv[0].uci()
            if a_after.best.mate is not None and a_after.best.mate > 0:
                refut["mate_for_opponent_in"] = a_after.best.mate
        if after.is_checkmate():
            refut["line"] = [{"ply": 1, "san": "#", "tags": ["мат"]}]

        tactics = {
            "loose_after": F.loose_pieces(after, mover)[:3],
            "threats_created": F.loose_pieces(after, not mover)[:3],
            "threats_against": F.threats_against(after, mover)[:3],
            "new_pins": F.new_pins(board, after, not mover),
            "overloaded": F.overloaded_defenders(after, mover)[:2],
            "xray": F.xray_attacks(after, mover)[:2],
            "discovered": F.discovered_attack(board, after, mover)[:2],
            "trapped_pieces": F.trapped_pieces(after, mover)[:2],
            "passed_pawns_advanced": F.passed_pawns_advanced(after, mover)[:2],
            "king": F.king_safety(after, mover),
            "opp_king": F.king_safety(after, not mover),
            "king_attackers": F.king_attackers(after, mover),
            "played_see_pawns": round(F.see(board, move) / 100, 2)
            if board.is_capture(move)
            else 0,
            "still_in_check": after.is_check(),
        }

        changes = F.diff_metrics(
            F.metrics(board, mover), F.metrics(after, mover), min_delta=1
        )

        mb, ma = F.material(board), F.material(after)
        sign = 1 if mover == chess.WHITE else -1
        material_swing = round((ma["diff"] - mb["diff"]) * sign / 100, 2)

        opening_after = openings.lookup(after)
        opening_before = openings.lookup(board)

        facts = {
            "phase": F.phase(board),
            "move_number": board.fullmove_number,
            "side": "белые" if mover == chess.WHITE else "чёрные",
            "user_elo": self.user_elo,
            "played": {
                "san": san,
                "grade": grade,
                "winpct_before": round(wp_before, 1),
                "winpct_after": round(wp_after, 1),
                "winpct_loss": round(loss, 1),
                "eval_before_pawns": round(cp_before / 100, 2),
                "eval_after_pawns": round(cp_after_user / 100, 2),
                # откуда и куда ушёл ход — на них строится причинная цепочка
                "from_square": chess.square_name(move.from_square),
                "to_square": chess.square_name(move.to_square),
                "uci": move.uci(),
            },
            "best": {
                "san": best_san,
                "line": best_pv_sans,
                "uci": best_uci,
                "line_annotated": best_line_note,
            },
            "refutation": refut,
            "tactics": tactics,
            "changes": changes,
            "material_swing": material_swing,
            "opening": opening_after,
            "opening_left": opening_before if opening_after is None else None,
            "structure": F.pawn_structure(after, mover),
            "verdict": {
                "label": template.GRADE_RU.get(grade, grade),
                "tone": "praise" if grade in GOOD_GRADES else "criticize",
            },
            "opponent_reply": (refut["line"][0]["san"] if refut.get("line") else None),
            # список ходов, которые модели разрешено упоминать:
            # сыгранный, лучший и все ходы линий движка из фактов
            "allowed_moves": sorted(
                {
                    x
                    for x in (
                        [san, best_san]
                        + list(best_pv_sans)
                        + [item.get("san", "") for item in refut.get("line", [])]
                    )
                    if x and x != "#"
                }
            ),
        }
        return facts

    # ------------------------------------------------------------------
    def _record_opener(self, text: str) -> None:
        """Запоминает зачин реплики (последние 8) для антиповтора в template."""
        key = template.opener_of(text or "")
        if key:
            recent = getattr(self, "_recent_openers", None)
            if recent is None:
                recent = self._recent_openers = []
            recent.append(key)
            self._recent_openers = recent[-8:]

    def _narrate(
        self, facts: dict, level: int, grade: str, seed: str | None = None
    ) -> tuple[str, str]:
        # 1) офлайн-шаблон (всегда есть); seed/recent — только выбор зачина,
        # факты и ходы от них не зависят
        recent = list(getattr(self, "_recent_openers", []) or [])
        if level <= 2:
            base = template.hint(facts, level=max(1, level), recent=recent, seed=seed)
        elif grade in GOOD_GRADES:
            base = template.praise(facts, recent=recent, seed=seed)
        else:
            base = template.explain(facts, recent=recent, seed=seed)
        self._record_opener(base)

        if not self.use_llm:
            return base, "template"

        tone = facts.get("verdict", {}).get("tone", "criticize")
        # модель имеет право упоминать только те ходы, что уже есть в проверенном черновике
        allowed = {validator.normalize(m) for m in validator.extract(base)}
        allowed_numbers = set(validator.numbers(base))

        def check(t: str) -> list[str]:
            bad = validator.violations(t, allowed) + validator.contradictions(t, tone)
            bad += [f"число {n}" for n in validator.numbers(t) if n not in allowed_numbers]
            bad += [f"новое понятие «{w}»" for w in validator.new_terms(t, base)]
            bad += [f"ход {m}" for m in validator.foreign_moves(t)]
            bad += validator.percent_words(t, base)
            return bad

        draft = base
        text = self.llm.chat(
            prompts.SYSTEM, prompts.user_prompt(facts, level, draft=draft), max_tokens=160
        )
        if not text:
            return base, "template"

        bad = check(text)
        if bad:
            text2 = self.llm.chat(
                prompts.SYSTEM,
                prompts.user_prompt(facts, level, draft=draft)
                + "\n\n"
                + prompts.repair_prompt(facts, text, bad),
                max_tokens=160,
            )
            if text2:
                text = text2
                bad = check(text)

        if bad:
            # модель упорно выдумывает — показываем честный шаблон
            return base, "template"

        return text, "llm"

    def _allowed_set(self, facts: dict) -> set[str]:
        return {validator.normalize(m) for m in facts.get("allowed_moves", []) if m}

    # ------------------------------------------------------------------
    def hint_position(self, board: chess.Board, level: int = 1, include_eval: bool = True) -> str:
        """Подсказка в текущей позиции (до твоего хода), три уровня.

        Уровень 1 — наводящий вопрос без ходов, уровень 2 — мотив и цель
        (фигура/поле и почему), уровень 3 — конкретный ход движка с короткой
        линией и пояснением по фактам. Оценка добавляется только если
        `include_eval` и только из движка.
        """
        if level >= 3:
            a = self.engine.analyse(board, multipv=self.multipv)
            best = a.best
            if best is None or not best.pv:
                return "Движок не видит продолжения (мат или пат)."
            head = (
                f"Оценка {a.eval_cp(0) / 100:+.2f} (твоя точка зрения). "
                if include_eval
                else ""
            )
            return head + engine_hint_text(board, best.pv, mate=best.mate)
        if board.is_game_over():
            return "Движок не видит продолжения (мат или пат)."
        head = ""
        if include_eval:
            a = self.engine.analyse(board, multipv=self.multipv)
            if a.best is None or not a.best.pv:
                return "Движок не видит продолжения (мат или пат)."
            head = f"Оценка {a.eval_cp(0) / 100:+.2f} (твоя точка зрения). "
        motif = hint_motif_text(
            board,
            level=level,
            recent=list(getattr(self, "_recent_openers", []) or []),
            seed=f"position|{board.fen()}|{level}",
        )
        self._record_opener(motif)
        return head + motif

    # ------------------------------------------------------------------
    @staticmethod
    def _save_drill_mistake(fen_before: str, rep: MoveReport, drill_db_path=None) -> None:
        """Кладёт плохой ход в тренажёр ошибок (coach/drill.py).

        Тренажёр опционален: любой сбой базы молча пропускаем, разбор
        партии важнее и не должен из-за этого падать.
        """
        try:
            from . import drill

            best = rep.facts.get("best", {}) if isinstance(rep.facts, dict) else {}
            best_san = best.get("san") or ""
            if not best_san:
                return
            line = best.get("line") or []
            best_line = " ".join(line) if isinstance(line, (list, tuple)) else str(line)
            drill.add_mistake(
                fen_before, rep.san, best_san, best_line, rep.grade,
                db_path=drill_db_path,
            )
        except Exception:
            pass

    def review(self, game: chess.pgn.Game, level: int = 3, only_bad: bool = True,
               on_move=None, only_color: chess.Color | None = None,
               include_drill: bool = True, drill_db_path=None,
               drill_color: chess.Color | None = None) -> list[MoveReport]:
        board = game.board()
        reports: list[MoveReport] = []
        for i, move in enumerate(game.mainline_moves(), start=1):
            if only_color is not None and board.turn != only_color:
                board.push(move)
                continue
            fen_before = board.fen()  # позиция ДО хода — карточка строится по ней
            mover = board.turn
            rep = self.analyse_move(board, move, level=level)
            # только в разборе партии: хорошие ходы в тренажёр не нужны
            save_for_drill = include_drill and (drill_color is None or mover == drill_color)
            if save_for_drill and rep.grade in ("mistake", "blunder", "miss"):
                self._save_drill_mistake(fen_before, rep, drill_db_path=drill_db_path)
            reports.append(rep)
            if on_move:
                on_move(i, board, move, rep)
            elif not only_bad or rep.grade in ("inaccuracy", "mistake", "blunder", "miss"):
                print(self.format_report(board, move, rep))
            board.push(move)
        return reports

    @staticmethod
    def format_report(board: chess.Board, move: chess.Move, rep: MoveReport) -> str:
        from .winpct import GRADE_ICON, GRADE_RU

        num = f"{board.fullmove_number}{'.' if board.turn == chess.WHITE else '...'}"
        icon = GRADE_ICON[rep.grade]
        return (
            f"{num} {rep.san} {icon} {GRADE_RU[rep.grade]} "
            f"({rep.winpct_before:.0f}% → {rep.winpct_after:.0f}%, {rep.source}, {rep.elapsed_ms} мс)\n"
            f"   {rep.text}"
        )
