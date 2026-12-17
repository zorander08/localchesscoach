"""Веб-интерфейс: доска Chessground (как на Lichess) + тренер.

    python -m coach.web      -> http://127.0.0.1:8000
    python -m coach.app      -> отдельное окно (pywebview)

Важно: python-chess и Stockfish не любят, когда их дёргают из разных потоков,
поэтому ВСЯ работа с движком идёт через один выделенный поток (JOBS).
"""
from __future__ import annotations

import io
import json
import queue
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chess
import chess.pgn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import accuracy, config, course, drill, facts as F, lessons, openings, profile, puzzles
from .position_report import candidate_options, position_overview
from .coach import Coach, position_hint_facts
from .engine import Engine, Sparring
from .human import HumanOpponent
from .llm import LLM
from .winpct import cp_to_winpct

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="ChessCoach")

# единственный поток для Stockfish
JOBS = ThreadPoolExecutor(max_workers=1, thread_name_prefix="coach")

SESSION: "Session | None" = None


def session() -> "Session":
    global SESSION
    if SESSION is None:
        SESSION = Session()
    return SESSION


# Сколько задач JOBS отправлено, но ещё не завершено (очередь + исполнение).
# Счётчик нужен /api/hint: занятый поток нельзя «подождать» ещё одной задачей.
_JOBS_LOCK = threading.Lock()
_JOBS_ACTIVE = 0


def _submit(fn):
    """Отправляет задачу в JOBS; завершение уменьшает счётчик активных задач."""
    global _JOBS_ACTIVE
    with _JOBS_LOCK:
        _JOBS_ACTIVE += 1
    try:
        future = JOBS.submit(fn)
    except BaseException:
        with _JOBS_LOCK:
            _JOBS_ACTIVE -= 1
        raise

    def _done(_future) -> None:
        global _JOBS_ACTIVE
        with _JOBS_LOCK:
            _JOBS_ACTIVE -= 1

    future.add_done_callback(_done)
    return future


def _jobs_busy() -> bool:
    """Есть ли в JOBS задача, которая ещё не завершена."""
    with _JOBS_LOCK:
        return _JOBS_ACTIVE > 0


def run(fn):
    """Выполняет fn в потоке движка и возвращает результат."""
    return _submit(fn).result()


class Session:
    def __init__(self) -> None:
        self.engine = Engine()
        self.coach = Coach(engine=self.engine, user_elo=config.USER_ELO, use_llm=False)
        self.board = chess.Board()
        self.human = chess.WHITE
        self.history: list[dict] = []
        self.timeline: list[str] = [self.board.fen()]
        self.last_comment: dict | None = None
        self.arrows: dict = {"best": None, "threat": None}
        self.maia: HumanOpponent | None = None
        self.sparring: Sparring | None = None
        self.imported = False  # партия из PGN: только просмотр и разбор
        self._warm()

    # ------------------------------------------------------------------
    def _warm(self) -> None:
        """Грузит модель в VRAM заранее, чтобы первый разбор не ждал 40 секунд."""
        llm = self.coach.llm

        def go() -> None:
            try:
                llm.chat("Отвечай одним словом.", "Скажи: ок", max_tokens=4)
            except Exception:
                pass

        if getattr(llm, "enabled", False):
            threading.Thread(target=go, daemon=True).start()

    # ------------------------------------------------------------------
    def new(self, color: str, elo: int, use_llm: bool) -> dict:
        self.board = chess.Board()
        self.human = chess.WHITE if color == "white" else chess.BLACK
        self.history = []
        self.timeline = [self.board.fen()]
        self.last_comment = None
        self.arrows = {"best": None, "threat": None}
        self.imported = False
        self.coach.user_elo = elo
        self.coach.use_llm = use_llm and bool(getattr(self.coach.llm, "enabled", False))
        config.OPPONENT_ELO = elo
        return self.state()

    def record(self, san: str, color: str, grade: str | None = None, loss: int | None = None,
               wp: int | None = None) -> None:
        """Добавляет ход в историю и сохраняет позицию после него."""
        uci = self.board.peek().uci() if self.board.move_stack else None
        self.history.append(
            {"san": san, "color": color, "grade": grade, "loss": loss, "uci": uci, "wp": wp}
        )
        self.timeline.append(self.board.fen())

    def captured(self) -> dict:
        """Что съедено каждой стороной (по истории ходов, точно)."""
        b = chess.Board()
        taken: dict[bool, list[str]] = {chess.WHITE: [], chess.BLACK: []}
        for m in self.board.move_stack:
            if b.is_capture(m):
                victim = b.piece_at(m.to_square)
                if victim is None:  # взятие на проходе
                    victim = chess.Piece(chess.PAWN, not b.turn)
                taken[b.turn].append(victim.symbol().lower())
            b.push(m)
        order = "qrbnp"

        def sort_key(s: str) -> int:
            return order.index(s) if s in order else 9

        return {
            "white": sorted(taken[chess.WHITE], key=sort_key),
            "black": sorted(taken[chess.BLACK], key=sort_key),
        }

    def opponent_move(self) -> chess.Move:
        if config.OPPONENT.lower() == "maia":
            if self.maia is None:
                try:
                    self.maia = HumanOpponent(elo=config.OPPONENT_ELO)
                except Exception:
                    self.maia = None
            if self.maia is not None:
                return self.maia.move(self.board)
        if self.sparring is None or self.sparring.elo != config.OPPONENT_ELO:
            if self.sparring is not None:
                self.sparring.close()
            self.sparring = Sparring(elo=config.OPPONENT_ELO)
        return self.sparring.move(self.board)

    def close(self) -> None:
        for obj in (self.engine, self.sparring, self.maia):
            try:
                if obj is not None:
                    obj.close()
            except Exception:
                pass

    # ------------------------------------------------------------------
    def state(self, **extra) -> dict:
        # Шкала оценки — интерактивная: multipv=1 и быстрая глубина.
        # Stockfish рекомендует оставлять MultiPV=1 ради производительности
        # (https://github.com/official-stockfish/Stockfish/wiki/UCI-Protocol-and-Stockfish-Commands);
        # полная SF_DEPTH остаётся за ходом тренера и разбором.
        a = self.engine.analyse(self.board, multipv=1, depth=config.SF_QUICK_DEPTH)
        ev = a.eval_cp(0)
        white_cp = ev if self.board.turn == chess.WHITE else -ev
        mate = a.best.mate if a.best else None
        if mate is not None and self.board.turn != chess.WHITE:
            mate = -mate
        over = self.board.is_game_over(claim_draw=True)
        last = self.board.peek().uci() if self.board.move_stack else None
        data = {
            "fen": self.board.fen(),
            "turn": "white" if self.board.turn == chess.WHITE else "black",
            "human": "white" if self.human == chess.WHITE else "black",
            "legal": [m.uci() for m in self.board.legal_moves],
            "eval": round(white_cp / 100, 2),
            "mate": mate,
            "winpct_white": round(cp_to_winpct(white_cp), 1),
            "material": F.material(self.board),
            "captured": self.captured(),
            "opening": openings.lookup(self.board),
            "check": self.board.is_check(),
            "last_move": last,
            "moves": self.history,
            "timeline": self.timeline,
            "coach": self.last_comment,
            "arrows": self.arrows,
            "game_over": over,
            "result": self.board.result(claim_draw=True) if over else None,
            "llm": bool(self.coach.use_llm),
            "imported": bool(getattr(self, "imported", False)),
            "last_error": getattr(self.coach.llm, "last_error", None),
        }
        data.update(extra)
        return data


