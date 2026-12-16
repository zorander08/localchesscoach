"""Веб-эндпоинты уроков (/api/lessons, /api/lessons/check) — без Stockfish и сети."""
import pytest
from fastapi import HTTPException

from coach import lessons, web

LESSON_CARDS = [
    {
        "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "best_san": "Nf3",
        "played_san": "e4",
        "motif": "fork",
        "title": "Урок: вилка",
        "prompt": "Найди лучший ход: посмотри на вилку.",
        "hint": "Подсказка: конь смотрит на две цели.",
    },
    {
        "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "best_san": "Nc3",
        "played_san": "d4",
        "motif": "fork",
        "title": "Урок: вилка",
        "prompt": "Найди лучший ход: посмотри на вилку.",
        "hint": "Подсказка: конь смотрит на две цели.",
    },
    {
        "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "best_san": "Nf3",
        "played_san": "e4",
        "motif": "pin",
        "title": "Урок: связка",
        "prompt": "Найди лучший ход: посмотри на связку.",
        "hint": "Подсказка: фигура привязана к королю.",
    },
]


def test_api_lessons_groups_by_motif(monkeypatch):
    monkeypatch.setattr(lessons, "build", lambda motif=None, limit=None: list(LESSON_CARDS))
    out = web.api_lessons(motif=None, limit=12)
    assert out["total"] == 3
    assert out["shown"] == 3
    # вилок две, связка одна -> вилка первой
    assert [g["motif"] for g in out["lessons"]] == ["fork", "pin"]
    assert out["lessons"][0]["count"] == 2
    assert out["lessons"][0]["cards"][0]["prompt"].startswith("Найди лучший ход")
    assert "вилка" in out["summary"]


def test_api_lessons_limit_keeps_total(monkeypatch):
    monkeypatch.setattr(lessons, "build", lambda motif=None, limit=None: list(LESSON_CARDS))
    out = web.api_lessons(motif=None, limit=1)
    assert out["shown"] == 1
    assert out["total"] == 3
    assert sum(len(g["cards"]) for g in out["lessons"]) == 1


def test_api_lessons_empty_and_broken(monkeypatch):
    monkeypatch.setattr(lessons, "build", lambda motif=None, limit=None: [])
    out = web.api_lessons()
    assert out["lessons"] == []
    assert out["total"] == 0
    assert out["motifs"] == []

    def boom(*a, **kw):
        raise RuntimeError("битая база")

    monkeypatch.setattr(lessons, "build", boom)
    out = web.api_lessons()
    assert out["lessons"] == []


def test_api_lessons_check_correct_wrong_illegal():
    fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    ok = web.api_lessons_check(web.LessonCheckIn(fen=fen, best_san="Nf3", uci="g1f3"))
    assert ok["correct"] is True
    assert "Nf3" in ok["text"]

    bad = web.api_lessons_check(web.LessonCheckIn(fen=fen, best_san="Nf3", uci="e2e4"))
    assert bad["correct"] is False
    assert bad["played_san"] == "e4"
    assert "Nf3" in bad["text"]

    with pytest.raises(HTTPException) as err:
        web.api_lessons_check(web.LessonCheckIn(fen=fen, best_san="Nf3", uci="e2e5"))
    assert err.value.status_code == 400

    with pytest.raises(HTTPException) as err:
        web.api_lessons_check(web.LessonCheckIn(fen="не fen", best_san="Nf3", uci="g1f3"))
    assert err.value.status_code == 400


def test_api_lessons_check_unknown_best_is_not_crash():
    fen = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    out = web.api_lessons_check(web.LessonCheckIn(fen=fen, best_san="Zz9", uci="g1f3"))
    assert out["correct"] is False
