"""Честная точность хода: опубликованная формула Lichess, без движка и сети.

Формула одного хода взята не выдуманная, а опубликованная у Lichess.
Потеря хода здесь — падение шансов на победу в процентных пунктах
(``winPercentBefore - winPercentAfter``), ровно как ``winpct_loss`` в
``coach/winpct.py`` и ``coach/coach.py`` этого проекта; это не сантипешки.

Источник коэффициентов (проверено по первоисточнику):

- страница Lichess «Lichess Accuracy metric»:
  https://lichess.org/page/accuracy ;
- исходный код Lichess (lila), ``AccuracyPercent.fromWinPercents``:
  https://github.com/lichess-org/lila/blob/master/modules/analyse/src/main/AccuracyPercent.scala

  ``raw = 103.1668100711649 * exp(-0.04354415386753951 * winDiff)
        - 3.166924740191411 + 1``  (``+1`` — uncertainty bonus в коде),
  при ``winDiff <= 0`` ход получает 100, результат обрезается в 0..100.

Chess.com CAPS2 сюда не взят сознательно: официальная статья Chess.com
(https://support.chess.com/en/articles/8708970-how-is-accuracy-in-analysis-determined)
описывает только идею («ходы сравниваются с лучшими ходами движка, математика
изменилась»), коэффициентов и формулы там нет — CAPS2 не опубликован.

Агрегация точности партии у Lichess (`AccuracyPercent.gameAccuracy` в том же
файле): среднее от взвешенного по волатильности Win% среднего и от
гармонического среднего, окна размера ``((N // 10) clamp 2..8)`` позиций.
`game_accuracy` ниже переносит этот алгоритм на список ходов полной партии
(``color`` + ``loss`` в порядке полуходов). Абсолютный сдвиг Win% не влияет
ни на разности ходов, ни на стандартное отклонение окна, поэтому ряд Win%
восстанавливается от произвольного 50 по потерям ходов; веса окон — обычное
(популяционное) стандартное отклонение, зажатое в 0.5..12. Округление
потерь до целых пунктов перед вызовом даёт расхождение с Lichess в доли
пункта. `weighted_accuracy` остаётся для произвольных наборов ходов (не
полной партии): это взвешенное среднее тех же вкладов одним ходом с весом
по сложности позиции — собственная адаптация проекта (см. ниже), а не
формула Lichess или Chess.com. `game_accuracy_by_phase` делит партию на
фазы по полю ``phase`` ходов (само деление фаз — эвристика веба, не
Lichess `Division`).

Взвешивание по сложности — собственная адаптация этого проекта, не чужая
формула: сложность передаётся числом хороших альтернатив, вес хода равен
``1 / max(1, число хороших альтернатив)`` (один сильный ход — вес 1.0, девять
хороших ходов делят важность между собой). Если сложность неизвестна — 1.0.
Сложность можно дать одним числом на все ходы, списком по числу ходов или
ключом ``complexity``/``good_alternatives`` в самом ходе; прямой вес хода
задаётся ключом ``weight`` и имеет приоритет над сложностью внутри хода, но
уступает явному аргументу ``complexity``.

Почему линейное «100 минус средняя потеря» плохо видно прямо из кривой
Lichess: потеря в 10 процентных пунктов выигрыша даёт не 90, а около 65,
потеря в 20 — около 41. Одно и то же среднее линейно прячет разницу между
«везде понемногу неточно» и «почти везде идеально, один провал».
"""
from __future__ import annotations

import math

__all__ = ["weighted_accuracy", "game_accuracy", "game_accuracy_by_phase", "explain_delta"]

# Коэффициенты опубликованной формулы Lichess (см. докстринг модуля).
_LICHESS_A = 103.1668100711649
_LICHESS_K = 0.04354415386753951
_LICHESS_B = -3.166924740191411
_LICHESS_UNCERTAINTY_BONUS = 1.0

# Мотивы, которые считаем тактическими. Для русского названия достаточно,
# чтобы оно встретилось в строке мотива («вилка конём» — тоже вилка).
_TACTICAL_RU = ("вилка", "связка", "рентген", "мат")
_TACTICAL_EN = {
    "fork": "вилка",
    "forks": "вилка",
    "pin": "связка",
    "pinned": "связка",
    "xray": "рентген",
    "mate": "мат",
    "checkmate": "мат",
}
# Запасные имена ключа потери на случай, если ход пришёл из другого модуля.
# Сантипешечную потерю сюда сознательно НЕ мапим: у неё другие единицы, и
# молча подставить её в формулу про процентные пункты было бы нечестно.
_LOSS_KEYS = ("loss", "winpct_loss", "winpctLoss", "win_percent_loss")
_COMPLEXITY_KEYS = ("complexity", "good_alternatives", "alternatives", "good_moves")
_WEIGHT_KEYS = ("weight",)


