"""Речь тренера: коротко, конкретно и только по фактам.

Новый стиль (после жалобы «комментарии бессмысленные»):
- плохой ход: вердикт → одна конкретная причина (мат, потеря фигуры,
  связка, рентген…) → чем лучше было сыграть и почему;
- хороший ход: короткая похвала и только осмысленный факт (мат, материал,
  вскрытое нападение, угроза, проходная), без «рентгенов» и «открытых
  линий», которые на деле описывали угрозы соперника.

Сохраняем инварианты: детерминизм по seed, антиповтор зачинов, пустые facts
не роняют, сигнатуры explain/praise/hint/position_hint не меняются, ходы в
тексте проходят validator.violations.
"""
import copy
import inspect
import re

from coach import validator
from coach.coach import Coach
from coach.template import explain, hint, opener_of, position_hint, praise


def sentence_count(text: str) -> int:
    parts = re.split(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z])", text.strip())
    return len([p for p in parts if p.strip()])


def _blunder_facts() -> dict:
    return {
        "move_number": 3,
        "played": {
            "san": "Qh5",
            "grade": "blunder",
            "winpct_before": 50.0,
            "winpct_after": 3.0,
            "winpct_loss": 47.0,
            "eval_before_pawns": 0.20,
            "eval_after_pawns": -9.0,
            "from_square": "d1",
            "to_square": "h5",
            "uci": "d1h5",
        },
        "best": {"san": "d3", "line": ["d3"]},
        "refutation": {
            "line": [
                {"ply": 1, "san": "Nxh5", "tags": ["выигрывает ферзя"]},
                {"ply": 2, "san": "Nc3", "tags": []},
                {"ply": 3, "san": "d5", "tags": ["вилка"]},
            ]
        },
        "tactics": {
            "loose_after": [
                {
                    "square": "h5",
                    "piece": "ферзь",
                    "piece_acc": "ферзя",
                    "gain_pawns": 9.0,
                    "defended": False,
                }
            ],
            "threats_created": [
                {
                    "square": "f7",
                    "piece": "пешка",
                    "piece_acc": "пешку",
                    "gain_pawns": 1.0,
                }
            ],
            "new_pins": [],
            "overloaded": [],
            "xray": [
                {
                    "attacker": "ладья h8",
                    "through": "пешку h7",
                    "target": "ферзя h5",
                    "square": "h5",
                }
            ],
            "discovered": [],
            "trapped_pieces": [
                {
                    "square": "h5",
                    "piece": "ферзь",
                    "piece_acc": "ферзя",
                    "safe_squares": [],
                    "safe_count": 0,
                }
            ],
            "king": {"back_rank": False, "open_files": []},
            "opp_king": {},
        },
        "changes": [],
        "material_swing": 0,
    }


def _allowed(facts: dict) -> set[str]:
    moves = []
    played = facts.get("played") or {}
    best = facts.get("best") or {}
    moves.append(played.get("san", ""))
    moves.append(best.get("san", ""))
    for item in (facts.get("refutation") or {}).get("line", []) or []:
        moves.append(item.get("san", ""))
    return {validator.normalize(m) for m in moves if m}


def _clear_tactics(facts: dict) -> dict:
    tac = facts["tactics"]
    for key in (
        "loose_after",
        "threats_created",
        "new_pins",
        "overloaded",
        "xray",
        "discovered",
        "trapped_pieces",
    ):
        tac[key] = []
    return facts


def _good_facts() -> dict:
    return {
        "move_number": 1,
        "played": {
            "san": "Nf3",
            "grade": "good",
            "winpct_before": 55.0,
            "winpct_after": 53.0,
            "winpct_loss": 2.0,
            "eval_after_pawns": 0.30,
        },
        "best": {"san": "Nf3", "line": ["Nf3"]},
        "refutation": {"line": []},
        "tactics": {},
        "changes": [],
        "material_swing": 0,
    }


# ----------------------------------------------------------- плохие ходы


