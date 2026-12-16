"""Тесты точности (coach/accuracy.py) на опубликованной формуле Lichess.

Потеря здесь — падение Win% в процентных пунктах. Ожидаемые числа ниже
посчитаны по формуле Lichess из AccuracyPercent.scala:
``103.1668100711649 * exp(-0.04354415386753951 * loss) - 3.166924740191411 + 1``,
обрезанной в 0..100 (потеря 100 после обрезки даёт 0, а не «около 2» —
это следствие именно опубликованной кривой, а не старое exp(-loss/25)).
"""
import pytest

from coach.accuracy import (
    explain_delta,
    game_accuracy,
    game_accuracy_by_phase,
    weighted_accuracy,
)


def test_empty_moves():
    result = weighted_accuracy([])
    assert result == {
        "accuracy": 0,
        "tactical": 0,
        "positional": 0,
        "tactical_count": 0,
        "positional_count": 0,
        "worst": None,
        "count": 0,
    }
    assert weighted_accuracy(None)["count"] == 0
    assert explain_delta([]) == ""
    assert explain_delta(None) == ""


@pytest.mark.parametrize(
    "loss,expected",
    [
        (0, 100),
        (5, 81),
        (10, 65),
        (20, 41),
        (40, 16),
        (60, 5),
        (80, 1),
        (100, 0),
    ],
)
def test_single_move_lichess_curve(loss, expected):
    result = weighted_accuracy([{"loss": loss, "grade": "mistake"}])
    assert result["accuracy"] == expected
    assert result["positional"] == expected
    assert result["tactical"] == 0
    assert result["worst"] == 0
    assert result["count"] == 1


def test_monotonic_decreasing_by_loss():
    losses = [0, 5, 10, 20, 40, 60, 80]
    accuracies = [
        weighted_accuracy([{"loss": loss}])["accuracy"] for loss in losses
    ]
    assert accuracies == sorted(accuracies, reverse=True)
    assert len(set(accuracies)) == len(accuracies)  # строго убывает до обрезки


def test_tactical_and_positional_and_worst():
    moves = [
        {"loss": 0, "grade": "best", "motif": "вилка"},
        {"loss": 100, "grade": "blunder", "motif": "связка"},
        {"loss": 10, "grade": "inaccuracy"},
    ]
    result = weighted_accuracy(moves)
    assert result["tactical_count"] == 2
    assert result["positional_count"] == 1
    assert result["tactical"] == 50  # (100 + 0) / 2
    assert result["positional"] == 65
    assert result["worst"] == 1
    assert result["count"] == 3


def test_tactical_english_aliases_and_substrings():
    result = weighted_accuracy(
        [
            {"loss": 0, "motif": "fork"},
            {"loss": 0, "motif": "вилка конём"},
            {"loss": 0, "motif": "мат"},
            {"loss": 0, "motif": "рентген"},
            {"loss": 0},
        ]
    )
    assert result["tactical_count"] == 4
    assert result["positional_count"] == 1
    assert result["tactical"] == 100


def test_worst_is_first_on_tie():
    result = weighted_accuracy([{"loss": 50}, {"loss": 90}, {"loss": 90}])
    assert result["worst"] == 1


def test_complexity_as_alternatives_per_move():
    moves = [{"loss": 0}, {"loss": 100}]
    # Без сложности веса равны: (100 + 0) / 2.
    assert weighted_accuracy(moves)["accuracy"] == 50
    # Худший ход в позиции с 9 хорошими альтернативами весит 1/9:
    # (100 * 1 + 0 * 1/9) / (1 + 1/9) = 90.
    assert weighted_accuracy(moves, complexity=[1, 9])["accuracy"] == 90
    # Наоборот: идеальный ход обесценен множеством альтернатив.
    assert weighted_accuracy(moves, complexity=[9, 1])["accuracy"] == 10


def test_scalar_complexity_does_not_change_weighted_mean():
    moves = [{"loss": 0}, {"loss": 100}]
    # Одинаковый вес у всех ходов сокращается в взвешенном среднем.
    assert weighted_accuracy(moves, complexity=9)["accuracy"] == 50


def test_complexity_inside_move_and_direct_weight():
    moves = [
        {"loss": 0, "complexity": 9},
        {"loss": 100, "complexity": 1},
    ]
    assert weighted_accuracy(moves)["accuracy"] == 10
    weighted = [
        {"loss": 0, "weight": 9},
        {"loss": 100, "weight": 1},
    ]
    assert weighted_accuracy(weighted)["accuracy"] == 90


