"""Подсказки уровней 1-2 и рендер уровня 3 — без Stockfish и LLM.

Чистая часть (`position_hint_facts` / `hint_motif_text` / `template.position_hint`)
работает только на детекторах из facts.py, поэтому тесты детерминированы:
позиции задаются FEN, местами подставляются синтетические факты.
"""
import inspect
import re

import chess
import pytest

from coach import validator
from coach.coach import Coach, engine_hint_text, hint_motif_text, position_hint_facts
from coach.template import position_hint

UCI_RE = re.compile(r"\b[a-h][1-8][a-h][1-8][qrbn]?\b")

# чёрные ходят и могут забрать висящую пешку e2 (как в test_loose_pieces)
LOOSE_FEN = "4r3/8/8/8/8/8/4P3/K7 b - - 0 1"
# та же позиция, ход у белых: теперь пешку e2 грозит забрать соперник
THREATS_FEN = "4r3/8/8/8/8/8/4P3/K7 w - - 0 1"
# белый король e1 под шахом чёрного ферзя e2
CHECK_FEN = "4k3/8/8/8/8/8/4q3/4K3 w - - 0 1"
# ладья e1 смотрит сквозь связанного коня e5 на короля e8
PIN_FEN = "4k3/8/5p2/4n3/8/8/8/4R1K1 w - - 0 1"
# конь c7 бьёт ладью a8 и короля e8
FORK_FEN = "r3k3/2N5/8/8/8/8/8/4K3 w - - 0 1"
# у белого короля g1 слабые поля f1, g2, h1 (как в test_weak_squares)
WEAK_FEN = "4k3/8/8/8/8/2P1PP2/5P1P/6K1 w - - 0 1"


def assert_no_concrete_move(text: str) -> None:
    """Уровни 1-2 не имеют права называть ход: ни SAN, ни UCI."""
    assert validator.extract(text) == []
    assert UCI_RE.search(text) is None
    assert "O-O" not in text


def sentence_count(text: str) -> int:
    return len([s for s in re.split(r"[.!?]+", text) if s.strip()])


# ------------------------------------------------------------ сборка фактов --
def test_position_hint_facts_collects_detectors():
    facts = position_hint_facts(chess.Board(PIN_FEN))
    assert facts["pins_opponent"][0]["square"] == "e5"
    assert facts["xray_mine"]  # та же связка видна и как рентген

    facts = position_hint_facts(chess.Board(FORK_FEN))
    assert facts["forks_mine"][0]["piece"] == "конь c7"
    assert "ладью a8" in facts["forks_mine"][0]["targets"]

    facts = position_hint_facts(chess.Board(WEAK_FEN))
    assert facts["weak_squares_me"] == ["f1", "g2", "h1"]

    facts = position_hint_facts(chess.Board(LOOSE_FEN))
    assert [x["square"] for x in facts["loose_opponent"]] == ["e2"]
    assert not facts["in_check"]


def test_hint_position_signature_unchanged():
    sig = inspect.signature(Coach.hint_position)
    assert list(sig.parameters) == ["self", "board", "level", "include_eval"]
    assert sig.parameters["level"].default == 1
    assert sig.parameters["include_eval"].default is True


# -------------------------------------------------------------- уровень 1 ----
def test_level1_loose_is_a_question_without_move():
    text = hint_motif_text(chess.Board(LOOSE_FEN), level=1)
    assert "?" in text
    assert "Какая фигура соперника" in text
    assert "без надёжной защиты" in text
    assert sentence_count(text) <= 2
    assert_no_concrete_move(text)


@pytest.mark.parametrize(
    "fen",
    [LOOSE_FEN, THREATS_FEN, CHECK_FEN, WEAK_FEN, chess.Board().fen()],
)
def test_level1_questions_never_name_a_move(fen):
    for level in (1, 2):
        text = hint_motif_text(chess.Board(fen), level=level)
        assert_no_concrete_move(text)
        if level == 1:
            assert "?" in text
            assert sentence_count(text) <= 2


def test_level1_in_check_asks_how_to_get_out():
    text = hint_motif_text(chess.Board(CHECK_FEN), level=1)
    assert "под шахом" in text
    assert "?" in text
    assert_no_concrete_move(text)


def test_level1_fallback_on_start_position():
    text = hint_motif_text(chess.Board(), level=1)
    assert "форсирующие продолжения" in text
    assert "?" in text
    assert_no_concrete_move(text)
    # пустые факты у шаблона дают тот же фолбэк
    assert "форсирующие продолжения" in position_hint({}, level=1)


# -------------------------------------------------------------- уровень 2 ----
def test_level2_loose_names_target_and_why():
    text = hint_motif_text(chess.Board(LOOSE_FEN), level=2)
    assert "пешк" in text
    assert "e2" in text
    assert "без надёжной защиты" in text
    assert_no_concrete_move(text)


def test_level2_threat_names_my_piece():
    text = hint_motif_text(chess.Board(THREATS_FEN), level=2)
    assert "свою" in text
    assert "пешк" in text
    assert "e2" in text
    assert "соперник грозит забрать" in text
    assert_no_concrete_move(text)


def test_level2_in_check_names_attacker():
    text = hint_motif_text(chess.Board(CHECK_FEN), level=2)
    assert "e2" in text
    assert "шах" in text
    assert_no_concrete_move(text)