def test_blunder_is_short_and_concrete():
    facts = _blunder_facts()
    text = explain(facts)
    assert "\n" not in text
    assert "Qh5" in text and "зевок" in text.lower()
    # Причина конкретная: соперник забирает ферзя ходом Nxh5.
    assert "Nxh5" in text
    assert "Соперник выигрывает ферзя" in text
    # Есть подсказка, чем лучше: d3.
    assert "d3" in text
    # Канцелярит и стрелочные цепочки убраны.
    for old in ("Что надо было заметить", "Как думать", "→", "рассчитывал"):
        assert old not in text
    assert sentence_count(text) <= 4
    assert validator.violations(text, _allowed(facts)) == []


def test_blunder_short_length_is_still_concrete():
    facts = _blunder_facts()
    text = explain(facts, length="short")
    assert "\n" not in text
    assert "Nxh5" in text  # конкретика не теряется в short
    assert sentence_count(text) <= 4
    assert validator.violations(text, _allowed(facts)) == []


def test_mate_in_one_is_named_exactly():
    facts = {
        "played": {
            "san": "Nf6",
            "grade": "blunder",
            "winpct_before": 53.0,
            "winpct_after": 0.0,
            "winpct_loss": 53.0,
            "from_square": "g8",
            "to_square": "f6",
        },
        "best": {
            "san": "g6",
            "line": ["g6", "Qf3"],
            "line_annotated": [
                {"ply": 1, "san": "g6", "tags": ["нападает на ферзя h5"]},
                {"ply": 2, "san": "Qf3", "tags": []},
            ],
        },
        "refutation": {
            "line": [{"ply": 1, "san": "Qxf7#", "tags": ["выигрывает пешку", "мат"]}],
            "first_uci": "h5f7",
            "mate_for_opponent_in": 1,
        },
        "tactics": {"loose_after": [], "xray": [], "king": {}, "opp_king": {}},
        "changes": [],
        "material_swing": 0,
    }
    text = explain(facts)
    assert "Nf6" in text and "зевок" in text.lower()
    assert "Соперник сразу ставит мат: Qxf7#." in text
    assert "g6" in text and "ферзя h5" in text
    assert "→" not in text
    assert sentence_count(text) <= 3
    assert validator.violations(text, _allowed(facts)) == []


def test_loose_piece_without_capture_tag_falls_back_to_gain():
    facts = _clear_tactics(_blunder_facts())
    facts["refutation"]["line"] = []
    facts["tactics"]["loose_after"] = [
        {
            "square": "h5",
            "piece": "ферзь",
            "piece_acc": "ферзя",
            "gain_pawns": 9.0,
            "defended": False,
        }
    ]
    text = explain(facts, seed="s")
    assert "Ферзь на h5" in text
    assert "без защиты" in text
    assert "забирает ферзя" in text
    assert "9.0" not in text
    assert validator.violations(text, _allowed(facts)) == []


def test_xray_reason_is_named():
    original = _blunder_facts()
    xr = copy.deepcopy(original["tactics"]["xray"])
    facts = _clear_tactics(original)
    facts["tactics"]["xray"] = xr
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "смотрит сквозь" in text.lower()
    assert "пешку h7" in text.lower()
    assert "h5" in text.lower()


def test_trapped_reason_is_named():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["trapped_pieces"] = [
        {
            "square": "h5",
            "piece": "ферзь",
            "piece_acc": "ферзя",
            "safe_squares": [],
            "safe_count": 0,
        }
    ]
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "ловушке" in text.lower()
    assert "h5" in text


def test_overloaded_defender_reason_is_named():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["overloaded"] = [
        {"piece": "ладья", "square": "d4", "targets": ["ферзь h5", "пешку e4"]}
    ]
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "в одиночку держит" in text
    assert "h5" in text and "e4" in text


def test_new_pin_reason_is_named():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["new_pins"] = ["конь e5"]
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "связана" in text.lower()
    assert "e5" in text


def test_back_rank_king_reason_is_named_without_crash():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["king"] = {"back_rank": True, "open_files": []}
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "последней горизонтали" in text.lower()
    assert "форточк" in text.lower()
    assert "[" not in text and "]" not in text