def _get(move, key):
    """Значение ключа у dict-хода или атрибута объект-хода (None, если нет)."""
    if isinstance(move, dict):
        return move.get(key)
    return getattr(move, key, None)


def _as_float(value, default=0.0):
    """Приводит значение к float; мусор и None превращает в ``default``."""
    if value is None or isinstance(value, bool):
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    if math.isnan(result) or math.isinf(result):
        return default
    return result


def _loss_of(move) -> float:
    """Падение Win% хода в пунктах 0..100 (вне диапазона — обрезается)."""
    raw = None
    for key in _LOSS_KEYS:
        raw = _get(move, key)
        if raw is not None:
            break
    return max(0.0, min(100.0, _as_float(raw, 0.0)))


def _move_accuracy(loss: float) -> float:
    """Вклад одного хода по опубликованной формуле Lichess (см. модуль)."""
    if loss <= 0.0:
        return 100.0
    raw = (
        _LICHESS_A * math.exp(-_LICHESS_K * loss)
        + _LICHESS_B
        + _LICHESS_UNCERTAINTY_BONUS
    )
    return max(0.0, min(100.0, raw))


def _alternatives_to_weight(value) -> float:
    """Число хороших альтернатив -> вес хода: 1 / max(1, число).

    Это адаптация проекта (см. докстринг модуля), а не вес из Lichess:
    там веса считаются по волатильности ряда Win%, которого у нас нет.
    """
    count = _as_float(value, 1.0)
    if count <= 1.0:
        return 1.0
    return 1.0 / count


def _direct_weight(move):
    """Прямой вес из ключа ``weight`` хода или None, если его честно нет."""
    for key in _WEIGHT_KEYS:
        raw = _get(move, key)
        if raw is not None:
            weight = _as_float(raw, 1.0)
            return weight if weight > 0 else 1.0
    return None


def _move_weight(move) -> float:
    """Вес одного хода: прямой ``weight``, иначе сложность, иначе 1.0."""
    direct = _direct_weight(move)
    if direct is not None:
        return direct
    for key in _COMPLEXITY_KEYS:
        raw = _get(move, key)
        if raw is not None:
            return _alternatives_to_weight(raw)
    return 1.0


def _global_weights(complexity, count: int) -> list[float | None]:
    """Разбирает аргумент ``complexity`` в веса по числу ходов (None = по ходу).

    Принимает: None (вес берётся из самого хода), число хороших альтернатив
    на все ходы сразу, список/кортеж чисел по одному на ход, словарь
    ``{индекс: число хороших альтернатив}``. Всё остальное честно считаем
    «сложность неизвестна».
    """
    none_weights: list[float | None] = [None] * count
    if complexity is None or count == 0:
        return none_weights
    if isinstance(complexity, bool):
        return none_weights
    if isinstance(complexity, (int, float)):
        weight = _alternatives_to_weight(complexity)
        return [weight] * count
    if isinstance(complexity, dict):
        weights = []
        for index in range(count):
            raw = complexity.get(index, complexity.get(str(index)))
            weights.append(
                _alternatives_to_weight(raw) if raw is not None else None
            )
        return weights
    if isinstance(complexity, (list, tuple)):
        weights = []
        for index in range(count):
            if index >= len(complexity):
                weights.append(None)
                continue
            raw = complexity[index]
            if isinstance(raw, dict):
                direct = _direct_weight(raw)
                if direct is not None:
                    weights.append(direct)
                    continue
                raw_value = None
                for key in _COMPLEXITY_KEYS:
                    if raw.get(key) is not None:
                        raw_value = raw.get(key)
                        break
                weights.append(
                    _alternatives_to_weight(raw_value)
                    if raw_value is not None
                    else None
                )
            elif raw is None:
                weights.append(None)
            else:
                weights.append(_alternatives_to_weight(raw))
        return weights
    return none_weights


def _is_tactical(motif) -> bool:
    """True, если мотив — вилка, связка, рентген или мат."""
    if motif is None:
        return False
    if isinstance(motif, (list, tuple, set)):
        return any(_is_tactical(item) for item in motif)
    text = str(motif).strip().lower().replace("_", " ").replace("-", " ")
    if not text:
        return False
    if text in _TACTICAL_EN:
        return True
    return any(word in text for word in _TACTICAL_RU)


