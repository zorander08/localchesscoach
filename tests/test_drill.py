"""Тесты тренажёра ошибок (coach/drill.py) на временной базе."""
import tempfile
import types
from datetime import date, datetime, timedelta
from pathlib import Path

import chess
import pytest

from coach import drill
from coach.cli import cmd_drill, cmd_review

DAY0 = date(2026, 1, 1)
FEN = chess.Board().fen()


@pytest.fixture()
def db_path():
    """Временная SQLite-база в tempfile-директории (после теста удаляется)."""
    with tempfile.TemporaryDirectory() as tmp:
        # вложенная папка: заодно проверяем, что init_db создаёт каталоги сам
        yield Path(tmp) / "data" / "coach.db"


def _add(db_path, fen=FEN, played="e4", best="d4", line="d4 Nf6", grade="blunder", now=DAY0):
    return drill.add_mistake(
        fen, played, best, line, grade, db_path=db_path, now=now
    )


def test_init_db_creates_folder_and_table(db_path):
    assert not db_path.exists()
    created = drill.init_db(db_path)
    assert created == db_path
    assert db_path.exists()
    assert drill.stats(db_path=db_path)["total"] == 0


def test_add_mistake(db_path):
    drill.init_db(db_path)
    card_id = _add(db_path)

    card = drill.get_card(card_id, db_path=db_path)
    assert card["fen"] == FEN
    assert card["played_san"] == "e4"
    assert card["best_san"] == "d4"
    assert card["best_line"] == "d4 Nf6"
    assert card["grade"] == "blunder"
    assert card["due_at"] == DAY0.isoformat()  # новая карточка — сразу на сегодня
    assert card["interval_days"] == 0
    assert card["ease"] == 2.5
    assert card["reps"] == 0
    assert card["lapses"] == 0


def test_add_mistake_no_duplicates(db_path):
    drill.init_db(db_path)
    first = _add(db_path)
    again = _add(db_path)  # та же позиция + тот же ход + тот же лучший ход
    assert again == first
    assert drill.stats(db_path=db_path)["total"] == 1

    # другой лучший ход — уже другая карточка
    other = _add(db_path, best="Nf3")
    assert other != first
    assert drill.stats(db_path=db_path)["total"] == 2


def test_best_line_accepts_list(db_path):
    drill.init_db(db_path)
    card_id = drill.add_mistake(
        FEN, "e4", "d4", ["d4", "Nf6", "c4"], "mistake", db_path=db_path, now=DAY0
    )
    assert drill.get_card(card_id, db_path=db_path)["best_line"] == "d4 Nf6 c4"


def test_due_cards(db_path):
    drill.init_db(db_path)
    for i in range(3):
        _add(db_path, played=f"e{i}", best=f"d{i}")

    # все три карточки созданы на DAY0 — в этот день они и due
    due = drill.due_cards(limit=10, now=DAY0, db_path=db_path)
    assert len(due) == 3

    # до дня создания их ещё нет
    assert drill.due_cards(now=DAY0 - timedelta(days=1), db_path=db_path) == []

    # limit работает
    assert len(drill.due_cards(limit=2, now=DAY0, db_path=db_path)) == 2


def test_interval_grows_on_success(db_path):
    drill.init_db(db_path)
    card_id = _add(db_path)

    first = drill.record_result(card_id, True, now=DAY0, db_path=db_path)
    assert first["reps"] == 1
    assert first["interval_days"] == 1
    assert first["due_at"] == (DAY0 + timedelta(days=1)).isoformat()
    # карточка уехала в будущее — на DAY0 её больше нет в due
    assert drill.due_cards(now=DAY0, db_path=db_path) == []

    second_day = DAY0 + timedelta(days=1)
    second = drill.record_result(card_id, True, now=second_day, db_path=db_path)
    assert second["interval_days"] == 3
    assert second["due_at"] == (second_day + timedelta(days=3)).isoformat()

    third_day = second_day + timedelta(days=3)
    third = drill.record_result(card_id, True, now=third_day, db_path=db_path)
    assert third["interval_days"] == 7
    assert third["reps"] == 3

    # дальше интервал растёт через ease (7 * 2.5 = 18)
    fourth_day = third_day + timedelta(days=7)
    fourth = drill.record_result(card_id, True, now=fourth_day, db_path=db_path)
    assert fourth["interval_days"] > third["interval_days"]