def test_positional_reason_is_human():
    facts = _clear_tactics(_blunder_facts())
    facts["changes"] = [
        {"factor": "слабые поля", "delta": 2, "before": 1, "after": 3}
    ]
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "слабые поля" in text.lower()
    assert "У тебя появились слабые поля." in text
    assert "дисбаланс" not in text.lower()


def test_material_loss_reason():
    facts = _clear_tactics(_blunder_facts())
    facts["material_swing"] = -3.0
    facts["refutation"]["line"] = []
    text = explain(facts, seed="s")
    assert "Ты отдал фигуру." in text


# ----------------------------------------------------------- хорошие ходы


def test_good_move_is_not_inflated():
    facts = _good_facts()
    text = explain(facts)
    assert sentence_count(text) <= 2
    assert "Nf3" in text
    assert "Что надо было заметить" not in text
    assert "Как думать" not in text

    praised = praise(facts)
    assert "Nf3" in praised
    assert validator.contradictions(praised, "praise") == []
    assert validator.violations(praised, {"Nf3"}) == []


def test_praise_does_not_talk_about_opponent_xray_or_open_files():
    facts = _good_facts()
    facts["played"]["grade"] = "best"
    facts["played"]["san"] = "Nc6"
    facts["best"] = {"san": "Nc6", "line": ["Nc6"]}
    facts["opening_left"] = {"eco": "C20", "name": "King's Pawn Game"}
    facts["tactics"] = {
        "xray": [
            {
                "attacker": "ферзь h5",
                "through": "пешку f7",
                "target": "короля e8",
                "square": "e8",
            }
        ],
        "opp_king": {"open_files": ["e"]},
        "rook_open_files": ["a1"],
        "overloaded": [{"piece": "конь", "square": "c6", "targets": ["a", "b"]}],
    }
    text = praise(facts)
    low = text.lower()
    assert "Nc6" in text
    assert "рентген" not in low and "смотрит сквозь" not in low
    assert "открыты линии" not in low
    assert "держит" not in low
    assert "вышел из теории" in low
    assert validator.contradictions(text, "praise") == []
    assert validator.violations(text, {"Nc6"}) == []


def test_praise_book_great_brilliant_basics():
    book = {
        "played": {"san": "e4", "grade": "book"},
        "opening": {"name": "King's Pawn Game", "eco": "B00"},
        "tactics": {},
        "changes": [],
        "material_swing": 0,
    }
    assert praise(book) == "e4 — теория: King's Pawn Game (B00)."

    great = {
        "played": {"san": "Qxf7#", "grade": "great"},
        "tactics": {},
        "changes": [],
        "material_swing": 0,
    }
    text = praise(great)
    assert text == "Qxf7# — единственный сильный ход. Это мат."
    assert validator.contradictions(text, "praise") == []

    brilliant = {
        "played": {"san": "Qh5", "grade": "brilliant"},
        "tactics": {},
        "changes": [],
        "material_swing": -3.0,
    }
    text = praise(brilliant)
    assert "блестящий ход" in text.lower()
    assert "материал" in text.lower()
    assert validator.contradictions(text, "praise") == []


def test_praise_meaningful_bit_priority():
    facts = _good_facts()
    facts["tactics"] = {
        "threats_created": [
            {"square": "d5", "piece": "ферзь", "piece_acc": "ферзя", "gain_pawns": 9.0}
        ]
    }
    facts["changes"] = [{"factor": "пространство", "delta": 3, "before": 10, "after": 13}]
    facts["material_swing"] = 2.0
    text = praise(facts)
    # Один факт, материал важнее угрозы, шум про пространство не попадает.
    assert "выигрываешь две пешки" in text
    assert "Создаёшь угрозу" not in text
    assert "пространство" not in text.lower()

    facts2 = _good_facts()
    facts2["tactics"] = {
        "threats_created": [
            {"square": "d5", "piece": "ферзь", "piece_acc": "ферзя", "gain_pawns": 9.0}
        ]
    }
    text2 = praise(facts2)
    assert "Создаёшь угрозу" in text2
    assert "ферзь" in text2.lower() and "d5" in text2


