"""Импорт PGN в вебе: разбор (parse_pgn) и эндпоинт /api/pgn — без Stockfish."""
import chess
import pytest
from fastapi import HTTPException

from coach import web

SIMPLE_PGN = (
    '[Event "Test"]\n'
    '[White "Алиса"]\n'
    '[Black "Боб"]\n'
    '[Result "1-0"]\n'
    "\n"
    "1. e4 e5 2. Nf3 Nc6 3. Bb5 1-0"
)


def test_parse_pgn_basic_history_timeline_headers():
    board, history, timeline, headers = web.parse_pgn(SIMPLE_PGN)
    assert [h["san"] for h in history] == ["e4", "e5", "Nf3", "Nc6", "Bb5"]
    assert [h["color"] for h in history] == ["white", "black", "white", "black", "white"]
    assert history[0]["uci"] == "e2e4"
    assert all(h["grade"] is None and h["loss"] is None for h in history)
    assert len(timeline) == 6
    assert timeline[-1] == board.fen()
    assert headers["White"] == "Алиса" and headers["Black"] == "Боб"
    assert headers["Event"] == "Test" and headers["Result"] == "1-0"
    # доска реально дошла до позиции после 3.Bb5
    expected = chess.Board()
    for san in ("e4", "e5", "Nf3", "Nc6", "Bb5"):
        expected.push_san(san)
    assert board.fen() == expected.fen()


def test_parse_pgn_ignores_variations_and_comments():
    pgn = "1. e4 (1. d4 d5) e5 {комментарий} 2. Nf3 $1 Nc6 *"
    _, history, _, _ = web.parse_pgn(pgn)
    assert [h["san"] for h in history] == ["e4", "e5", "Nf3", "Nc6"]


def test_parse_pgn_custom_start_fen():
    pgn = (
        '[SetUp "1"]\n'
        '[FEN "8/8/8/8/8/8/4K3/7k w - - 0 1"]\n'
        "\n"
        "1. Kf2 1/2-1/2\n"
    )
    board, history, timeline, _ = web.parse_pgn(pgn)
    assert [h["san"] for h in history] == ["Kf2"]
    assert timeline[0].startswith("8/8/8/8/8/8/4K3/7k w")
    expected = chess.Board("8/8/8/8/8/8/4K3/7k w - - 0 1")
    expected.push_san("Kf2")
    assert board.fen() == expected.fen()
    assert [h["color"] for h in history] == ["white"]


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   \n  ",
        "совсем не pgn",
        SIMPLE_PGN.split("\n\n")[0] + "\n\n1-0",  # заголовки без ходов
        "1. e4 e5 2. Ke3",  # нелегальный ход
    ],
)
def test_parse_pgn_bad_input_raises_value_error(bad):
    with pytest.raises(ValueError):
        web.parse_pgn(bad)


def test_parse_pgn_bom_and_whitespace():
    _, history, _, _ = web.parse_pgn("\ufeff  \n" + SIMPLE_PGN + "  \n")
    assert len(history) == 5


class _FakeSession:
    def __init__(self):
        self.board = chess.Board()
        self.human = chess.WHITE
        self.history = []
        self.timeline = [self.board.fen()]
        self.last_comment = None
        self.arrows = {"best": None, "threat": None}
        self.imported = False

    def state(self, **extra):
        data = {
            "fen": self.board.fen(),
            "human": "white" if self.human == chess.WHITE else "black",
            "moves": self.history,
            "timeline": self.timeline,
            "imported": self.imported,
        }
        data.update(extra)
        return data


def test_api_pgn_loads_imported_game_and_side(monkeypatch):
    fake = _FakeSession()
    monkeypatch.setattr(web, "SESSION", fake)

    out = web.api_pgn(web.PgnIn(pgn=SIMPLE_PGN, side="black"))

    assert fake.imported is True
    assert fake.human == chess.BLACK
    assert len(fake.history) == 5
    assert len(fake.timeline) == 6
    assert out["imported"] is True
    assert out["human"] == "black"
    assert out["moves"][0]["san"] == "e4"
    assert out["pgn_headers"]["White"] == "Алиса"
    assert out["pgn_headers"]["Result"] == "1-0"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   \n  ",
        "совсем не pgn",
        "1. e4 e5 2. Ke3",  # нелегальный ход
        '[Event "x"]\n\n1-0',  # заголовки без ходов
    ],
)
def test_api_pgn_bad_input_returns_400(monkeypatch, bad):
    fake = _FakeSession()
    monkeypatch.setattr(web, "SESSION", fake)
    with pytest.raises(HTTPException) as err:
        web.api_pgn(web.PgnIn(pgn=bad, side="white"))
    assert err.value.status_code == 400
    assert err.value.detail
    # отклонённый импорт не должен трогать текущую партию
    assert fake.imported is False
    assert fake.history == []
    assert fake.board.fen() == chess.Board().fen()