def _round_int(value: float) -> int:
    """Округление до целого «половина вверх» с обрезкой в диапазон 0..100."""
    rounded = int(math.floor(value + 0.5))
    return max(0, min(100, rounded))


def _weighted_score(pairs) -> float:
    """Взвешенное среднее пар (вклад, вес); пустой набор даёт 0."""
    total_weight = sum(weight for _, weight in pairs)
    if total_weight <= 0:
        return 0.0
    return sum(score * weight for score, weight in pairs) / total_weight


def weighted_accuracy(moves, complexity=None) -> dict:
    """Считает точность по списку ходов без движка.

    ``moves`` — список dict с ключами ``loss`` (падение Win% в процентных
    пунктах, 0..100 — единица проекта ``winpct_loss``, не сантипешки),
    ``grade`` и необязательным ``motif``. Вклад хода — опубликованная
    формула Lichess (см. докстринг модуля), агрегация — взвешенное среднее
    вкладов с весом по сложности позиции.

    Возвращает dict: ``accuracy`` — общая точность 0..100 (целое),
    ``tactical``/``positional`` — точность по тактическим ходам (мотив
    вилка, связка, рентген или мат) и по остальным, ``tactical_count``/
    ``positional_count`` — сколько ходов в каждой группе, ``worst`` —
    индекс худшего хода (первый при равенстве потерь, None на пустом
    списке) и ``count`` — число ходов. Пустой список даёт точность 0
    и ни одного падения.
    """
    move_list = list(moves) if moves is not None else []
    count = len(move_list)
    if count == 0:
        return {
            "accuracy": 0,
            "tactical": 0,
            "positional": 0,
            "tactical_count": 0,
            "positional_count": 0,
            "worst": None,
            "count": 0,
        }

    global_weights = _global_weights(complexity, count)
    all_pairs = []
    tactical_pairs = []
    positional_pairs = []
    worst_index = 0
    worst_loss = -1.0

    for index, move in enumerate(move_list):
        loss = _loss_of(move)
        score = _move_accuracy(loss)
        weight = global_weights[index]
        if weight is None:
            weight = _move_weight(move)
        pair = (score, weight)
        all_pairs.append(pair)
        if _is_tactical(_get(move, "motif")):
            tactical_pairs.append(pair)
        else:
            positional_pairs.append(pair)
        if loss > worst_loss:
            worst_loss = loss
            worst_index = index

    return {
        "accuracy": _round_int(_weighted_score(all_pairs)),
        "tactical": _round_int(_weighted_score(tactical_pairs)),
        "positional": _round_int(_weighted_score(positional_pairs)),
        "tactical_count": len(tactical_pairs),
        "positional_count": len(positional_pairs),
        "worst": worst_index,
        "count": count,
    }


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _population_std(values) -> float:
    """Стандартное отклонение генеральной совокупности (делим на n)."""
    nums = list(values)
    if not nums:
        return 0.0
    mean = sum(nums) / len(nums)
    variance = sum((x - mean) ** 2 for x in nums) / len(nums)
    return math.sqrt(variance)


def _harmonic_mean(values) -> float:
    """Гармоническое среднее; ноль в списке честно даёт ноль."""
    nums = list(values)
    if not nums:
        return 0.0
    if any(x <= 0 for x in nums):
        return 0.0
    return len(nums) / sum(1.0 / x for x in nums)


def _window_weights(win_row: list[float], window: int) -> list[float]:
    """Веса ходов по волатильности Win% в скользящих окнах (как в lila).

    ``win_row`` — ряд Win% позиций (N+1 значение), ``window`` — размер окна
    (2..8). В lila к ``sliding(window)`` спереди добавляют window-2 копий
    первого окна, чтобы у первых ходов тоже был вес; повторяем это ровно.
    """
    count = len(win_row) - 1  # число ходов = число пар позиций
    if count <= 0:
        return []
    if window > len(win_row):
        window = len(win_row)
    if window < 2:
        window = 2
    weights: list[float] = []
    first = _population_std(win_row[:window])
    for _ in range(max(0, window - 2)):
        weights.append(_clamp(first, 0.5, 12.0))
    for start in range(0, len(win_row) - window + 1):
        weights.append(_clamp(_population_std(win_row[start:start + window]), 0.5, 12.0))
    # На короткой партии копий первого окна могло не хватить — добираем.
    while len(weights) < count:
        weights.append(_clamp(first, 0.5, 12.0))
    return weights[:count]