def test_interval_resets_on_failure_and_ease_floor(db_path):
    drill.init_db(db_path)
    card_id = _add(db_path)
    drill.record_result(card_id, True, now=DAY0, db_path=db_path)
    ease_after_success = drill.get_card(card_id, db_path=db_path)["ease"]

    failed = drill.record_result(card_id, False, now=DAY0, db_path=db_path)
    assert failed["interval_days"] == 0
    assert failed["due_at"] == DAY0.isoformat()  # снова сегодня
    assert failed["reps"] == 0
    assert failed["lapses"] == 1
    # успех в нашей бинарной схеме = q4 по SM-2 (ease не меняется),
    # провал = q2: EF' = 2.5 + (0.1 - 3*(0.08 + 3*0.02)) = 2.5 - 0.32 = 2.18
    assert ease_after_success == 2.5
    assert failed["ease"] == pytest.approx(2.18)
    assert failed["ease"] >= 1.3

    # ease никогда не падает ниже 1.3, сколько ни проваливай
    for _ in range(10):
        failed = drill.record_result(card_id, False, now=DAY0, db_path=db_path)
    assert failed["ease"] == 1.3
    assert failed["lapses"] == 11


def test_stats(db_path):
    drill.init_db(db_path)
    # Пустая база: старые ключи на месте, новые честно пустые/None.
    assert drill.stats(db_path=db_path, now=DAY0) == {
        "total": 0, "count": 0, "due_today": 0, "due": 0,
        "by_grade": {"blunder": 0, "mistake": 0, "miss": 0},
        "by_piece": {
            "king": 0, "pawn": 0, "knight": 0, "bishop": 0, "rook": 0, "queen": 0,
        },
        "due_this_week": 0, "due_week": 0,
        "avg_ease": None, "average_ease": None,
        "next_due": None, "next_due_date": None,
        "focus": None, "focus_grade": None, "focus_grade_count": 0,
        "focus_piece": None, "focus_piece_count": 0,
    }

    first = _add(db_path)
    _add(db_path, played="c4", best="Nf3")
    st = drill.stats(db_path=db_path, now=DAY0)
    assert st["total"] == 2
    assert st["due_today"] == 2

    # после успеха первая карточка уезжает на завтра — на сегодня остаётся одна
    drill.record_result(first, True, now=DAY0, db_path=db_path)
    st = drill.stats(db_path=db_path, now=DAY0)
    assert st["total"] == 2
    assert st["due_today"] == 1


def test_cli_drill_stats_only(db_path, capsys):
    drill.init_db(db_path)
    _add(db_path)
    cmd_drill(types.SimpleNamespace(limit=10, stats=True, db=str(db_path)))
    out = capsys.readouterr().out
    assert "Карточек всего: 1" in out
    assert "на сегодня: 1" in out


def test_cli_drill_empty_db_hints_review(db_path, capsys):
    cmd_drill(types.SimpleNamespace(limit=10, stats=False, db=str(db_path)))
    out = capsys.readouterr().out
    assert "пуста" in out
    assert "python -m coach review --pgn" in out


def test_cli_drill_correct_and_wrong(db_path, capsys, monkeypatch):
    drill.init_db(db_path)
    _add(db_path, played="e4", best="d4", line="d4 Nf6 c4")

    answers = iter(["Nf3", "d4"])  # сначала неверный ход, потом верный
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    cmd_drill(types.SimpleNamespace(limit=10, stats=False, db=str(db_path)))
    out = capsys.readouterr().out
    assert "Не то" in out
    assert "Лучшая линия: d4 Nf6 c4" in out

    # провал оставил карточку на сегодня, поэтому второй запуск её и встретил
    monkeypatch.setattr("builtins.input", lambda prompt="": "d4")
    cmd_drill(types.SimpleNamespace(limit=10, stats=False, db=str(db_path)))
    out = capsys.readouterr().out
    assert "Верно!" in out


