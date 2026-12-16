"""Потоковый разбор (SSE), глубина кеша и частичная подсказка — без Stockfish и сети.

Движок и Coach подменяются фейками: фейковый Coach.review вызывает on_move
по ходу «разбора», как настоящий, а фейковый Stockfish только записывает
Limit(depth=...), который ему передали.
"""
import json
import threading
import time
from types import SimpleNamespace

import chess
import pytest

from coach import config, web
from coach.engine import AnalysisCache, Engine

MOVES = ("e4", "e5", "Nf3", "Nc6")


def _wait_jobs_free(timeout: float = 5.0) -> None:
    """Ждёт, пока поток JOBS не опустеет (счётчик активных задач в вебе)."""
    deadline = time.monotonic() + timeout
    while web._jobs_busy() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not web._jobs_busy()


def _fake_rep(board: chess.Board, i: int) -> SimpleNamespace:
    return SimpleNamespace(
        san=board.peek().uci() if board.move_stack else "",
        color="white" if board.turn == chess.WHITE else "black",
        grade="good" if i % 2 else "mistake",
        text=f"текст хода {i}",
        winpct_loss=float(i * 10),
    )


def _install_fake_coach(monkeypatch, review_impl):
    """Ставит фейковый Coach в web: класс принимает те же kwargs, что настоящий."""
    instances: list = []

    class FakeCoach:
        def __init__(self, engine=None, llm=None, user_elo=None, use_llm=False, **kw):
            self.engine = engine
            self.llm = llm
            self.user_elo = user_elo
            self.use_llm = use_llm
            instances.append(self)

        def review(self, game, level=3, only_bad=True, on_move=None,
                   include_drill=True, drill_color=None):
            return review_impl(self, game, on_move)

    monkeypatch.setattr(web, "Coach", FakeCoach)
    return instances


def _plain_review(_self, game, on_move) -> list:
    """Фейковый разбор: на каждый полуход — rep и вызов on_move, как в Coach.review."""
    board = game.board()
    reports = []
    for i, move in enumerate(game.mainline_moves(), start=1):
        rep = _fake_rep(board, i)
        rep.san = board.san(move)
        if on_move is not None:
            on_move(i, board, move, rep)
        reports.append(rep)
        board.push(move)
    return reports


def _install_fake_session(monkeypatch, sans=MOVES):
    board = chess.Board()
    for san in sans:
        board.push_san(san)
    fake = SimpleNamespace(
        board=board,
        engine=SimpleNamespace(),
        coach=SimpleNamespace(
            llm=SimpleNamespace(enabled=False), user_elo=1400, use_llm=False
        ),
        human=chess.WHITE,
        timeline=[board.fen()],
        history=[],
    )
    monkeypatch.setattr(web, "SESSION", fake)
    return fake


def _collect_events(lines) -> tuple[list[dict], list[str]]:
    """Разбирает строки генератора: события из data: и прочие (ping) отдельно."""
    events: list[dict] = []
    other: list[str] = []
    for line in lines:
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: "):]))
        else:
            other.append(line)
    return events, other


# ---------------------------------------------------------------- поток SSE --
def test_stream_event_order_and_numbers(monkeypatch):
    _wait_jobs_free()
    _install_fake_session(monkeypatch)
    _install_fake_coach(monkeypatch, _plain_review)

    events, _ = _collect_events(web._review_stream_events())
    _wait_jobs_free()

    assert [e["type"] for e in events] == ["start", "move", "move", "move", "move", "done"]
    assert events[0] == {"type": "start", "total": 4}
    moves = events[1:-1]
    assert [e["i"] for e in moves] == [1, 2, 3, 4]
    assert all(e["total"] == 4 for e in moves)
    assert [e["move"]["san"] for e in moves] == list(MOVES)
    assert [e["move"]["ply"] for e in moves] == [1, 2, 3, 4]
    summary = events[-1]["summary"]
    assert summary["moves"] == 4
    assert summary["mine"] == 2
    # Точность партии — алгоритм Lichess gameAccuracy (взвешенное по
    # волатильности среднее + гармоническое среднее, окно 2): для ходов
    # белых с потерями 10 и 30 это 37 (см. tests/test_accuracy.py).
    # Линейная «100 − средняя потеря» остаётся рядом для сравнения.
    assert summary["accuracy"] == 37
    assert summary["accuracy_linear"] == 80
    assert summary["accuracy_white"] == 37
    assert summary["accuracy_black"] == 25
    assert summary["phases"]["opening"] == 37
    assert summary["phases"]["middlegame"] is None
    assert summary["phases"]["endgame"] is None
    assert summary["mistakes"] == 0  # «mistake» у фейка только на чётных плитах


