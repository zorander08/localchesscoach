"""Тесты профиля игрока (coach/profile.py) на временной базе тренажёра."""
from datetime import datetime

import chess
import pytest

from coach import drill
from coach.profile import recent_for_phrase, retrievability, snapshot, weak_spots

FORK_FEN = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"
START_FEN = chess.Board().fen()
TODAY_DT = datetime(2026, 1, 16, 12, 0, 0)


def _add(db_path, fen, played, best, grade, when):
    # ``now`` как datetime: created_at ложится ровно в заданный день.
    return drill.add_mistake(fen, played, best, "", grade, db_path=db_path, now=when)


def _at(day, hour=12):
    return datetime(2026, 1, day, hour, 0, 0)


def _fork_db(db_path):
    """4 зевка вилки конём (14, 15, 16 и 5 января) + 2 ошибки пешкой."""
    _add(db_path, FORK_FEN, "e4", "Nc7", "blunder", _at(16))
    _add(db_path, FORK_FEN, "d4", "Nc7", "blunder", _at(15))
    _add(db_path, FORK_FEN, "c4", "Nc7", "blunder", _at(14))
    _add(db_path, FORK_FEN, "Nf3", "Nc7", "blunder", _at(5))
    _add(db_path, START_FEN, "e4", "d4", "mistake", _at(16))
    _add(db_path, START_FEN, "c4", "d4", "mistake", _at(10))
    return db_path


def test_snapshot_missing_db_is_empty_and_not_created(tmp_path):
    db = tmp_path / "absent.db"
    snap = snapshot(db_path=db, now=TODAY_DT)
    assert snap["total"] == 0
    assert snap["by_grade"] == {"blunder": 0, "mistake": 0, "miss": 0}
    assert snap["by_piece"] == {
        "king": 0, "pawn": 0, "knight": 0,
        "bishop": 0, "rook": 0, "queen": 0,
    }
    assert snap["by_phase"] == {"opening": 0, "middlegame": 0, "endgame": 0}
    assert "by_motif" not in snap
    assert snap["due_today"] == 0
    assert snap["last7"] == 0 and snap["last30"] == 0
    assert snap["streak_days"] == 0
    assert snap["top_weakness"] is None
    assert len(snap["trend"]) == 14
    assert snap["trend"][0] == ("2026-01-03", 0)
    assert snap["trend"][-1] == ("2026-01-16", 0)
    assert weak_spots(db_path=db) == []
    assert recent_for_phrase(db_path=db, now=TODAY_DT) is None
    assert not db.exists()


def test_snapshot_and_phrase_on_broken_file(tmp_path):
    db = tmp_path / "broken.db"
    db.write_text("это не sqlite", encoding="utf-8")
    snap = snapshot(db_path=db, now=TODAY_DT)
    assert snap["total"] == 0
    assert weak_spots(db_path=db) == []


def test_snapshot_empty_existing_db(tmp_path):
    db = tmp_path / "empty.db"
    drill.init_db(db)
    snap = snapshot(db_path=db, now=TODAY_DT)
    assert snap["total"] == 0
    assert snap["trend"] == [
        (f"2026-01-{day:02d}", 0) for day in range(3, 17)
    ]


def test_snapshot_main(tmp_path):
    db = _fork_db(tmp_path / "coach.db")
    snap = snapshot(db_path=db, now=TODAY_DT)
    assert snap["total"] == 6
    assert snap["by_grade"] == {"blunder": 4, "mistake": 2, "miss": 0}
    assert snap["by_piece"]["knight"] == 4
    assert snap["by_piece"]["pawn"] == 2
    assert snap["by_motif"] == {"вилка": 4}
    # Стартовая позиция — opening, вилка на почти пустой доске — endgame.
    assert snap["by_phase"] == {"opening": 2, "middlegame": 0, "endgame": 4}
    assert snap["due_today"] == 6
    assert snap["last7"] == 5   # 10..16 января включительно
    assert snap["last30"] == 6
    assert snap["streak_days"] == 3  # 14, 15, 16 января подряд
    assert snap["top_weakness"] == "чаще всего: зевок вилки конём, 4 из 6"
    trend = dict(snap["trend"])
    assert len(snap["trend"]) == 14
    assert trend["2026-01-16"] == 2
    assert trend["2026-01-15"] == 1
    assert trend["2026-01-14"] == 1
    assert trend["2026-01-10"] == 1
    assert trend["2026-01-05"] == 1
    assert trend["2026-01-03"] == 0
    assert trend["2026-01-04"] == 0


