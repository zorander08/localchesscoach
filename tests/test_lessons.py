"""Тесты микро-уроков (coach/lessons.py) без движка и сети."""
import chess
import pytest

from coach import drill
from coach.lessons import build, detect_motif, summary

FORK_FEN = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"
PIN_FEN = "4k3/8/2n5/8/2B5/8/8/4K3 w - - 0 1"
XRAY_FEN = "3q3k/8/8/3R4/8/8/8/K3Q3 w - - 0 1"
BACK_RANK_FEN = "6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1"
DISCOVERED_FEN = "3q1k2/8/8/8/8/8/3B4/3RK3 w - - 0 1"
HANGING_FEN = "7k/8/r1B5/8/8/8/8/4K3 w - - 0 1"

MOTIF_CASES = [
    (FORK_FEN, "Nc7", "вилка"),
    (PIN_FEN, "Bb5", "связка"),
    (XRAY_FEN, "Qd1", "рентген"),
    (BACK_RANK_FEN, "Ra8", "последняя горизонталь"),
    (DISCOVERED_FEN, "Bg5", "открытое нападение"),
    (HANGING_FEN, "Bb5", "висячая фигура"),
]


@pytest.mark.parametrize("fen,san,expected", MOTIF_CASES)
def test_detect_each_motif(fen, san, expected):
    board = chess.Board(fen)
    assert detect_motif(board, san) == expected


def test_detect_accepts_move_uci_and_fen_string():
    board = chess.Board(FORK_FEN)
    assert detect_motif(board, chess.Move.from_uci("b5c7")) == "вилка"
    assert detect_motif(board, "b5c7") == "вилка"
    assert detect_motif(FORK_FEN, "Nc7") == "вилка"


def test_detect_no_motif_and_bad_inputs_do_not_crash():
    assert detect_motif(chess.Board(), "e4") is None
    assert detect_motif("это не fen", "e4") is None
    assert detect_motif(None, "e4") is None
    assert detect_motif(chess.Board(), None) is None
    assert detect_motif(chess.Board(), "Ke2") is None  # ход запрещён пешкой e2
    assert detect_motif(chess.Board(), "мусор") is None
    assert detect_motif("", "") is None


def _add(db_path, fen, best, grade="blunder", played="e4"):
    return drill.add_mistake(fen, played, best, "", grade, db_path=db_path)


def test_build_missing_and_empty_db(tmp_path):
    missing = tmp_path / "nope.db"
    assert build(db_path=missing) == []
    assert not missing.exists()  # чтение не создаёт файл

    empty = tmp_path / "empty.db"
    drill.init_db(empty)
    assert build(db_path=empty) == []
    assert build(db_path=empty, motif="вилка") == []


def test_build_cards_shape_and_no_answer_in_texts(tmp_path):
    db = tmp_path / "coach.db"
    for fen, san, _motif in MOTIF_CASES:
        _add(db, fen, san)
    cards = build(db_path=db, limit=None)
    assert len(cards) == 6
    for card in cards:
        assert set(card) == {
            "fen", "best_san", "played_san", "motif",
            "title", "prompt", "hint",
        }
        assert card["prompt"].startswith("Найди лучший ход")
        assert card["title"].startswith("Урок:")
        clean_best = card["best_san"].rstrip("+#!?")
        assert clean_best not in card["prompt"]
        assert clean_best not in card["hint"]


def test_build_dedup_by_fen_and_best(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, FORK_FEN, "Nc7", played="e4")
    _add(db, FORK_FEN, "Nc7", played="d4")  # другой сыгранный ход — дубль урока
    _add(db, FORK_FEN, "Nc7", played="e4")  # полный дубль отсекает drill
    cards = build(db_path=db, motif="вилка")
    assert len(cards) == 1
    assert cards[0]["motif"] == "вилка"


def test_build_motif_filter_and_alias(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, FORK_FEN, "Nc7")
    _add(db, PIN_FEN, "Bb5")
    assert [c["motif"] for c in build(db_path=db, motif="связка")] == ["связка"]
    assert [c["motif"] for c in build(db_path=db, motif="fork")] == ["вилка"]
    assert build(db_path=db, motif="мат") == []
    assert build(db_path=db, motif="несуществующий мотив") == []


def test_build_sorted_by_grade_then_deterministic(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, FORK_FEN, "Nc7", grade="mistake")
    _add(db, HANGING_FEN, "Bb5", grade="blunder")
    _add(db, XRAY_FEN, "Qd1", grade="miss")
    cards = build(db_path=db, limit=None)
    assert [c["motif"] for c in cards] == [
        "висячая фигура",  # blunder первым
        "вилка",           # потом mistake
        "рентген",        # потом miss
    ]
    assert build(db_path=db, limit=None) == cards  # детерминизм
    assert len(build(db_path=db, limit=2)) == 2
    assert build(db_path=db, limit=0) == []


def test_build_skips_broken_fen_cards(tmp_path):
    db = tmp_path / "coach.db"
    drill.add_mistake("битый fen", "e4", "d4", "", "blunder", db_path=db)
    _add(db, FORK_FEN, "Nc7")
    cards = build(db_path=db, limit=None)
    assert [c["motif"] for c in cards] == ["вилка"]


def test_summary_formats():
    assert summary([]) == "Урок: нет позиций"
    assert summary(None) == "Урок: нет позиций"
    assert summary([{"motif": "вилка"}]) == "Урок: вилка (1 позиция)"
    assert summary([{"motif": "вилка"}] * 3) == "Урок: вилка (3 позиции)"
    assert summary([{"motif": "вилка"}] * 5) == "Урок: вилка (5 позиций)"
    mixed = [{"motif": "вилка"}, {"motif": "вилка"}, {"motif": "связка"}]
    assert summary(mixed) == "Урок: вилка (2 позиции), всего 3 позиции"


def test_summary_of_built_cards(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, FORK_FEN, "Nc7", played="e4")
    _add(db, FORK_FEN, "Nc7", played="d4")  # дедуп — одна позиция
    cards = build(db_path=db, motif="вилка")
    assert summary(cards) == "Урок: вилка (1 позиция)"