def test_stats_by_grade_piece_ease_week_and_next_due(db_path):
    drill.init_db(db_path)
    first = _add(db_path, played="e4", best="d4", grade="blunder", now=DAY0)
    _add(db_path, played="c4", best="Nf3", grade="blunder", now=DAY0 + timedelta(days=3))
    _add(db_path, played="Nf3", best="Qh5", grade="mistake", now=DAY0 + timedelta(days=10))
    _add(db_path, played="d4", best="e4", grade="miss", now=DAY0)

    st = drill.stats(db_path=db_path, now=DAY0)
    assert st["by_grade"] == {"blunder": 2, "mistake": 1, "miss": 1}
    # фигура лучшего хода: d4/e4 — пешки, Nf3 — конь, Qh5 — ферзь
    assert st["by_piece"]["pawn"] == 2
    assert st["by_piece"]["knight"] == 1
    assert st["by_piece"]["queen"] == 1
    assert st["due_today"] == 2  # первая и четвёртая (срок = DAY0)
    # неделя = срок <= DAY0+7: первые, вторая (+3) и четвёртая; +10 не входит
    assert st["due_this_week"] == 3
    assert st["due_week"] == 3
    assert st["next_due"] == (DAY0 + timedelta(days=3)).isoformat()
    assert st["next_due_date"] == st["next_due"]
    assert st["avg_ease"] == pytest.approx(2.5)
    assert st["average_ease"] == st["avg_ease"]

    # фокус: самый частый грейд — blunder, фигура лучшего хода — pawn
    assert st["focus_grade"] == "blunder"
    assert st["focus_grade_count"] == 2
    assert st["focus_piece"] == "pawn"
    assert st["focus_piece_count"] == 2
    assert st["focus"].startswith("Фокус:")
    assert "blunder" in st["focus"]
    assert "2 из 4" in st["focus"]
    assert "pawn" in st["focus"]

    # провал одной карточки: ease 2.5 -> 2.18, средняя по четырём — 2.42
    drill.record_result(first, False, now=DAY0, db_path=db_path)
    st = drill.stats(db_path=db_path, now=DAY0)
    assert st["avg_ease"] == pytest.approx(2.42)
    assert st["due_today"] == 2  # провал оставил карточку на сегодня


def test_stats_focus_tie_breaks_are_deterministic(db_path):
    drill.init_db(db_path)
    _add(db_path, played="e4", best="Nf3", grade="blunder", now=DAY0)
    _add(db_path, played="c4", best="d4", grade="mistake", now=DAY0)

    st = drill.stats(db_path=db_path, now=DAY0)
    # по 1 карточке: грейд — более тяжёлый (blunder), фигура — по алфавиту
    assert st["focus_grade"] == "blunder"
    assert st["focus_piece"] == "knight"


def test_cli_drill_stats_shows_extended_summary(db_path, capsys):
    drill.init_db(db_path)
    _add(db_path, played="e4", best="d4", grade="blunder", now=DAY0)
    _add(db_path, played="c4", best="Nf3", grade="mistake", now=DAY0)

    cmd_drill(types.SimpleNamespace(limit=10, stats=True, db=str(db_path)))
    out = capsys.readouterr().out
    assert "Карточек всего: 2" in out
    assert "Фокус:" in out
    assert "По грейдам:" in out
    assert "blunder — 1" in out
    assert "mistake — 1" in out
    assert "miss — 0" in out
    assert "На неделю" in out
    assert "Средняя лёгкость (ease): 2.50" in out


def test_cli_drill_no_due_shows_next_date(db_path, capsys):
    drill.init_db(db_path)
    future = date.today() + timedelta(days=3)
    _add(db_path, played="e4", best="d4", grade="blunder", now=future)

    # карточек на сегодня нет — ввод не понадобится, сразу покажется дата
    cmd_drill(types.SimpleNamespace(limit=10, stats=False, db=str(db_path)))
    out = capsys.readouterr().out
    assert "План на сегодня: 0 карточек" in out
    assert "На сегодня всё; ближайшее повторение —" in out
    assert future.isoformat() in out


def test_cli_drill_session_summary(db_path, capsys, monkeypatch):
    drill.init_db(db_path)
    _add(db_path, played="e4", best="d4", grade="blunder", now=DAY0)
    _add(db_path, played="c4", best="Nf3", grade="mistake", now=DAY0)

    answers = iter(["d4", "e4"])  # первый — верно, второй — неверно
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    cmd_drill(types.SimpleNamespace(limit=10, stats=False, db=str(db_path)))
    out = capsys.readouterr().out
    assert "Итог сессии: верно — 1, неверно — 1" in out
    assert "Перенеслось на завтра и дальше: 1" in out
    assert "За неделю: 2 повторения, точность 50%." in out
    # верная карточка уехала в будущее, неверная осталась на сегодня
    assert drill.stats(db_path=db_path)["due_today"] == 1