def test_snapshot_without_detectable_motif_has_no_by_motif(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, START_FEN, "e4", "d4", "mistake", _at(16))
    snap = snapshot(db_path=db, now=TODAY_DT)
    assert "by_motif" not in snap
    assert snap["top_weakness"] == "чаще всего: ошибка пешкой, 1 из 1"


def test_weak_spots(tmp_path):
    db = _fork_db(tmp_path / "coach.db")
    spots = weak_spots(db_path=db)
    assert len(spots) == 2
    top = spots[0]
    assert top["grade"] == "blunder"
    assert top["motif"] == "вилка"
    assert top["piece"] == "knight"
    assert top["count"] == 4
    assert top["total"] == 6
    assert top["label"] == "зевок вилки конём"
    assert top["description"] == "зевок вилки конём — 4 из 6"
    assert spots[1]["label"] == "ошибка пешкой"
    assert weak_spots(db_path=db, limit=1) == spots[:1]
    assert weak_spots(db_path=db, limit=0) == []


def test_recent_for_phrase_counts_last_7_days(tmp_path):
    db = _fork_db(tmp_path / "coach.db")
    # В последние 7 дней вилок 3 (13…16 января), четвёртая была 5 января.
    expected = "это твой 3-й зевок вилки конём за неделю"
    assert recent_for_phrase(db_path=db, now=TODAY_DT) == expected
    assert recent_for_phrase(db_path=db, motif="вилка", now=TODAY_DT) == expected
    assert recent_for_phrase(db_path=db, motif="fork", now=TODAY_DT) == expected
    assert recent_for_phrase(db_path=db, motif="связка", now=TODAY_DT) is None


def test_recent_for_phrase_needs_at_least_three(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, FORK_FEN, "e4", "Nc7", "blunder", _at(16))
    _add(db, FORK_FEN, "d4", "Nc7", "blunder", _at(15))
    assert recent_for_phrase(db_path=db, now=TODAY_DT) is None
    assert recent_for_phrase(db_path=db, motif="вилка", now=TODAY_DT) is None
    _add(db, FORK_FEN, "c4", "Nc7", "blunder", _at(14))
    assert recent_for_phrase(db_path=db, now=TODAY_DT) is not None


def test_recent_for_phrase_outside_window_does_not_count(tmp_path):
    db = tmp_path / "coach.db"
    for index, day in enumerate((9, 8, 7)):  # все раньше окна 10..16 января
        _add(db, FORK_FEN, f"played{index}", "Nc7", "blunder", _at(day))
    assert recent_for_phrase(db_path=db, motif="вилка", now=TODAY_DT) is None
    # Но в профиль они попадают: мотив виден, неделя не при чём.
    snap = snapshot(db_path=db, now=TODAY_DT)
    assert snap["by_motif"] == {"вилка": 3}
    assert snap["last7"] == 0
    assert snap["streak_days"] == 0


def test_streak_survives_until_end_of_today(tmp_path):
    db = tmp_path / "coach.db"
    _add(db, START_FEN, "e4", "d4", "mistake", _at(15))
    _add(db, START_FEN, "c4", "d4", "mistake", _at(14))
    # Сегодня (16-го) ещё ничего нет, но серия не оборвана до конца дня.
    assert snapshot(db_path=db, now=TODAY_DT)["streak_days"] == 2


def test_retrievability_fsrs_v4_curve():
    # R(t, S) = (1 + t / (9S))^-1; при t = S ровно 0.9.
    assert retrievability(0, 10) == pytest.approx(1.0)
    assert retrievability(10, 10) == pytest.approx(0.9)
    assert retrievability(90, 10) == pytest.approx(0.5)
    assert retrievability(10, 0) == 0.0
    values = [retrievability(days, 10) for days in (1, 10, 30, 100)]
    assert values == sorted(values, reverse=True)