# ---------------------------------------------------------------- schemas
class NewGame(BaseModel):
    color: str = "white"
    elo: int = 1400
    use_llm: bool = False


class MoveIn(BaseModel):
    uci: str


class PuzzleAnswerIn(BaseModel):
    token: str
    uci: str


class PgnIn(BaseModel):
    """PGN для разбора и сторона, чьи ошибки считаем своими."""

    pgn: str
    side: str = "white"  # white | black


# ----------------------------------------------------------------- routes
PUZZLES = puzzles.PuzzleService(config.DATA_DIR / "puzzles.db")


@app.get("/api/puzzles/next")
def api_puzzles_next(rating_min: int = 0, rating_max: int = 4000, theme: str | None = None) -> dict:
    if rating_min < 0 or rating_max > 4000 or rating_min > rating_max:
        raise HTTPException(status_code=400, detail="Некорректный диапазон рейтинга")
    theme = (theme or "").strip() or None
    item = PUZZLES.next(rating_min, rating_max, theme)
    if item is None:
        message = (
            "Под этот фильтр задач нет. Поменяй диапазон рейтинга или тему."
            if PUZZLES.has_puzzles()
            else "База задач пуста. Запусти python scripts/fetch_puzzles.py."
        )
        return {"empty": True, "message": message}
    return {"empty": False, **item}


@app.post("/api/puzzles/answer")
def api_puzzles_answer(req: PuzzleAnswerIn) -> dict:
    result = PUZZLES.answer(req.token, req.uci)
    if result is None:
        raise HTTPException(status_code=404, detail="Задача не найдена или уже завершена")
    if result.get("error") == "invalid":
        raise HTTPException(status_code=400, detail="Ход должен быть в формате UCI")
    if result.get("error") == "illegal":
        raise HTTPException(status_code=400, detail="Нелегальный ход")
    return result


@app.post("/api/new")
def api_new(req: NewGame) -> dict:
    return run(lambda: session().new(req.color, req.elo, req.use_llm))


@app.post("/api/move")
def api_move(req: MoveIn) -> dict:
    def go() -> dict:
        s = session()
        if s.board.turn != s.human:
            raise HTTPException(409, "сейчас ход соперника")
        try:
            move = chess.Move.from_uci(req.uci)
        except ValueError:
            raise HTTPException(400, "плохой ход")
        if move not in s.board.legal_moves:
            raise HTTPException(400, "нелегальный ход")

        rep = s.coach.analyse_move(s.board, move, level=3)
        san = s.board.san(move)
        s.board.push(move)

        s.record(
            san,
            "white" if s.human == chess.WHITE else "black",
            grade=rep.grade,
            loss=round(rep.winpct_loss),
            wp=round(rep.winpct_after),
        )
        s.last_comment = {
            "text": rep.text,
            "grade": rep.grade,
            "source": rep.source,
            "san": san,
        }
        best = rep.facts.get("best", {}).get("uci")
        refut = rep.facts.get("refutation", {}).get("first_uci")
        s.arrows = {
            "best": best if rep.grade in ("inaccuracy", "mistake", "blunder") else None,
            "threat": refut,
        }
        return s.state(opponent_to_move=not s.board.is_game_over(claim_draw=True))

    return run(go)