def _fake_review_coach(db_path):
    """Фейковый Coach для cmd_review: пишет как настоящий при include_drill."""

    class FakeCoach:
        def __init__(self):
            self.engine = types.SimpleNamespace(close=lambda: None)
            self.review_kwargs = None

        def review(self, game, **kwargs):
            self.review_kwargs = kwargs
            if kwargs.get("include_drill"):
                drill.add_mistake(
                    FEN, "e4", "d4", "d4 Nf6", "blunder", db_path=db_path
                )
                drill.add_mistake(
                    FEN, "c4", "Nf3", "", "mistake", db_path=db_path
                )
                # дубль: INSERT OR IGNORE не должен увеличить счётчик новых
                drill.add_mistake(
                    FEN, "e4", "d4", "d4 Nf6", "blunder", db_path=db_path
                )
            return [
                types.SimpleNamespace(
                    grade="blunder", san="e4", winpct_loss=42.0, text="зевок в тесте"
                )
            ]

    return FakeCoach()


def _review_args(pgn_path, db_path, no_drill=False):
    # **{...} — потому что "all" неудобно писать обычным kwargs
    return types.SimpleNamespace(**{
        "pgn": str(pgn_path),
        "me": "both",
        "level": 3,
        "all": False,
        "no_drill": no_drill,
        "db": str(db_path),
    })


def _write_minimal_pgn(tmp_path):
    pgn_path = tmp_path / "game.pgn"
    pgn_path.write_text(
        '[Event "test"]\n[White "A"]\n[Black "B"]\n\n1. e4 e5 *\n',
        encoding="utf-8",
    )
    return pgn_path


def test_cmd_review_reports_new_drill_cards(db_path, capsys, monkeypatch, tmp_path):
    drill.init_db(db_path)
    fake = _fake_review_coach(db_path)
    monkeypatch.setattr("coach.cli._make_coach", lambda args: fake)

    cmd_review(_review_args(_write_minimal_pgn(tmp_path), db_path))
    out = capsys.readouterr().out
    assert "В тренажёр добавлено новых карточек: 2" in out
    assert fake.review_kwargs["include_drill"] is True
    assert fake.review_kwargs["drill_db_path"] == str(db_path)
    assert drill.stats(db_path=db_path)["total"] == 2


def test_cmd_review_no_drill_skips_added_line(db_path, capsys, monkeypatch, tmp_path):
    drill.init_db(db_path)
    fake = _fake_review_coach(db_path)
    monkeypatch.setattr("coach.cli._make_coach", lambda args: fake)

    cmd_review(_review_args(_write_minimal_pgn(tmp_path), db_path, no_drill=True))
    out = capsys.readouterr().out
    assert "добавлено новых карточек" not in out
    assert fake.review_kwargs["include_drill"] is False
    assert drill.stats(db_path=db_path)["total"] == 0


# ----------------------------------------------------------------------
# Дневной план, недельный отчёт и CLI под ежедневную программу
# ----------------------------------------------------------------------
PLAN_DAY = date(2026, 1, 10)


def _plan_db(db_path):
    """База для daily_plan на PLAN_DAY: повторённые, проваленная, новые, будущая.

    Возвращает id по именам: ранняя повторённая (due 01-02), поздняя
    повторённая (due 01-06), проваленная (due 01-07, reps сброшен в 0,
    но lapses=1 — новой её не считаем), две новые (due 01-09 и 01-10)
    и одна будущая новая (due 01-13).
    """
    drill.init_db(db_path)
    ids = {}
    ids["early"] = _add(db_path, played="e4", best="d4", now=date(2026, 1, 1))
    drill.record_result(ids["early"], True, now=date(2026, 1, 1), db_path=db_path)
    ids["late"] = _add(db_path, played="c4", best="Nf3", now=date(2026, 1, 5))
    drill.record_result(ids["late"], True, now=date(2026, 1, 5), db_path=db_path)
    ids["failed"] = _add(db_path, played="d4", best="e4", now=date(2026, 1, 7))
    drill.record_result(ids["failed"], False, now=date(2026, 1, 7), db_path=db_path)
    ids["new1"] = _add(db_path, played="a4", best="a3", now=date(2026, 1, 9))
    ids["new2"] = _add(db_path, played="b4", best="b3", now=PLAN_DAY)
    ids["future"] = _add(
        db_path, played="g4", best="g3", now=PLAN_DAY + timedelta(days=3)
    )
    return ids