def test_stream_error_event_and_generator_closes(monkeypatch):
    _wait_jobs_free()
    _install_fake_session(monkeypatch)

    def failing_review(self, game, on_move):
        board = game.board()
        move = next(iter(game.mainline_moves()))
        rep = _fake_rep(board, 1)
        rep.san = board.san(move)
        on_move(1, board, move, rep)
        raise RuntimeError("движок упал")

    _install_fake_coach(monkeypatch, failing_review)

    events, _ = _collect_events(web._review_stream_events())  # не зависнет на ошибке
    _wait_jobs_free()

    assert [e["type"] for e in events] == ["start", "move", "error"]
    assert "движок упал" in events[-1]["message"]


def test_stream_heartbeat_while_review_runs(monkeypatch):
    _wait_jobs_free()
    _install_fake_session(monkeypatch)
    monkeypatch.setattr(web, "_SSE_HEARTBEAT_SECONDS", 0.1)

    def slow_review(self, game, on_move):
        time.sleep(0.35)  # движок «думает» первый ход дольше heartbeat
        return _plain_review(self, game, on_move)

    _install_fake_coach(monkeypatch, slow_review)

    lines: list[str] = []
    for line in web._review_stream_events():
        lines.append(line)
        if line.startswith("data: ") and json.loads(line[6:]).get("type") == "move":
            break
    _wait_jobs_free()

    assert ": ping\n\n" in lines
    events, _ = _collect_events(lines)
    assert events[0]["type"] == "start" and events[1]["type"] == "move"


def test_stream_cancel_on_generator_close(monkeypatch):
    _wait_jobs_free()
    _install_fake_session(monkeypatch)
    waiting: list[int] = []

    def blocking_review(self, game, on_move):
        self.release = threading.Event()
        self.exited = threading.Event()
        board = game.board()
        try:
            for i, move in enumerate(game.mainline_moves(), start=1):
                rep = _fake_rep(board, i)
                rep.san = board.san(move)
                waiting.append(i)
                assert self.release.wait(timeout=5), "тест не отпустил ход"
                self.release.clear()
                on_move(i, board, move, rep)  # после отмены поднимет _StreamCancelled
                board.push(move)
            return []
        finally:
            self.exited.set()

    instances = _install_fake_coach(monkeypatch, blocking_review)

    gen = web._review_stream_events()
    first = json.loads(next(gen)[len("data: "):])
    assert first == {"type": "start", "total": 4}

    deadline = time.monotonic() + 5
    while not waiting:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    coach = instances[0]
    coach.release.set()
    second = json.loads(next(gen)[len("data: "):])
    assert second["type"] == "move" and second["i"] == 1

    gen.close()  # клиент отключился: GeneratorExit на yield -> cancel в finally
    deadline = time.monotonic() + 5
    while len(waiting) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    coach.release.set()  # следующий on_move увидит cancel и остановит job

    assert coach.exited.wait(timeout=5)
    _wait_jobs_free()
    assert web.run(lambda: 42) == 42  # поток JOBS не завис и не занят мусором
    _wait_jobs_free()


def test_stream_route_is_event_stream(monkeypatch):
    _install_fake_session(monkeypatch)
    _install_fake_coach(monkeypatch, _plain_review)
    response = web.api_review_stream()
    assert response.media_type == "text/event-stream"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"


# ------------------------------------------------------------ глубина кеша --
class _FakeScore:
    def pov(self, turn):
        return self

    def is_mate(self):
        return False

    def score(self, mate_score=None):
        return 25

    def mate(self):
        return None


class _FakeStockfish:
    """Записывает Limit-ы вызовов и отдаёт один info-словарь с нужной глубиной."""

    def __init__(self):
        self.calls: list[tuple] = []

    def configure(self, opts):
        pass

    def analyse(self, board, limit, multipv=1):
        self.calls.append((limit.depth, limit.time, multipv))
        move = next(iter(board.legal_moves))
        return [{"multipv": 1, "score": _FakeScore(), "pv": [move],
                 "depth": limit.depth or 0}]


def _bare_engine() -> Engine:
    """Engine без запуска Stockfish: настоящий analyse на фейковом процессе."""
    eng = object.__new__(Engine)
    eng._cache = AnalysisCache(maxsize=16)
    eng._depth_override = None
    eng.engine = _FakeStockfish()
    return eng