def game_accuracy(moves) -> dict:
    """Точность партии по алгоритму Lichess ``gameAccuracy`` (для двух цветов).

    ``moves`` — полная партия в порядке полуходов: у каждого хода ``color``
    (``"white"``/``"black"``; если нет — чередуем с белых) и ``loss``
    (падение Win% в пунктах 0..100 с точки зрения ходившего). Возвращает
    ``{"white": int | None, "black": int | None}``: None для цвета, у которого
    не было ходов; 0..100 — среднее взвешенного по волатильности Win%
    среднего и гармонического среднего (как ``AccuracyPercent.gameAccuracy``).
    Алгоритм детерминирован и не требует движка/сети.
    """
    move_list = list(moves) if moves is not None else []
    if not move_list:
        return {"white": None, "black": None}

    entries: list[tuple[str, float]] = []
    for index, move in enumerate(move_list):
        color = str(_get(move, "color") or "").strip().lower()
        if color not in ("white", "black"):
            color = "white" if index % 2 == 0 else "black"
        entries.append((color, _loss_of(move)))

    # Ряд Win% с точки зрения белых: ход белых уменьшает его на loss,
    # ход чёрных — увеличивает. Начало 50 произвольно (см. докстринг).
    win_row = [50.0]
    for color, loss in entries:
        win_row.append(win_row[-1] - loss if color == "white" else win_row[-1] + loss)
    window = _clamp(len(entries) // 10, 2, 8)
    weights = _window_weights(win_row, int(window))

    out: dict[str, int | None] = {}
    for wanted in ("white", "black"):
        pairs: list[tuple[float, float]] = []
        scores: list[float] = []
        for index, (color, loss) in enumerate(entries):
            if color != wanted:
                continue
            score = _move_accuracy(loss)
            pairs.append((score, weights[index]))
            scores.append(score)
        if not pairs:
            out[wanted] = None
            continue
        weighted = _weighted_score(pairs)
        harmonic = _harmonic_mean(scores)
        out[wanted] = _round_int((weighted + harmonic) / 2.0)
    return out


_PHASES = ("opening", "middlegame", "endgame")


def game_accuracy_by_phase(moves) -> dict:
    """Lichess-точность по фазам партии: ``{фаза: {"white", "black"}}``.

    Ходы группируются по полю ``phase`` (``opening``/``middlegame``/
    ``endgame``); внутри каждой фазы запускается тот же ``game_accuracy``.
    Само отнесение хода к фазе делает вызывающий код (в вебе — эвристика
    по книге дебютов и числу фигур), поэтому это не lila ``phaseAccuracies``
    с её ``Division``. Пустые фазы дают ``{"white": None, "black": None}``.
    """
    move_list = list(moves) if moves is not None else []
    buckets: dict[str, list] = {phase: [] for phase in _PHASES}
    for move in move_list:
        phase = str(_get(move, "phase") or "").strip().lower()
        if phase in buckets:
            buckets[phase].append(move)
    return {phase: game_accuracy(buckets[phase]) for phase in _PHASES}


def explain_delta(moves) -> str:
    """Одной строкой объясняет, чем точность отличается от простого среднего.

    Простое среднее здесь — старая формула «100 минус средняя потеря».
    Если разница больше трёх пунктов, возвращаем одну строку на «ты» про
    то, как кривая Lichess штрафует потерю; иначе — пустую строку.
    """
    move_list = list(moves) if moves is not None else []
    if not move_list:
        return ""
    losses = [_loss_of(move) for move in move_list]
    simple = _round_int(100.0 - sum(losses) / len(losses))
    accuracy = weighted_accuracy(move_list)["accuracy"]
    delta = accuracy - simple
    if abs(delta) <= 3:
        return ""
    if delta > 0:
        return (
            f"Твоя точность {accuracy} выше простого среднего {simple} на {delta} п.: "
            "потеря распределена неравномерно, а кривая Lichess не опускается ниже "
            "нуля и не размазывает редкий провал по всем ходам, как линейное среднее."
        )
    return (
        f"Твоя точность {accuracy} ниже простого среднего {simple} на {-delta} п.: "
        "потеря измеряется в процентных пунктах выигрыша, а кривая Lichess падает "
        "резко — уже потеря в 10 пунктов даёт около 65, а не 90 по линейной формуле."
    )