def test_daily_plan_order_due_before_new(db_path):
    ids = _plan_db(db_path)
    plan = drill.daily_plan(db_path=db_path, limit=8, new_limit=3, now=PLAN_DAY)
    assert [c["id"] for c in plan["cards"]] == [
        ids["early"], ids["late"], ids["failed"], ids["new1"], ids["new2"],
    ]
    assert [c["is_new"] for c in plan["cards"]] == [False, False, False, True, True]
    assert plan["due_count"] == 3
    assert plan["new_count"] == 2
    assert plan["due_total"] == 3
    assert plan["new_total"] == 2
    assert plan["estimate_minutes"] == pytest.approx(2.5)
    assert plan["next_due"] == (PLAN_DAY + timedelta(days=3)).isoformat()
    assert plan["today"] == PLAN_DAY.isoformat()


def test_daily_plan_limits(db_path):
    _plan_db(db_path)
    # Общий limit режет хвост (новые), просроченные остаются первыми.
    plan = drill.daily_plan(db_path=db_path, limit=3, new_limit=3, now=PLAN_DAY)
    assert plan["due_count"] == 3 and plan["new_count"] == 0
    assert len(plan["cards"]) == 3
    assert plan["estimate_minutes"] == pytest.approx(1.5)
    # new_limit режет новые, даже если место в общем limit ещё есть.
    plan = drill.daily_plan(db_path=db_path, limit=8, new_limit=1, now=PLAN_DAY)
    assert plan["due_count"] == 3 and plan["new_count"] == 1
    assert len(plan["cards"]) == 4
    plan = drill.daily_plan(db_path=db_path, limit=8, new_limit=0, now=PLAN_DAY)
    assert plan["new_count"] == 0 and len(plan["cards"]) == 3
    plan = drill.daily_plan(db_path=db_path, limit=0, new_limit=3, now=PLAN_DAY)
    assert plan["cards"] == [] and plan["new_count"] == 0 and plan["due_count"] == 0


def test_daily_plan_empty_db_and_next_due(db_path):
    drill.init_db(db_path)
    plan = drill.daily_plan(db_path=db_path, now=PLAN_DAY)
    assert plan["cards"] == []
    assert plan["new_count"] == 0 and plan["due_count"] == 0
    assert plan["estimate_minutes"] == 0.0
    assert plan["next_due"] is None

    future = PLAN_DAY + timedelta(days=2)
    _add(db_path, played="e4", best="d4", now=future)
    plan = drill.daily_plan(db_path=db_path, now=PLAN_DAY)
    assert plan["cards"] == []  # будущая новая карточка в сегодняшний план не идёт
    assert plan["next_due"] == future.isoformat()


def _at_dt(day, hour=12):
    return datetime(2026, 1, day, hour, 0, 0)


def test_week_report_counts_on_temp_db(db_path):
    drill.init_db(db_path)
    today = _at_dt(16)
    # A создана 05.01 (вне окна), ответы: верно 12-го, верно 13-го, неверно 16-го.
    a = drill.add_mistake(FEN, "e4", "d4", "", "blunder", db_path=db_path, now=_at_dt(5))
    drill.record_result(a, True, now=_at_dt(12), db_path=db_path)
    drill.record_result(a, True, now=_at_dt(13), db_path=db_path)
    drill.record_result(a, False, now=_at_dt(16), db_path=db_path)
    # B создана 15.01 (в окне), ответы в тот же день: верно и неверно.
    b = drill.add_mistake(FEN, "c4", "Nf3", "", "mistake", db_path=db_path, now=_at_dt(15))
    drill.record_result(b, True, now=_at_dt(15), db_path=db_path)
    drill.record_result(b, False, now=_at_dt(15), db_path=db_path)
    # C создана 16.01 (в окне), без ответов. D создана и повторена 09.01 — вне окна.
    drill.add_mistake(FEN, "d4", "e4", "", "miss", db_path=db_path, now=_at_dt(16))
    d = drill.add_mistake(FEN, "a4", "a3", "", "mistake", db_path=db_path, now=_at_dt(9))
    drill.record_result(d, True, now=_at_dt(9), db_path=db_path)

    rep = drill.week_report(db_path=db_path, now=today)
    assert rep["reviews"] == 5
    assert rep["repeated"] == rep["total_reviews"] == rep["reviewed"] == 5
    assert rep["correct"] == 3
    assert rep["wrong"] == 2 and rep["incorrect"] == 2
    assert rep["accuracy"] == pytest.approx(60.0)
    assert rep["accuracy_percent"] == rep["accuracy"]
    assert rep["new_cards"] == 2 and rep["new_count"] == 2
    assert rep["trend"] == [
        ("2026-01-10", 0), ("2026-01-11", 0), ("2026-01-12", 1),
        ("2026-01-13", 1), ("2026-01-14", 0), ("2026-01-15", 2),
        ("2026-01-16", 1),
    ]
    assert rep["created_trend"][-2:] == [("2026-01-15", 1), ("2026-01-16", 1)]
    assert rep["top_weakness"] is not None and "из 4" in rep["top_weakness"]
    assert rep["start"] == "2026-01-10" and rep["end"] == "2026-01-16"