def test_loss_clamped_and_garbage_does_not_crash():
    assert weighted_accuracy([{"loss": -5}])["accuracy"] == 100
    assert weighted_accuracy([{"loss": 150}])["accuracy"] == 0
    result = weighted_accuracy([{"loss": "мусор"}, {"loss": None}, {}])
    assert result["count"] == 3
    assert result["accuracy"] == 100  # мусорная потеря честно читается как 0


def test_explain_delta_when_difference_is_large():
    text = explain_delta([{"loss": 20}, {"loss": 20}])
    # Простое среднее: 80. Точность Lichess: 41. Разница 39 пунктов.
    assert text
    assert "\n" not in text
    assert "41" in text and "80" in text and "39" in text
    assert "ниже" in text
    assert "Lichess" in text


def test_explain_delta_empty_when_difference_is_small():
    assert explain_delta([{"loss": 0}, {"loss": 0}]) == ""
    assert explain_delta([{"loss": 100}]) == ""
    assert explain_delta([{"loss": 2}, {"loss": 2}]) != ""


# ------------------------------------- gameAccuracy (алгоритм Lichess партии) --
def test_game_accuracy_empty_and_none():
    assert game_accuracy([]) == {"white": None, "black": None}
    assert game_accuracy(None) == {"white": None, "black": None}
    assert game_accuracy_by_phase([]) == {
        "opening": {"white": None, "black": None},
        "middlegame": {"white": None, "black": None},
        "endgame": {"white": None, "black": None},
    }


def test_game_accuracy_matches_lichess_windows():
    # Ряд Win% белых [50, 40, 60, 30, 70]; окно 2; веса 5, 10, 12, 12
    # (стандартное отклонение окна, зажатое в 0.5..12). Вклады белых:
    # loss 10 -> 64.58, loss 30 -> 25.77. Взвешенное среднее 37.19,
    # гармоническое 36.78, полусумма 36.99 -> 37. У чёрных loss 20 и 40:
    # вклады 41.02 и 15.91, веса 10 и 12 -> 25.
    moves = [
        {"color": "white", "loss": 10},
        {"color": "black", "loss": 20},
        {"color": "white", "loss": 30},
        {"color": "black", "loss": 40},
    ]
    assert game_accuracy(moves) == {"white": 37, "black": 25}


def test_game_accuracy_perfect_game_and_one_color_only():
    assert game_accuracy([
        {"color": "white", "loss": 0},
        {"color": "black", "loss": 0},
    ]) == {"white": 100, "black": 100}
    # Только ходы белых (оба с нулевой потерей): у чёрных ходов не было.
    assert game_accuracy([
        {"color": "white", "loss": 0},
        {"color": "white", "loss": 0},
    ]) == {"white": 100, "black": None}


def test_game_accuracy_accepts_objects_and_missing_colors():
    from types import SimpleNamespace

    obj_moves = [
        SimpleNamespace(color="white", loss=10),
        SimpleNamespace(color="black", loss=20),
    ]
    assert game_accuracy(obj_moves) == game_accuracy([
        {"color": "white", "loss": 10},
        {"color": "black", "loss": 20},
    ])
    # Без color цвет честно чередуется с белых.
    assert game_accuracy([{"loss": 0}, {"loss": 0}]) == {"white": 100, "black": 100}


def test_game_accuracy_by_phase_groups_and_keeps_algorithm():
    moves = [
        {"color": "white", "loss": 0, "phase": "opening"},
        {"color": "black", "loss": 0, "phase": "opening"},
        {"color": "white", "loss": 10, "phase": "middlegame"},
        {"color": "black", "loss": 20, "phase": "middlegame"},
        {"color": "white", "loss": 0, "phase": "endgame"},
        {"color": "white", "loss": 0, "phase": "неизвестная фаза"},
    ]
    result = game_accuracy_by_phase(moves)
    assert set(result) == {"opening", "middlegame", "endgame"}
    assert result["opening"] == {"white": 100, "black": 100}
    assert result["middlegame"] == {"white": 65, "black": 41}
    assert result["middlegame"] == game_accuracy([
        {"color": "white", "loss": 10},
        {"color": "black", "loss": 20},
    ])
    assert result["endgame"] == {"white": 100, "black": None}
