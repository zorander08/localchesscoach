import io

import pytest
from fastapi import HTTPException

from coach import puzzles, web

CSV = """PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags,DailyDate
p1,rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1,e2e4 e7e5 g1f3,1200,80,90,10,fork middlegame,https://lichess.org/x,,
p2,rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1,d2d4 d7d5 c2c4,1800,80,70,10,pin endgame,https://lichess.org/y,,
"""


def test_import_deduplicate_filter_and_idempotent(tmp_path):
    db = tmp_path / "puzzles.db"
    assert puzzles.import_csv(io.StringIO(CSV), db, batch_size=1) == 2
    assert puzzles.import_csv(io.StringIO(CSV), db) == 0
    assert puzzles.get_puzzle(db, 1100, 1300, "fork")["puzzle_id"] == "p1"
    assert puzzles.get_puzzle(db, 1000, 1300, "pin") is None


def test_solution_setup_wrong_illegal_and_completion(tmp_path):
    db = tmp_path / "puzzles.db"
    puzzles.import_csv(io.StringIO(CSV), db)
    svc = puzzles.PuzzleService(db)
    puzzle = svc.next(1000, 1300)
    assert puzzle["fen"] == "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
    assert svc.answer(puzzle["token"], "e7e6")["error"] == "wrong"
    assert svc.answer(puzzle["token"], "e7e9")["error"] == "invalid"
    assert svc.answer(puzzle["token"], "e7e4")["error"] == "illegal"
    answer = svc.answer(puzzle["token"], "e7e5")
    assert answer["correct"] and answer["complete"] and answer["reply"] == "Nf3"
    assert svc.answer(puzzle["token"], "e7e5") is None


def test_multi_move_solution_alternates_reply_and_player(tmp_path):
    source = """PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags,DailyDate
chain,rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1,e2e4 e7e5 g1f3 b8c6 f1b5,1400,60,50,1,middlegame,https://lichess.org/chain,,
"""
    db = tmp_path / "chain.db"
    puzzles.import_csv(io.StringIO(source), db)
    service = puzzles.PuzzleService(db)
    task = service.next(0, 2000)
    first = service.answer(task["token"], "e7e5")
    assert first["correct"] and not first["complete"] and first["reply"] == "Nf3"
    second = service.answer(task["token"], "b8c6")
    assert second["correct"] and second["complete"] and second["reply"] == "Bb5"


def test_mate_in_one_accepts_stored_mate(tmp_path):
    source = """PuzzleId,FEN,Moves,Rating,RatingDeviation,Popularity,NbPlays,Themes,GameUrl,OpeningTags,DailyDate
mate,7k/pp3Q2/6K1/8/8/8/8/8 b - - 0 1,a7a6 f7f8,1000,50,80,1,mateIn1,https://lichess.org/mate,,
"""
    db = tmp_path / "mate.db"
    puzzles.import_csv(io.StringIO(source), db)
    service = puzzles.PuzzleService(db)
    task = service.next(0, 2000, "mateIn1")
    answer = service.answer(task["token"], "f7f8")
    assert answer["correct"] and answer["complete"]
    assert "mateIn1" in task["themes"]


def test_empty_or_corrupt_import(tmp_path):
    assert puzzles.get_puzzle(tmp_path / "missing.db") is None
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not sqlite")
    assert puzzles.get_puzzle(broken) is None
    with pytest.raises(ValueError):
        puzzles.import_csv(io.StringIO("PuzzleId,FEN,Moves,Rating\nx,bad,e2e4 e7e5,1\n"), tmp_path / "bad.db")


def test_api_success_empty_and_invalid_answer(monkeypatch, tmp_path):
    db = tmp_path / "puzzles.db"
    puzzles.import_csv(io.StringIO(CSV), db)
    service = puzzles.PuzzleService(db)
    monkeypatch.setattr(web, "PUZZLES", service)
    item = web.api_puzzles_next(1000, 1300, "fork")
    assert not item["empty"] and item["themes"].startswith("fork")
    answer = web.api_puzzles_answer(web.PuzzleAnswerIn(token=item["token"], uci="e7e5"))
    assert answer["correct"]
    with pytest.raises(HTTPException) as exc:
        web.api_puzzles_answer(web.PuzzleAnswerIn(token="missing", uci="e2e4"))
    assert exc.value.status_code == 404
    # В базе есть задачи, но фильтр ни с чем не совпал — это не «база пуста».
    empty_filter = web.api_puzzles_next(0, 500)
    assert empty_filter["empty"] and "фильтр" in empty_filter["message"]
    monkeypatch.setattr(web, "PUZZLES", puzzles.PuzzleService(tmp_path / "empty.db"))
    missing = web.api_puzzles_next()
    assert missing["empty"] and "База задач пуста" in missing["message"]


def test_theme_wildcards_are_literal_and_has_puzzles(tmp_path):
    db = tmp_path / "puzzles.db"
    puzzles.import_csv(io.StringIO(CSV), db)
    assert puzzles.has_puzzles(db) is True
    assert puzzles.has_puzzles(tmp_path / "missing.db") is False
    # % и _ в теме — обычные символы, а не шаблоны LIKE.
    assert puzzles.get_puzzle(db, 0, 4000, "%") is None
    assert puzzles.get_puzzle(db, 0, 4000, "for_") is None
    assert puzzles.get_puzzle(db, 0, 4000, "fork")["puzzle_id"] == "p1"


def test_api_rejects_bad_rating_and_illegal_move(monkeypatch, tmp_path):
    db = tmp_path / "puzzles.db"
    puzzles.import_csv(io.StringIO(CSV), db)
    monkeypatch.setattr(web, "PUZZLES", puzzles.PuzzleService(db))
    with pytest.raises(HTTPException) as exc:
        web.api_puzzles_next(2000, 1000)
    assert exc.value.status_code == 400
    item = web.api_puzzles_next(1000, 1300)
    with pytest.raises(HTTPException) as exc:
        web.api_puzzles_answer(web.PuzzleAnswerIn(token=item["token"], uci="e7e4"))
    assert exc.value.status_code == 400