@app.post("/api/opponent")
def api_opponent() -> dict:
    def go() -> dict:
        s = session()
        if s.board.is_game_over(claim_draw=True) or s.board.turn == s.human:
            return s.state()
        mv = s.opponent_move()
        san = s.board.san(mv)
        s.board.push(mv)
        s.record(san, "black" if s.human == chess.WHITE else "white")
        return s.state()

    return run(go)


# ------------------------------------------------------------- импорт PGN
def parse_pgn(text: str) -> tuple[chess.Board, list[dict], list[str], dict]:
    """Разбирает PGN в доску, историю, timeline и заголовки для веба.

    Поддерживает и стандартную начальную позицию, и PGN с ``[FEN "..."]``
    (``game.board()`` учитывает её сам). Каждый ход проверяется на легальность
    в текущей позиции; ошибки возвращаются как ``ValueError`` с понятным
    русским текстом — обработчик превращает их в HTTP 400, а не в 500.
    """
    raw = (text or "").strip().lstrip("\ufeff")
    if not raw:
        raise ValueError("Пустой PGN — вставь партию или выбери файл.")
    try:
        game = chess.pgn.read_game(io.StringIO(raw))
    except Exception as exc:
        raise ValueError(f"Не получилось прочитать PGN: {exc}") from exc
    if game is None:
        raise ValueError("Не получилось разобрать PGN: проверь текст партии.")
    if game.errors:
        # python-chess на нелегальном ходе записывает ошибку и молча обрывает
        # вариант — без этой проверки пользователь получил бы обрезанную партию.
        raise ValueError(f"Ошибка в PGN: {game.errors[0]}")
    try:
        moves = list(game.mainline_moves())
    except Exception as exc:
        raise ValueError(f"Не получилось прочитать ходы PGN: {exc}") from exc
    if not moves:
        raise ValueError("В PGN нет ходов — нужна хотя бы одна партия с ходами.")

    board = game.board()
    history: list[dict] = []
    timeline = [board.fen()]
    for i, move in enumerate(moves, start=1):
        if move not in board.legal_moves:
            raise ValueError(f"Нелегальный ход в PGN (ход {i}): {move.uci()}.")
        san = board.san(move)
        color = "white" if board.turn == chess.WHITE else "black"
        board.push(move)
        history.append(
            {
                "san": san,
                "color": color,
                "grade": None,
                "loss": None,
                "uci": move.uci(),
                "wp": None,
            }
        )
        timeline.append(board.fen())
    headers = {
        key: str(game.headers.get(key, ""))
        for key in ("Event", "Site", "Date", "White", "Black", "Result")
    }
    return board, history, timeline, headers


@app.post("/api/pgn")
def api_pgn(req: PgnIn) -> dict:
    """Загружает PGN как текущую партию: дальше её разбирает /api/review/stream.

    Партия из PGN — только просмотр и разбор (``imported=True``): ходы за неё
    не принимаются, а «Новая партия» просто начинает обычную игру. Разбор
    идёт в потоке JOBS, как и для сыгранной партии, и сохраняет ошибки
    выбранной стороны в тренажёр.
    """
    try:
        board, history, timeline, headers = parse_pgn(req.pgn)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    def go() -> dict:
        s = session()
        side = str(req.side or "white").strip().lower()
        s.board = board
        s.human = chess.BLACK if side in ("black", "b", "чёрные", "черные") else chess.WHITE
        s.history = history
        s.timeline = timeline
        s.last_comment = None
        s.arrows = {"best": None, "threat": None}
        s.imported = True
        return s.state(imported=True, pgn_headers=headers)

    return run(go)


@app.post("/api/hint")
def api_hint(level: int = 1) -> dict:
    # Поток JOBS занят (идёт разбор): не ставим задачу в очередь за ним,
    # а сразу отвечаем по фактам без движка и помечаем partial — UI не покажет стрелку.
    if _jobs_busy():
        s = SESSION
        if s is None:
            return {
                "text": "Идёт разбор партии — подсказка по движку подождёт.",
                "best": None,
                "partial": True,
            }
        # Снимок позиции из timeline (FEN после последнего записанного хода):
        # доску JOBS-потока из этого потока не трогаем.
        fen = s.timeline[-1] if getattr(s, "timeline", None) else s.board.fen()
        board = chess.Board(fen)
        # уровень 3 без движка не отдаём (нужен PV) — понижаем до фактов уровня 2
        fake_level = max(1, min(2, level))
        text = s.coach.hint_position(board, level=fake_level, include_eval=False)
        return {"text": text, "best": None, "partial": True}

    def go() -> dict:
        s = session()
        lvl = max(1, min(3, level))
        # Coach.hint_position не принимает depth и внутри зовёт analyse без неё:
        # быстрый контекст на время вызова (Engine в вебе живёт только в JOBS).
        with s.engine.quick_depth(config.SF_QUICK_DEPTH):
            text = s.coach.hint_position(s.board, level=lvl)
        a = s.engine.analyse(s.board, multipv=1, depth=config.SF_QUICK_DEPTH)
        best = a.best.pv[0].uci() if a.best and a.best.pv else None
        # стрелка только на третьем уровне: на первом-втором ход не раскрывается
        return {"text": text, "best": best if lvl >= 3 else None, "partial": False}

    return run(go)


