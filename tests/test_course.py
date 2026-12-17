"""Интерактивный курс основ (coach/course.py) и его API — без Stockfish и сети."""
import chess
import pytest
from fastapi import HTTPException

from coach import course, web


@pytest.fixture()
def db(tmp_path, monkeypatch):
    path = tmp_path / "course.db"
    monkeypatch.setattr(course, "DEFAULT_DB", path)
    return path


def test_lessons_data_is_valid():
    assert len(course.LESSONS) >= 6
    ids = [lesson["id"] for lesson in course.LESSONS]
    assert len(ids) == len(set(ids))
    for lesson in course.LESSONS:
        assert lesson["title"] and lesson["steps"]
        kinds = [step["type"] for step in lesson["steps"]]
        assert "theory" in kinds and "task" in kinds
        for step in lesson["steps"]:
            assert step["title"]
            if step["type"] == "theory":
                assert step["text"]
                if step.get("fen"):
                    chess.Board(step["fen"])  # корректный FEN
            else:
                assert step["type"] == "task"
                board = chess.Board(step["fen"])
                assert step["prompt"] and step["hint"] and step["explain"]
                assert step["solutions"] and step["san"]
                for uci in step["solutions"]:
                    move = chess.Move.from_uci(uci)
                    assert move in board.legal_moves, (lesson["id"], step["title"], uci)


def test_list_lessons_progress_and_next(db):
    out = course.list_lessons()
    assert out["total"] == len(course.LESSONS)
    assert out["completed"] == 0
    assert out["summary"] == f"Пройдено 0 из {len(course.LESSONS)} уроков"
    assert out["next_lesson"] == course.LESSONS[0]["id"]
    first = out["lessons"][0]
    assert first["step"] == 0 and first["done"] is False and first["percent"] == 0
    assert first["tasks_count"] >= 1


def test_get_lesson_hides_answers(db):
    lesson = course.get_lesson("basics")
    assert lesson["id"] == "basics"
    assert lesson["step"] == 0 and lesson["done"] is False
    for step in lesson["steps"]:
        assert "solutions" not in step
        assert "explain" not in step
        assert "san" not in step
        if step["type"] == "task":
            assert step["prompt"] and step["hint"] and "fen" in step
        else:
            assert step["text"]
    with pytest.raises(KeyError):
        course.get_lesson("nope")


def test_check_answer_correct_wrong_illegal(db):
    basics = course.LESSONS[0]
    task_index = next(i for i, s in enumerate(basics["steps"]) if s["type"] == "task")
    task = basics["steps"][task_index]
    good = task["solutions"][0]

    ok = course.check_answer("basics", task_index, good)
    assert ok["correct"] is True
    assert ok["title"] == "Верно"
    assert task["explain"] in ok["text"]
    assert ok["best_san"] == task["san"]

    # заведомо неверный, но легальный ход (конь с g1 на h3, если он не в решениях)
    board = chess.Board(task["fen"])
    wrong = next(
        m.uci() for m in board.legal_moves if m.uci() not in task["solutions"]
    )
    bad = course.check_answer("basics", task_index, wrong)
    assert bad["correct"] is False
    assert bad["title"] == "Неверно"
    assert bad["hint"] == task["hint"]
    assert bad["played_san"]

    with pytest.raises(ValueError):
        course.check_answer("basics", task_index, "e2e5")  # нелегальный
    with pytest.raises(ValueError):
        course.check_answer("basics", task_index, "не ход")
    with pytest.raises(ValueError):
        course.check_answer("basics", 0, good)  # это теория, не задание
    with pytest.raises(KeyError):
        course.check_answer("nope", task_index, good)


def test_check_answer_any_solution_and_last_step(db):
    discovered = next(l for l in course.LESSONS if l["id"] == "discovered")
    idx = next(
        i for i, s in enumerate(discovered["steps"]) if s["type"] == "task" and len(s["solutions"]) > 1
    )
    task = discovered["steps"][idx]
    for uci in task["solutions"][:2]:
        out = course.check_answer("discovered", idx, uci.upper())
        assert out["correct"] is True
    assert out["last_step"] is (idx == len(discovered["steps"]) - 1)


def test_save_progress_clamps_and_completes(db):
    lesson = course.LESSONS[0]
    total = len(lesson["steps"])

    saved = course.save_progress(lesson["id"], 1)
    assert saved == {"lesson_id": lesson["id"], "step": 1, "steps_count": total, "done": False}
    mid = course.list_lessons()
    assert mid["lessons"][0]["step"] == 1
    assert mid["lessons"][0]["percent"] == round(100 / total)
    assert course.get_lesson(lesson["id"])["step"] == 1

    saved = course.save_progress(lesson["id"], total + 99)
    assert saved["step"] == total and saved["done"] is True
    done = course.list_lessons()
    assert done["completed"] == 1
    assert done["lessons"][0]["done"] is True
    assert done["next_lesson"] == course.LESSONS[1]["id"]
    assert course.get_lesson(lesson["id"])["done"] is True

    # 0 — начать урок заново
    saved = course.save_progress(lesson["id"], -5)
    assert saved["step"] == 0 and saved["done"] is False

    with pytest.raises(KeyError):
        course.save_progress("nope", 1)


def test_reset_progress_one_and_all(db):
    a, b = course.LESSONS[0]["id"], course.LESSONS[1]["id"]
    course.save_progress(a, len(course.LESSONS[0]["steps"]))
    course.save_progress(b, 1)

    out = course.reset_progress(a)
    assert out["completed"] == 0
    assert course.progress() == {b: 1}

    out = course.reset_progress()
    assert out["completed"] == 0
    assert course.progress() == {}

    with pytest.raises(KeyError):
        course.reset_progress("nope")


def test_course_api_end_to_end(db):
    listing = web.api_course()
    assert listing["total"] == len(course.LESSONS)
    assert listing["completed"] == 0

    lesson = web.api_course_lesson(course.LESSONS[0]["id"])
    assert lesson["steps"] and "solutions" not in lesson["steps"][0]

    with pytest.raises(HTTPException) as err:
        web.api_course_lesson("nope")
    assert err.value.status_code == 404

    task_idx = next(i for i, s in enumerate(lesson["steps"]) if s["type"] == "task")
    task = course.LESSONS[0]["steps"][task_idx]
    ok = web.api_course_check(
        web.CourseCheckIn(lesson_id=lesson["id"], step_index=task_idx, uci=task["solutions"][0])
    )
    assert ok["correct"] is True

    with pytest.raises(HTTPException) as err:
        web.api_course_check(web.CourseCheckIn(lesson_id="nope", step_index=task_idx, uci="e2e4"))
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as err:
        web.api_course_check(web.CourseCheckIn(lesson_id=lesson["id"], step_index=0, uci="e2e4"))
    assert err.value.status_code == 400

    saved = web.api_course_progress(web.CourseProgressIn(lesson_id=lesson["id"], step=len(lesson["steps"])))
    assert saved["saved"]["done"] is True
    assert saved["completed"] == 1
    assert saved["lessons"][0]["done"] is True

    reset = web.api_course_reset(web.CourseResetIn(lesson_id=lesson["id"]))
    assert reset["completed"] == 0
    reset_all = web.api_course_reset(None)
    assert reset_all["completed"] == 0