def test_level2_xray_names_the_line():
    # настоящая позиция: ладья e1 — сквозь коня e5 — на короля e8
    text = hint_motif_text(chess.Board(PIN_FEN), level=2)
    assert "сквозь" in text
    assert "e1" in text and "e5" in text and "e8" in text
    assert_no_concrete_move(text)

    level1 = hint_motif_text(chess.Board(PIN_FEN), level=1)
    assert "сквозь" in level1 and "?" in level1


def test_overloaded_defender_synthetic_facts():
    facts = {
        "overloaded_opponent": [
            {
                "piece": "ладья",
                "piece_acc": "ладью",
                "square": "d4",
                "targets": ["конь d2", "конь d5"],
            }
        ]
    }
    level1 = hint_motif_text(chess.Board(), facts_like=facts, level=1)
    assert "держит сразу две" in level1 and "?" in level1

    level2 = hint_motif_text(chess.Board(), facts_like=facts, level=2)
    assert "d4" in level2 and "d2" in level2 and "d5" in level2
    assert "держит" in level2
    assert_no_concrete_move(level2)


def test_pin_synthetic_facts():
    facts = {
        "pins_opponent": [
            {"piece": "конь", "piece_acc": "коня", "square": "e5"},
        ]
    }
    level1 = hint_motif_text(chess.Board(), facts_like=facts, level=1)
    assert "связана" in level1 and "?" in level1

    level2 = hint_motif_text(chess.Board(), facts_like=facts, level=2)
    assert "e5" in level2
    assert "связана" in level2
    assert_no_concrete_move(level2)


def test_fork_synthetic_facts():
    facts = {
        "forks_mine": [
            {"piece": "конь c7", "targets": ["ладью a8", "короля e8"]},
        ]
    }
    level1 = hint_motif_text(chess.Board(), facts_like=facts, level=1)
    assert "сразу две" in level1 and "?" in level1

    level2 = hint_motif_text(chess.Board(), facts_like=facts, level=2)
    assert "c7" in level2 and "a8" in level2
    assert "бьёт сразу две" in level2
    assert_no_concrete_move(level2)


def test_trapped_synthetic_facts():
    facts = {
        "trapped_opponent": [
            {
                "piece": "слон",
                "piece_acc": "слона",
                "square": "h1",
                "safe_squares": [],
                "safe_count": 0,
            }
        ]
    }
    level2 = hint_motif_text(chess.Board(), facts_like=facts, level=2)
    assert "h1" in level2
    assert "безопасных полей для отступления нет" in level2
    assert_no_concrete_move(level2)

    facts_me = {
        "trapped_me": [
            {
                "piece": "конь",
                "piece_acc": "коня",
                "square": "a1",
                "safe_squares": ["b3"],
                "safe_count": 1,
            }
        ]
    }
    level2 = hint_motif_text(chess.Board(), facts_like=facts_me, level=2)
    assert "a1" in level2 and "b3" in level2
    assert_no_concrete_move(level2)


def test_weak_squares_level2_synthetic_facts():
    facts_opp = {
        "weak_squares_opponent": ["g2", "h1"],
        "king_opponent": {"open_files": [], "back_rank": False},
    }
    level1 = hint_motif_text(chess.Board(), facts_like=facts_opp, level=1)
    assert "Где у короля соперника слабое поле" in level1

    level2 = hint_motif_text(chess.Board(), facts_like=facts_opp, level=2)
    assert "g2" in level2 and "h1" in level2
    assert "у короля соперника" in level2
    assert_no_concrete_move(level2)

    facts_me = {
        "weak_squares_me": ["f1", "g2"],
        "king_me": {"open_files": ["g"], "back_rank": False},
    }
    level2 = hint_motif_text(chess.Board(), facts_like=facts_me, level=2)
    assert "f1" in level2 and "g2" in level2
    assert "твоего короля" in level2
    assert_no_concrete_move(level2)


def test_level2_fallback():
    text = hint_motif_text(chess.Board(), level=2)
    assert "под ударом" in text
    assert_no_concrete_move(text)


# ------------------------------------------- уровень 3: рендер без движка ---
def test_engine_hint_text_capture_explains_by_facts():
    board = chess.Board("4k2r/8/8/8/8/8/8/4K2R w - - 0 1")
    text = engine_hint_text(board, [chess.Move.from_uci("h1h8")])
    assert "Rxh8" in text
    assert "выигрывает ладью" in text
    assert "линия:" not in text  # PV из одного хода — линии нет


def test_engine_hint_text_mate():
    board = chess.Board(
        "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq - 0 2"
    )
    move = board.parse_san("Qh4#")
    text = engine_hint_text(board, [move], mate=1)
    assert "Qh4#" in text
    assert "мат" in text


def test_engine_hint_text_short_line_and_legality():
    board = chess.Board()
    pv: list[chess.Move] = []
    cur = board.copy()
    for san in ("e4", "e5", "Nf3"):
        move = cur.parse_san(san)
        pv.append(move)
        cur.push(move)
    text = engine_hint_text(board, pv)
    assert "e4 e5 Nf3" in text

    # нелегальный второй ход из PV обрезает линию, а не выдумывает продолжение
    bad_pv = [chess.Move.from_uci("e2e4"), chess.Move.from_uci("e2e5")]
    text = engine_hint_text(board, bad_pv)
    assert "e4" in text
    assert "e5" not in text
    assert "линия:" not in text