def _phase_of(board: chess.Board, ply: int) -> str:
    """Эвристика фазы партии для разбивки точности (не Lichess Division).

    Эндшпиль — на доске не больше 12 фигур; дебют — первые 24 полухода, пока
    позиция до хода ещё в книге (первый ход считаем дебютом всегда — стартовая
    позиция в базе дебютов может отсутствовать); остальное — середина.
    """
    if len(board.piece_map()) <= 12:
        return "endgame"
    if ply <= 24 and (ply == 1 or openings.lookup(board) is not None):
        return "opening"
    return "middlegame"


def _review_move_dict(i: int, rep, phase: str | None = None) -> dict:
    """Один ход разбора — тот же словарь, что отдаёт /api/review."""
    return {
        "ply": i,
        "san": rep.san,
        "color": rep.color,
        "grade": rep.grade,
        "text": rep.text,
        "loss": round(rep.winpct_loss),
        "phase": phase,
    }


def _review_summary(moves: list[dict], my_color: str) -> dict:
    """Сводка разбора по посчитанным ходам (общая для /api/review и потокового).

    Точность — по алгоритму Lichess ``gameAccuracy`` (``accuracy.game_accuracy``):
    среднее взвешенного по волатильности Win% среднего и гармонического
    среднего; считается по полной партии (все ходы обоих цветов), а не
    только по ходам игрока. Рядом:
    - ``accuracy_linear`` — «100 − средняя потеря» для сравнения;
    - ``phases`` — та же Lichess-точность по фазам (эвристика ``_phase_of``):
      ``{"opening": int|None, "middlegame": int|None, "endgame": int|None}``
      с точки зрения ``my_color``.
    """
    mine = [m for m in moves if m["color"] == my_color]
    losses = [m["loss"] for m in mine]
    avg = sum(losses) / len(losses) if losses else 0
    full = accuracy.game_accuracy(moves) or {}
    my_accuracy = full.get(my_color)
    phase_all = accuracy.game_accuracy_by_phase(moves) or {}
    phases = {
        phase: (phase_all.get(phase) or {}).get(my_color)
        for phase in ("opening", "middlegame", "endgame")
    }
    snapshot = profile.snapshot() or {}
    return {
        "accuracy": int(my_accuracy) if my_accuracy is not None else 0,
        "accuracy_linear": max(0, min(100, round(100 - avg))),
        "accuracy_white": full.get("white"),
        "accuracy_black": full.get("black"),
        "phases": phases,
        "moves": len(moves),
        "mine": len(mine),
        "blunders": sum(1 for m in mine if m["grade"] == "blunder"),
        "mistakes": sum(1 for m in mine if m["grade"] == "mistake"),
        "inaccuracies": sum(1 for m in mine if m["grade"] == "inaccuracy"),
        "misses": sum(1 for m in mine if m["grade"] == "miss"),
        "best": sum(1 for m in mine if m["grade"] in ("best", "brilliant", "great")),
        # «Слабое место» имеет смысл от трёх карточек: на одной это случайность.
        "weakness": snapshot.get("top_weakness") if int(snapshot.get("total") or 0) >= 3 else None,
        "streak_days": snapshot.get("streak_days", 0),
        "phrase": profile.recent_for_phrase(),
    }


@app.post("/api/review")
def api_review() -> dict:
    """Разбор сыгранной партии: грейды, тексты, сводка; мои ошибки идут в тренажёр."""

    def go() -> dict:
        s = session()
        game = chess.pgn.Game.from_board(s.board)
        plain = Coach(engine=s.engine, llm=s.coach.llm, user_elo=s.coach.user_elo, use_llm=False)
        reports = plain.review(
            game,
            level=3,
            only_bad=False,
            on_move=lambda *a: None,
            include_drill=True,
            drill_color=s.human,
        )
        phase_board = game.board()
        phases: list[str] = []
        for i, move in enumerate(game.mainline_moves(), start=1):
            phases.append(_phase_of(phase_board, i))
            phase_board.push(move)
        moves = [
            _review_move_dict(i, rep, phases[i - 1] if i - 1 < len(phases) else None)
            for i, rep in enumerate(reports, start=1)
        ]
        my_color = "white" if s.human == chess.WHITE else "black"
        return {"summary": _review_summary(moves, my_color), "moves": moves}

    return run(go)


# --------------------------------------------------------- потоковый разбор
# Интервал heartbeat в SSE-потоке: как у sse-starlette и fastapi.sse — 15 секунд
# (https://github.com/sysid/sse-starlette,
#  https://fastapi.tiangolo.com/tutorial/server-sent-events/).
_SSE_HEARTBEAT_SECONDS = 15.0
# Sentinel в очереди: job завершён, новых событий не будет.
_STREAM_END = object()


