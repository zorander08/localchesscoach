"""Речь тренера: три слоя в explain(), причинные цепочки, антиповтор.

Только чистые функции шаблона: синтетические факты, без Stockfish и сети.
Ходы в текстах проверяются валидатором ровно как в coach._narrate.
"""
import copy
import inspect
import re

from coach import validator
from coach.coach import Coach
from coach.template import explain, hint, opener_of, position_hint, praise


def sentence_count(text: str) -> int:
    return len([s for s in re.split(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z])", text.strip()) if s.strip()])


def _blunder_facts() -> dict:
    """Зевок ферзём на h5: висящий, в рентген-линии и без полей отхода."""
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
                    "piece": "ферзь",
                    "piece_acc": "ферзя",
                    "square": "h5",
                    "gain_pawns": 9.0,
                    "defended": False,
                }
            ],
            "threats_created": [
                {"piece": "пешка", "piece_acc": "пешку", "square": "f7", "gain_pawns": 1.0}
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
                    "piece": "ферзь",
                    "piece_acc": "ферзя",
                    "square": "h5",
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
    moves = {facts["played"]["san"], facts.get("best", {}).get("san", "")}
    moves.update(item["san"] for item in facts.get("refutation", {}).get("line", []))
    return {validator.normalize(m) for m in moves if m}


def _clear_tactics(facts: dict) -> dict:
    facts["tactics"].update(
        {
            "loose_after": [],
            "threats_created": [],
            "new_pins": [],
            "overloaded": [],
            "xray": [],
            "discovered": [],
            "trapped_pieces": [],
        }
    )
    return facts


# ------------------------------------------------------------ три слоя ----
def test_blunder_has_three_layers_in_one_line():
    facts = _blunder_facts()
    text = explain(facts, seed="fen|3|Qh5")

    assert "\n" not in text
    assert sentence_count(text) <= 5
    # слой 1: что случилось
    assert "Qh5" in text and "зевок" in text
    assert "50%" in text and "3%" in text
    # слой 3: переносимый принцип, метки дословно
    assert "Что надо было заметить:" in text
    assert "Как думать:" in text
    # намерение: ход рассчитывал на..., но...
    assert "рассчитывал" in text and "пешку" in text and "f7" in text
    # старого «соперник забирает ферзя» больше нет: ферзь в ловушке под ударом
    assert "забирает ферзя" not in text
    assert "ловушк" in text
    # линия помечена по сторонам, а не голой цепочкой SAN
    assert "соперник: Nxh5" in text
    assert "ты: Nc3" in text
    assert validator.extract(text)  # ходы в тексте вообще есть
    assert validator.violations(text, _allowed(facts)) == []


def test_causal_chain_order_move_defense_xray_trap():
    text = explain(_blunder_facts(), seed="seed")
    assert "→" in text
    # порядок проверяем внутри самой цепочки (после «ведёт ... на h5»):
    # та же фраза про поля отхода раньше встречается в намерении хода
    i_move = text.index("ход Qh5 ведёт ферзя с d1 на h5")
    i_defense = text.index("без надёжной защиты", i_move)
    i_xray = text.index("ладья h8 смотрит сквозь пешку h7", i_move)
    i_trap = text.index("безопасных полей отхода нет", i_move)
    assert i_move < i_defense < i_xray < i_trap


def test_length_short_drops_refutation_but_keeps_layers():
    text = explain(_blunder_facts(), seed="seed", length="short")
    assert "Nxh5" not in text
    assert "Что надо было заметить:" in text
    assert "Как думать:" in text
    assert sentence_count(text) <= 5


# ------------------------------------------------- цепочки из фактов -----
def test_chain_from_loose_only():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["loose_after"] = [
        {
            "piece": "ферзь",
            "piece_acc": "ферзя",
            "square": "h5",
            "gain_pawns": 9.0,
            "defended": False,
        }
    ]
    text = explain(facts, seed="seed")
    assert "→" in text
    assert "без надёжной защиты" in text
    assert "рассчитывал, что фигура на h5 устоит" in text
    assert validator.violations(text, _allowed(facts)) == []


def test_chain_from_overloaded_defender_only():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["overloaded"] = [
        {
            "piece": "ладья",
            "piece_acc": "ладью",
            "square": "d4",
            "targets": ["ферзь h5", "пешку e4"],
        }
    ]
    text = explain(facts, seed="seed")
    assert "→" in text
    assert "один держит" in text and "h5" in text and "e4" in text
    assert validator.violations(text, _allowed(facts)) == []


def test_chain_from_new_pin_only():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["new_pins"] = ["конь e5"]
    text = explain(facts, seed="seed")
    assert "→" in text
    assert "связк" in text and "e5" in text
    assert validator.violations(text, _allowed(facts)) == []


def test_chain_from_back_rank_only():
    facts = _clear_tactics(_blunder_facts())
    facts["tactics"]["king"] = {"back_rank": True, "open_files": []}
    text = explain(facts, seed="seed")
    assert "последней горизонтали" in text
    assert "без форточки" in text
    assert "форточку" in text or "последняя горизонталь" in text
    assert validator.violations(text, _allowed(facts)) == []


def test_positional_reason_uses_imbalances_checklist():
    facts = _clear_tactics(_blunder_facts())
    facts["changes"] = [
        {"factor": "слабые поля", "delta": 2, "before": 1, "after": 3}
    ]
    text = explain(facts, seed="seed")
    assert "слабые поля" in text
    assert "дисбаланс" in text  # «Как думать» — чек-лист, а не вода
    assert validator.violations(text, _allowed(facts)) == []


# ------------------------------------------------------------ антиповтор --
def test_explain_seed_deterministic_and_seed_changes_opener():
    facts = _blunder_facts()
    first = explain(facts, seed="seed-0")
    assert explain(facts, seed="seed-0") == first

    seen = {}
    for i in range(16):
        seed = f"seed-{i}"
        seen[seed] = opener_of(explain(facts, seed=seed))
    assert len(set(seen.values())) >= 2

    other_seed = next(s for s, op in seen.items() if op != opener_of(first))
    assert opener_of(explain(facts, seed=other_seed)) != opener_of(first)


def test_explain_recent_opener_is_skipped():
    facts = _blunder_facts()
    text = explain(facts, seed="fen|3|Qh5")
    opener = opener_of(text)
    again = explain(facts, seed="fen|3|Qh5", recent=[opener])
    assert opener_of(again) != opener
    assert again != text
    # без recent тот же seed даёт тот же текст: recent не «ломает» детерминизм
    assert explain(facts, seed="fen|3|Qh5", recent=[]) == text


def test_praise_hint_position_seed_determinism():
    good = {
        "played": {
            "san": "Nf3",
            "grade": "good",
            "winpct_before": 55.0,
            "winpct_after": 53.0,
            "eval_after_pawns": 0.30,
        },
        "best": {"san": "Nf3"},
        "tactics": {},
        "changes": [],
        "material_swing": 0,
    }
    p1 = praise(good, seed="seed-0")
    assert praise(good, seed="seed-0") == p1
    openers = {opener_of(praise(good, seed=f"seed-{i}")) for i in range(16)}
    assert len(openers) >= 2

    facts = _blunder_facts()
    h1 = hint(facts, level=1, seed="seed-0")
    assert hint(facts, level=1, seed="seed-0") == h1
    assert validator.violations(h1, _allowed(facts)) == []

    pos = {"loose_opponent": [{"piece": "пешка", "piece_acc": "пешку", "square": "e2"}]}
    t1 = position_hint(pos, level=1, seed="seed-0")
    assert position_hint(pos, level=1, seed="seed-0") == t1
    skipped = position_hint(pos, level=1, seed="seed-0", recent=[opener_of(t1)])
    assert opener_of(skipped) != opener_of(t1)
    # без seed/recent прежний текст дословно
    assert position_hint(pos, level=1) == (
        "Какая фигура соперника сейчас стоит без надёжной защиты? "
        "Проверь, кто из твоих фигур на неё смотрит и чем соперник её прикрывает."
    )


def test_coach_recent_openers_capped_at_eight():
    coach = Coach.__new__(Coach)  # без движка: нужен только _record_opener
    coach._recent_openers = []
    for i in range(12):
        coach._record_opener(f"Ход{i} — зачин: текст {i}.")
    assert len(coach._recent_openers) <= 8
    assert coach._recent_openers[-1] == opener_of("Ход11 — зачин: текст 11.")
    assert "_recent_openers" in inspect.getsource(Coach.__init__)


# --------------------------------------------------------- хорошие ходы ---
def test_good_move_is_not_inflated():
    facts = {
        "played": {
            "san": "Nf3",
            "grade": "good",
            "winpct_before": 55.0,
            "winpct_after": 53.0,
            "eval_before_pawns": 0.35,
            "eval_after_pawns": 0.30,
        },
        "best": {"san": "Nf3"},
        "refutation": {"line": []},
        "tactics": {},
        "changes": [],
        "material_swing": 0,
    }
    text = explain(facts)
    assert sentence_count(text) <= 2
    assert "Что надо было заметить" not in text
    assert "Nf3" in text

    praised = praise(facts)
    assert "Nf3" in praised
    assert validator.contradictions(praised, "praise") == []
    assert validator.violations(praised, {"Nf3"}) == []


# ------------------------------------------------------------- пустота ----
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
    assert "Что надо было заметить:" in text
    assert "Как думать:" in text
    assert validator.violations(text, {"Qh5"}) == []
    assert praise({"played": {"san": "e4", "grade": "good"}}) == "e4 — хороший ход."


def test_signatures_defaults_and_hint_position_unchanged():
    for func in (explain, praise, hint, position_hint):
        sig = inspect.signature(func)
        assert sig.parameters["recent"].default is None
        assert sig.parameters["seed"].default is None
        assert sig.parameters["tone"].default == "normal"
        assert sig.parameters["length"].default == "normal"

    sig = inspect.signature(Coach.hint_position)
    assert list(sig.parameters) == ["self", "board", "level", "include_eval"]
    assert sig.parameters["level"].default == 1
    assert sig.parameters["include_eval"].default is True

    # копии фактов не мутируются вызовом (recent/seed не пишутся в словарь)
    facts = copy.deepcopy(_blunder_facts())
    explain(facts, seed="seed", recent=["x"])
    assert facts == _blunder_facts()