def test_praise_passed_pawn():
    facts = _good_facts()
    facts["tactics"] = {
        "passed_pawns_advanced": [{"square": "e6", "rank": 6}],
    }
    text = praise(facts)
    assert "проходная пешка уже на e6" in text


# --------------------------------------------------- детерминизм и антиповтор


def test_explain_seed_deterministic_and_seed_changes_opener():
    facts = _blunder_facts()
    t0 = explain(facts, seed="seed-0")
    assert t0 == explain(facts, seed="seed-0")
    openers = {opener_of(explain(facts, seed=f"seed-{i}")) for i in range(16)}
    assert len(openers) >= 2
    assert any(
        explain(facts, seed=f"seed-{i}") != t0 for i in range(1, 16)
    )


def test_explain_recent_opener_is_skipped():
    facts = _blunder_facts()
    t0 = explain(facts, seed="seed-0")
    t_recent = explain(facts, seed="seed-0", recent=[opener_of(t0)])
    assert t_recent != t0
    assert opener_of(t_recent) != opener_of(t0)
    assert explain(facts, recent=[]) == explain(facts)


def test_praise_hint_position_seed_determinism():
    good = _good_facts()
    p0 = praise(good, seed="seed-0")
    assert p0 == praise(good, seed="seed-0")
    assert len({opener_of(praise(good, seed=f"seed-{i}")) for i in range(16)}) >= 2

    facts = _blunder_facts()
    h1 = hint(facts, level=1, seed="seed-0")
    assert h1 == hint(facts, level=1, seed="seed-0")
    assert validator.violations(h1, _allowed(facts)) == []
    recent = [opener_of(h1)]
    assert hint(facts, level=1, seed="seed-0", recent=recent) != h1

    pos = {"loose_opponent": [{"piece": "пешка", "piece_acc": "пешку", "square": "e2"}]}
    t1 = position_hint(pos, level=1, seed="seed-0")
    assert t1 == position_hint(pos, level=1, seed="seed-0")
    assert opener_of(position_hint(pos, level=1, seed="seed-0", recent=[opener_of(t1)])) != opener_of(t1)
    assert position_hint(pos, level=1) == (
        "Какая фигура соперника сейчас стоит без надёжной защиты? "
        "Проверь, кто из твоих фигур на неё смотрит и чем соперник её прикрывает."
    )


def test_coach_recent_openers_capped_at_eight():
    coach = Coach.__new__(Coach)
    coach._recent_openers = []
    for i in range(12):
        coach._record_opener(f"Ход{i} — зачин: текст {i}.")
    assert len(coach._recent_openers) <= 8
    assert coach._recent_openers[-1] == opener_of("Ход11 — зачин: текст 11.")
    assert "_recent_openers" in inspect.getsource(Coach.__init__)


# ------------------------------------------------------------- края и API


def test_empty_and_minimal_facts_do_not_crash():
    assert explain({}) == ""
    assert praise({}) == ""
    assert hint({}) == ""
    assert hint({}, level=2) == ""
    assert "?" in position_hint({})
    assert "?" in position_hint(None, level=1)
    assert position_hint(None, level=2)

    minimal = {
        "played": {
            "san": "Qh5",
            "grade": "blunder",
            "winpct_before": 50.0,
            "winpct_after": 3.0,
        }
    }
    text = explain(minimal)
    assert "\n" not in text
    assert "Qh5" in text
    assert sentence_count(text) <= 2
    assert validator.violations(text, {"Qh5"}) == []

    assert praise({"played": {"san": "e4", "grade": "good"}}) == "e4 — хороший ход."


def test_signatures_defaults_and_hint_position_unchanged():
    for fn in (explain, praise, hint, position_hint):
        params = inspect.signature(fn).parameters
        assert params["recent"].default is None
        assert params["seed"].default is None
        assert params["tone"].default == "normal"
        assert params["length"].default == "normal"

    sig = inspect.signature(Coach.hint_position)
    assert list(sig.parameters) == ["self", "board", "level", "include_eval"]
    assert sig.parameters["level"].default == 1
    assert sig.parameters["include_eval"].default is True

    facts = _blunder_facts()
    explain(facts, seed="seed", recent=["x"])
    assert facts == _blunder_facts()