class _StreamCancelled(Exception):
    """Клиент отключился: job в потоке JOBS останавливается на следующем ходе."""


def _run_review_stream(events: "queue.Queue", cancel: threading.Event) -> None:
    """Разбор партии в потоке JOBS: события ходов кладутся в очередь.

    Прогресс отдаётся погодно по мере анализа — как в Fishnet у Lichess,
    где результат по плитам отправляется по ходу работы, а клиент может
    прервать задачу (abort): у нас это флаг cancel, проверяемый в on_move.
    https://github.com/lichess-org/fishnet/blob/main/doc/protocol.md
    """
    moves: list[dict] = []
    try:
        s = session()
        game = chess.pgn.Game.from_board(s.board)
        total = len(list(game.mainline_moves()))
        if cancel.is_set():
            return
        events.put({"type": "start", "total": total})

        def on_move(i, board, move, rep) -> None:
            if cancel.is_set():
                raise _StreamCancelled
            move_dict = _review_move_dict(i, rep, _phase_of(board, i))
            moves.append(move_dict)
            events.put({"type": "move", "i": i, "total": total, "move": move_dict})

        plain = Coach(engine=s.engine, llm=s.coach.llm, user_elo=s.coach.user_elo, use_llm=False)
        plain.review(
            game,
            level=3,
            only_bad=False,
            on_move=on_move,
            include_drill=True,
            drill_color=s.human,
        )
        if cancel.is_set():
            return
        my_color = "white" if s.human == chess.WHITE else "black"
        events.put({"type": "done", "summary": _review_summary(moves, my_color)})
    except _StreamCancelled:
        pass  # клиент ушёл: дорабатывать некому и некуда — просто выходим
    except Exception as exc:
        # Ошибка движка/разбора — честным событием error в поток, а не HTTP 500:
        # HTTP-заголовки к этому моменту уже отправлены клиенту.
        if not cancel.is_set():
            events.put({"type": "error", "message": str(exc)})
    finally:
        events.put(_STREAM_END)


def _review_stream_events():
    """SSE-генератор разбора: движок сам не зовёт, только читает очередь из JOBS.

    StreamingResponse в Starlette синхронный генератор итерирует в threadpool,
    поэтому event loop не блокируется: https://www.starlette.io/responses/
    queue.get(timeout=...) отпускает GIL на время ожидания. Очистка стоит
    в finally: при отключении клиента генератор закрывается либо GeneratorExit
    на yield, либо отменой на await — finally срабатывает в обоих случаях
    (та же рекомендация у sse-starlette). Без новых зависимостей: только
    стандартная очередь и тот же протокол, что даёт EventSourceResponse.
    """
    events: queue.Queue = queue.Queue()
    cancel = threading.Event()
    future = _submit(lambda: _run_review_stream(events, cancel))
    try:
        while True:
            try:
                item = events.get(timeout=_SSE_HEARTBEAT_SECONDS)
            except queue.Empty:
                if future.done() and events.empty():
                    break  # job завершился без sentinel — не висим в ping'ах вечно
                yield ": ping\n\n"
                continue
            if item is _STREAM_END:
                break
            yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            if item.get("type") in ("done", "error"):
                break
    finally:
        # Клиент отключился (GeneratorExit) или поток завершён: помечаем отмену,
        # job остановится на следующем ходе. Очередь локальна и умирает вместе
        # с генератором — после отмены job событий в неё больше не кладёт.
        cancel.set()
        while True:
            try:
                events.get_nowait()
            except queue.Empty:
                break