def test_analyse_depth_separates_cache_keys():
    eng = _bare_engine()
    board = chess.Board()

    a12 = eng.analyse(board, multipv=1, depth=12)
    a16 = eng.analyse(board, multipv=1, depth=16)
    a12_again = eng.analyse(board, multipv=1, depth=12)

    # движок дёргался ровно дважды: на 12 и на 16, третий запрос — из кеша
    assert [c[0] for c in eng.engine.calls] == [12, 16]
    assert len(eng._cache) == 2
    assert (a12.depth, a16.depth, a12_again.depth) == (12, 16, 12)
    assert eng._cache.get((board.fen(), 1, (None, 12))) is not None
    assert eng._cache.get((board.fen(), 1, (None, 16))) is not None

    # без depth — штатный SF_DEPTH, и он тут совпадает с уже посчитанной 16
    a_default = eng.analyse(board, multipv=1)
    assert a_default.depth == config.SF_DEPTH
    assert len(eng.engine.calls) == 2


def test_quick_depth_context_only_without_explicit_depth():
    eng = _bare_engine()
    assert config.SF_QUICK_DEPTH == 12
    board = chess.Board()
    board.push_san("e4")

    with eng.quick_depth():
        eng.analyse(board, multipv=1)
    assert eng.engine.calls[-1][0] == config.SF_QUICK_DEPTH
    assert eng._depth_override is None  # контекст восстановил предыдущее значение

    # явный depth важнее контекста
    board2 = chess.Board()
    board2.push_san("d4")
    with eng.quick_depth():
        eng.analyse(board2, multipv=1, depth=16)
    assert eng.engine.calls[-1][0] == 16


def test_state_uses_quick_depth():
    sess = object.__new__(web.Session)
    eng = _bare_engine()
    sess.engine = eng
    sess.board = chess.Board()
    sess.board.push_san("e4")
    sess.human = chess.WHITE
    sess.history = []
    sess.timeline = [sess.board.fen()]
    sess.last_comment = None
    sess.arrows = {"best": None, "threat": None}
    sess.coach = SimpleNamespace(use_llm=False, llm=SimpleNamespace(last_error=None))

    data = sess.state()

    assert eng.engine.calls == [(config.SF_QUICK_DEPTH, None, 1)]
    assert data["fen"] == sess.board.fen()
    assert data["eval"] == -0.25  # фейк: +25 с точки зрения ходящей стороны (чёрных)


# ------------------------------------------------------------------- подсказка --
def test_hint_partial_when_jobs_busy(monkeypatch):
    _wait_jobs_free()
    release = threading.Event()
    started = threading.Event()

    def block():
        started.set()
        release.wait(timeout=10)
        return "ok"

    future = web._submit(block)
    assert started.wait(timeout=5)

    calls: list[tuple] = []

    class HintCoach:
        def hint_position(self, board, level=1, include_eval=True):
            calls.append((level, include_eval))
            return "подсказка по фактам"

    board = chess.Board()
    fake_session = SimpleNamespace(
        board=board, coach=HintCoach(), engine=SimpleNamespace(),
        timeline=[board.fen()],
    )
    monkeypatch.setattr(web, "SESSION", fake_session)
    try:
        result = web.api_hint(level=3)
    finally:
        release.set()
        assert future.result(timeout=5) == "ok"
    _wait_jobs_free()

    assert result == {"text": "подсказка по фактам", "best": None, "partial": True}
    # уровень 3 понижен до фактов: hint_position вызван без оценки и без движка
    assert calls == [(2, False)]


def test_hint_normal_uses_quick_depth(monkeypatch):
    _wait_jobs_free()
    eng = _bare_engine()
    depths_seen: list[int] = []

    class CoachLike:
        def hint_position(self, board, level=1, include_eval=True):
            # как настоящий Coach: analyse без depth — быструю глубину даёт контекст
            a = eng.analyse(board, multipv=3)
            depths_seen.append(a.depth)
            return "текст подсказки"

    fake_session = SimpleNamespace(
        board=chess.Board(), coach=CoachLike(), engine=eng,
        timeline=[chess.Board().fen()],
    )
    monkeypatch.setattr(web, "SESSION", fake_session)

    result = web.api_hint(level=3)
    _wait_jobs_free()

    assert result["partial"] is False
    assert result["text"] == "текст подсказки"
    assert result["best"] is not None  # PV из фейкового анализа на multipv=1
    assert depths_seen == [config.SF_QUICK_DEPTH]
    # multipv=3 (hint_position) и multipv=1 (стрелка) — разные ключи кеша,
    # но оба раза на быстрой глубине; движок не дублируется вторым процессом
    assert [c[0] for c in eng.engine.calls] == [config.SF_QUICK_DEPTH] * 2
    assert [c[2] for c in eng.engine.calls] == [3, 1]


@pytest.fixture(autouse=True)
def _jobs_drained_after_test():
    yield
    _wait_jobs_free()