def test_week_report_empty_db(db_path):
    drill.init_db(db_path)
    rep = drill.week_report(db_path=db_path, now=_at_dt(16))
    assert rep["reviews"] == 0 and rep["correct"] == 0 and rep["wrong"] == 0
    assert rep["accuracy"] is None and rep["accuracy_percent"] is None
    assert rep["new_cards"] == 0
    assert rep["top_weakness"] is None
    assert len(rep["trend"]) == 7 and all(c == 0 for _, c in rep["trend"])
    assert rep["trend"][0][0] == "2026-01-10" and rep["trend"][-1][0] == "2026-01-16"


def test_cli_drill_prints_fake_daily_plan_and_weakness(db_path, capsys, monkeypatch):
    drill.init_db(db_path)
    card_id = _add(db_path)  # срок DAY0 давно прошёл — карточка в плане настоящая
    card = drill.get_card(card_id, db_path=db_path)

    def fake_plan(db_path=None, limit=8, new_limit=3, now=None, **kwargs):
        return {
            "cards": [card],
            "new_count": 1,
            "due_count": 0,
            "estimate_minutes": 0.5,
            "next_due": None,
        }

    monkeypatch.setattr("coach.drill.daily_plan", fake_plan)
    monkeypatch.setattr(
        "coach.profile.snapshot",
        lambda db_path=None, now=None: {
            "top_weakness": "чаще всего: зевок пешкой, 1 из 1",
            "trend": [],
            "total": 1,
        },
    )
    monkeypatch.setattr("builtins.input", lambda prompt="": "d4")
    cmd_drill(types.SimpleNamespace(limit=10, stats=False, db=str(db_path)))
    out = capsys.readouterr().out
    assert "План на сегодня: 1 карточка (~0.5 мин), из них новых 1." in out
    assert "Слабое место: чаще всего: зевок пешкой, 1 из 1." in out
    assert "Итог сессии: верно — 1, неверно — 0" in out
    assert "За неделю: 1 повторение, точность 100%." in out


def test_cli_drill_report_with_fake_week_report(db_path, capsys, monkeypatch):
    drill.init_db(db_path)

    def fake_week_report(db_path=None, now=None, **kwargs):
        return {
            "reviews": 9,
            "correct": 6,
            "wrong": 3,
            "accuracy": 66.7,
            "new_cards": 4,
            "top_weakness": "чаще всего: тестовая слабость, 2 из 3",
            "trend": [
                ("2026-01-10", 0), ("2026-01-11", 1), ("2026-01-12", 2),
                ("2026-01-13", 1), ("2026-01-14", 0), ("2026-01-15", 3),
                ("2026-01-16", 5),
            ],
        }

    monkeypatch.setattr("coach.drill.week_report", fake_week_report)
    cmd_drill(types.SimpleNamespace(
        limit=10, stats=False, db=str(db_path), report=True
    ))
    out = capsys.readouterr().out
    assert "Отчёт за неделю:" in out
    assert "Повторений: 9 (верно — 6, неверно — 3)." in out
    assert "Точность: 66.7%." in out
    assert "Новых карточек: 4." in out
    assert "Топ-слабость: чаще всего: тестовая слабость, 2 из 3." in out
    assert "2026-01-10 |  0" in out
    assert "2026-01-11 | # 1" in out
    assert "2026-01-16 | ##### 5" in out

    # То же через алиас --week (атрибут week, без report).
    cmd_drill(types.SimpleNamespace(
        limit=10, stats=False, db=str(db_path), week=True
    ))
    out = capsys.readouterr().out
    assert "Отчёт за неделю:" in out
    assert "Повторений: 9" in out