@app.post("/api/review/stream")
def api_review_stream() -> StreamingResponse:
    """Потоковый разбор: start -> move* -> done (или error), heartbeat между ходами.

    Заголовки — best practices из документации FastAPI по SSE: Cache-Control:
    no-cache против кеширования потока, X-Accel-Buffering: no против
    буферизации прокси (nginx), иначе первый ход доедет не сразу.
    https://fastapi.tiangolo.com/tutorial/server-sent-events/
    """
    return StreamingResponse(
        _review_stream_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/undo")
def api_undo() -> dict:
    def go() -> dict:
        s = session()
        for _ in range(2):
            if s.board.move_stack:
                s.board.pop()
                if s.history:
                    s.history.pop()
                if len(s.timeline) > 1:
                    s.timeline.pop()
        s.last_comment = None
        s.arrows = {"best": None, "threat": None}
        return s.state()

    return run(go)


# ------------------------------------------------------------- «Спроси тренера»
class AskIn(BaseModel):
    text: str
    ply: int | None = None  # позиция из истории; None — текущая
    use_llm: bool = True


class DrillAnswerIn(BaseModel):
    """Ответ в тренажёре: карточка и ход, который сыграл человек (UCI)."""

    id: int
    uci: str


class LessonCheckIn(BaseModel):
    """Ответ в уроке: позиция урока, её лучший ход (SAN) и ход человека (UCI)."""

    fen: str
    best_san: str
    uci: str


class CourseCheckIn(BaseModel):
    """Ход в задании курса: урок, номер шага и ход человека (UCI)."""

    lesson_id: str
    step_index: int
    uci: str


class CourseProgressIn(BaseModel):
    """Сохранить прогресс урока: следующий шаг (0 — начать заново)."""

    lesson_id: str
    step: int


class CourseResetIn(BaseModel):
    """Сброс прогресса: один урок или весь курс (lesson_id=None)."""

    lesson_id: str | None = None


WORD_RE = re.compile(r"[^\s,.;:!?()\[\]«»\"']+")
# токен, похожий на шахматный ход (SAN или UCI)
MOVE_LIKE_RE = re.compile(
    r"(?:O-O(?:-O)?|[KQRBN][a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?"
    r"|[a-h]x[a-h][1-8](?:=[QRBN])?[+#]?|[a-h][1-8][a-h][1-8][qrbn]?)"
)


def _find_move(board: chess.Board, text: str) -> chess.Move | None:
    """Ищет в вопросе легальный ход (SAN или UCI). Возвращает первый найденный."""
    for raw in WORD_RE.findall(text):
        token = raw.strip("!?")
        for parser in (board.parse_san, board.parse_uci):
            try:
                return parser(token)
            except ValueError:
                continue
    return None


def _move_like(text: str) -> list[str]:
    return [t.strip("!?") for t in WORD_RE.findall(text) if MOVE_LIKE_RE.fullmatch(t.strip("!?"))]


@app.post("/api/ask")
def api_ask(req: AskIn) -> dict:
    def go() -> dict:
        s = session()
        idx = len(s.timeline) - 1 if req.ply is None else max(0, min(req.ply, len(s.timeline) - 1))
        board = chess.Board(s.timeline[idx])
        move = _find_move(board, req.text)
        if board.is_game_over(claim_draw=True) and move is None:
            return {"ply": idx, "kind": "position", "text": "Партия в этой позиции уже окончена. Выбери другой ход в истории или начни новую партию.", "source": "template", "best_uci": None, "candidates": []}

        if move is not None:
            use_llm = req.use_llm and bool(getattr(s.coach.llm, "enabled", False))
            # для разбора можно держать отдельную (более крупную) модель
            llm = s.coach.llm
            if config.LLM_MODEL_DEEP and config.LLM_MODEL_DEEP != llm.model:
                llm = LLM(model=config.LLM_MODEL_DEEP)
            deep = Coach(
                engine=s.engine,
                llm=llm,
                user_elo=s.coach.user_elo,
                use_llm=use_llm,
            )
            rep = deep.analyse_move(board, move, level=3)
            return {
                "ply": idx,
                "kind": "move",
                "san": board.san(move),
                "grade": rep.grade,
                "text": rep.text,
                "source": rep.source,
            }

        # хода в вопросе нет — отвечаем про саму позицию
        lower_text = req.text.lower()
        asks_overview = any(k in lower_text for k in ("оцени позицию", "объясни позицию", "позицию целиком", "позиционный обзор", "разбери позицию"))
        wants_candidates = asks_overview or any(k in lower_text for k in ("кандидат", "вариант", "сравни ходы", "какие ходы"))
        a = s.engine.analyse(board, multipv=3 if wants_candidates else 1)
        cp = a.eval_cp(0)
        white_cp = cp if board.turn == chess.WHITE else -cp
        mate = a.best.mate if a.best else None
        if mate is not None and board.turn != chess.WHITE:
            mate = -mate
        if mate is not None:
            eval_str = f"мат в {abs(mate)} в пользу {'белых' if mate > 0 else 'чёрных'}"
        else:
            eval_str = f"{white_cp / 100:+.2f} (плюс у белых, минус у чёрных)"
        who = "белых" if board.turn == chess.WHITE else "чёрных"

        wants_best = any(k in lower_text for k in ("лучш", "best", "что играть", "как играть", "подскажи"))
        asks_threat = any(k in lower_text for k in ("угрож", "под удар", "опасност"))
        asks_targets = any(k in lower_text for k in ("атаковать", "что бить", "что взять", "слабую фигуру"))
        best_uci = None
        candidates = []
        if asks_overview:
            candidates = candidate_options(board, a)
            best_uci = candidates[0]["uci"] if candidates else None
            text = position_overview(board, eval_str, candidates)
        elif asks_threat or asks_targets:
            facts = position_hint_facts(board)
            if asks_threat:
                threats = facts["threats_against_me"][:3]
                if threats:
                    descriptions = [f"{x['piece']} на {x['square']} (примерный выигрыш {x['gain_pawns']:.1f} пешки)" for x in threats]
                    text = "Прямо сейчас под выгодным ударом: " + "; ".join(descriptions) + ". Это проверка немедленных материальных угроз, не всех позиционных планов."
                else:
                    text = "По текущей позиции не нашёл немедленного выгодного взятия твоих фигур. Это не исключает шахов, тактических продолжений или позиционных угроз — проверь forcing-ходы соперника: шахи, взятия и нападения."
            else:
                targets = facts["loose_opponent"][:3]
                forks = facts["forks_mine"][:2]
                bits = [f"под боем {x['piece']} на {x['square']} — можно взять с выгодой около {x['gain_pawns']:.1f} пешки" for x in targets]
                bits.extend(f"возможна вилка {x['piece']} по " + " и ".join(x["targets"]) for x in forks)
                text = "Сначала проверь: " + "; ".join(bits) + "." if bits else "Немедленной выгодной цели по материалу не видно. Ищи шахи, взятия и угрозы, а затем сравни безопасность королей и активность фигур."
        elif wants_candidates:
            candidates = candidate_options(board, a)
            best_uci = candidates[0]["uci"] if candidates else None
            text = "Сравни кандидаты не по красоте хода: сначала проверь шахи, взятия и угрозы, затем посмотри, что меняется в каждой линии. Оценки движка — ориентир после твоего хода."
        structured_answer = asks_threat or asks_targets or wants_candidates
        illegal = _move_like(req.text)
        # пример легального хода, чтобы подсказка не называла невозможный
        pawns = [m for m in board.legal_moves if board.piece_at(m.from_square).piece_type == chess.PAWN]
        example = board.san(pawns[0]) if pawns else board.san(next(iter(board.legal_moves)))
        if illegal and not wants_best and not structured_answer:
            text = (
                f"Ход {illegal[0]} в этой позиции невозможен — сейчас ход {who}. "
                f"Оценка {eval_str}. Если хочешь, назови легальный ход (например {example}) "
                f"или напиши «лучший ход»."
            )
        elif wants_best and not structured_answer and a.best and a.best.pv:
            cur = board.copy(stack=False)
            sans = []
            for m in a.best.pv[:4]:
                if m not in cur.legal_moves:
                    break
                sans.append(cur.san(m))
                cur.push(m)
            best_uci = a.best.pv[0].uci()
            text = (
                f"Сейчас ход {who}, оценка {eval_str}. "
                f"Лучший ход — {sans[0]}, движок видит линию: {' '.join(sans)}."
            )
        elif not structured_answer:
            hint_text = s.coach.hint_position(board, level=1, include_eval=False)
            text = (
                f"Сейчас ход {who}, оценка {eval_str}. {hint_text} "
                f"Назови свой ход (например {example}) или напиши «лучший ход»."
            )
        return {
            "ply": idx,
            "kind": "position",
            "text": text,
            "source": "engine" if structured_answer or best_uci else "template",
            "best_uci": best_uci,
            "candidates": candidates,
        }

    return run(go)


# ------------------------------------------------------------------ тренажёр
# Повторение ошибок в вебе: план на сегодня, ответ по карточке (SM-2) и
# профиль слабых мест. Движок здесь не нужен — карточки уже посчитаны,
# поэтому эндпоинты не занимают поток JOBS.
@app.get("/api/drill/plan")
def api_drill_plan() -> dict:
    """Карточки на сегодня + профиль: без Stockfish, мгновенно."""
    plan = drill.daily_plan()
    cards = [
        {
            "id": c.get("id"),
            "fen": c.get("fen"),
            "grade": c.get("grade"),
            "played_san": c.get("played_san"),
            "best_san": c.get("best_san"),
            "is_new": bool(c.get("is_new")),
        }
        for c in (plan.get("cards") or [])
    ]
    snap = profile.snapshot() or {}
    # «Слабое место» говорим только от трёх карточек — на одной-двух это шум.
    weakness = snap.get("top_weakness") if int(snap.get("total") or 0) >= 3 else None
    return {
        "cards": cards,
        "count": len(cards),
        "new_count": plan.get("new_count", 0),
        "due_count": plan.get("due_count", 0),
        "estimate_minutes": plan.get("estimate_minutes", 0),
        "next_due": plan.get("next_due"),
        "weakness": weakness,
        "streak_days": snap.get("streak_days", 0),
        "phrase": profile.recent_for_phrase(),
        "stats": drill.stats(),
    }


@app.post("/api/drill/answer")
def api_drill_answer(req: DrillAnswerIn) -> dict:
    """Сверяет ход с лучшим, обновляет интервал SM-2 и отдаёт разбор.

    Честно: правильным считается только ход движка из карточки. Другой
    легальный ход — ошибка, даже если он «тоже ничего».
    """
    card = drill.get_card(req.id)
    if card is None:
        raise HTTPException(status_code=404, detail="карточка не найдена")
    board = chess.Board(card["fen"])
    try:
        move = chess.Move.from_uci(req.uci)
    except ValueError:
        raise HTTPException(status_code=400, detail="ход должен быть в формате uci")
    if move not in board.legal_moves:
        raise HTTPException(status_code=400, detail="такой ход здесь нелегален")
    tried = board.san(move)
    try:
        best_move = board.parse_san(card["best_san"])
    except ValueError:
        best_move = None
    correct = best_move is not None and move == best_move
    drill.record_result(req.id, correct)
    line = str(card.get("best_line") or "").strip()
    # best_line обычно начинается с самого лучшего хода — не повторяем его
    # второй раз после «сильнее было …».
    head, _, tail = line.partition(" ")
    if head and head.rstrip("+#") == str(card["best_san"]).rstrip("+#"):
        line = tail.strip()
    if correct:
        text = f"Точно: {card['best_san']}."
    else:
        text = f"Ты сыграл {tried}, а сильнее было {card['best_san']}."
    if line:
        text += f" Продолжение: {line}."
    return {
        "correct": correct,
        "played_san": tried,
        "best_san": card["best_san"],
        "text": text,
        "card_id": req.id,
        "stats": drill.stats(),
    }


# -------------------------------------------------------------------- уроки
# Микро-уроки по мотивам своих ошибок (coach/lessons.py). Как и тренажёр,
# работают без Stockfish: позиции и мотивы уже лежат в базе карточек.
@app.get("/api/lessons")
def api_lessons(motif: str | None = None, limit: int = 12) -> dict:
    """Уроки, сгруппированные по мотивам: вилка, связка, мат в 1 и т.д.

    ``lessons.build`` читает базу тренажёра, сам распознаёт мотив лучшего
    хода и пишет к каждой позиции вопрос и подсказку (без SAN лучшего хода).
    Здесь только группировка и ограничение выдачи: ``shown`` — сколько
    карточек отдано, ``total`` — сколько всего нашлось, ``summary`` — строка
    вида «Урок: вилка (3 позиции)».
    """
    try:
        all_cards = lessons.build(motif=motif, limit=None) or []
    except Exception:
        all_cards = []
    try:
        cap = max(0, int(limit))
    except (TypeError, ValueError):
        cap = 12
    cards = all_cards[:cap] if cap else []
    groups: list[dict] = []
    by_motif: dict[str, dict] = {}
    for card in cards:
        key = str(card.get("motif") or "")
        group = by_motif.get(key)
        if group is None:
            group = {"motif": key, "title": card.get("title") or "", "count": 0, "cards": []}
            by_motif[key] = group
            groups.append(group)
        group["count"] += 1
        group["cards"].append(
            {
                "fen": card.get("fen"),
                "prompt": card.get("prompt"),
                "hint": card.get("hint"),
                "best_san": card.get("best_san"),
                "played_san": card.get("played_san"),
            }
        )
    # Сначала темы, где у тебя больше всего позиций: с них и начинать.
    groups.sort(key=lambda g: (-g["count"], g["motif"]))
    return {
        "lessons": groups,
        "shown": len(cards),
        "total": len(all_cards),
        "summary": lessons.summary(all_cards),
        "motifs": sorted({str(c.get("motif")) for c in all_cards if c.get("motif")}),
    }


@app.post("/api/lessons/check")
def api_lessons_check(req: LessonCheckIn) -> dict:
    """Проверяет ход в уроке. Интервалы SM-2 не трогаем: урок — не повторение."""
    try:
        board = chess.Board(req.fen)
    except ValueError:
        raise HTTPException(status_code=400, detail="некорректная позиция")
    try:
        move = chess.Move.from_uci(req.uci)
    except ValueError:
        raise HTTPException(status_code=400, detail="ход должен быть в формате uci")
    if move not in board.legal_moves:
        raise HTTPException(status_code=400, detail="такой ход здесь нелегален")
    tried = board.san(move)
    try:
        best_move = board.parse_san(req.best_san)
    except ValueError:
        best_move = None
    correct = best_move is not None and move == best_move
    if correct:
        text = f"Верно: {req.best_san}."
    else:
        text = f"Ты сыграл {tried}, а здесь работает {req.best_san}."
    return {
        "correct": correct,
        "played_san": tried,
        "best_san": req.best_san,
        "text": text,
    }


# -------------------------------------------------------------------- курс
# Интерактивный курс основ (coach/course.py): теория + задания по ходам.
# Как тренажёр и уроки, работает без Stockfish: позиции и ответы уже в коде.
@app.get("/api/course")
def api_course() -> dict:
    """Список уроков с прогрессом и итогом «Пройдено X из Y уроков»."""
    return course.list_lessons()


@app.get("/api/course/lesson")
def api_course_lesson(lesson_id: str) -> dict:
    """Один урок для прохождения. Ответы и объяснения сервер не отдаёт."""
    try:
        return course.get_lesson(lesson_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="урок не найден")


@app.post("/api/course/check")
def api_course_check(req: CourseCheckIn) -> dict:
    """Проверяет ход в задании урока."""
    try:
        return course.check_answer(req.lesson_id, req.step_index, req.uci)
    except KeyError:
        raise HTTPException(status_code=404, detail="урок не найден")
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/course/progress")
def api_course_progress(req: CourseProgressIn) -> dict:
    """Сохраняет, до какого шага дошёл человек, и возвращает новый список уроков."""
    try:
        saved = course.save_progress(req.lesson_id, req.step)
    except KeyError:
        raise HTTPException(status_code=404, detail="урок не найден")
    return {"saved": saved, **course.list_lessons()}


@app.post("/api/course/reset")
def api_course_reset(req: CourseResetIn | None = None) -> dict:
    """Сбрасывает прогресс одного урока или всего курса."""
    lesson_id = req.lesson_id if req is not None else None
    try:
        return course.reset_progress(lesson_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="урок не найден")


@app.get("/api/state")
def api_state() -> dict:
    return run(lambda: session().state())


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="static")


def main() -> None:
    import uvicorn

    print("Тренер: http://127.0.0.1:8000  (Ctrl+C — выход)")
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")


if __name__ == "__main__":
    main()
