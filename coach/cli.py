"""Консольный интерфейс.

    python -m coach play --elo 1400
    python -m coach review --pgn games/partie.pgn
    python -m coach fen "8/8/..." --move Nf3
    python -m coach drill --limit 10
"""
from __future__ import annotations

import argparse
import sys

import chess
import chess.pgn

from . import config, drill, profile
from .coach import Coach
from .engine import Engine
from .human import make_opponent

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _make_coach(args) -> Coach:
    if getattr(args, "depth", None):
        config.SF_DEPTH = args.depth
    engine = Engine()
    # в игре по умолчанию шаблоны (как на Chess.com): мгновенно и без воды.
    # --llm включает модель, --no-llm запрещает её в разборе.
    if getattr(args, "cmd", "") == "play":
        use_llm = bool(getattr(args, "llm", False))
    else:
        use_llm = not getattr(args, "no_llm", False)
    return Coach(engine=engine, user_elo=getattr(args, "elo", None), use_llm=use_llm)


def _parse_move(board: chess.Board, raw: str) -> chess.Move:
    # BOM прилетает при вводе из пайпа (PowerShell), пробелы — всегда
    raw = raw.replace("\ufeff", "").strip()
    for parser in (board.parse_san, board.parse_uci):
        try:
            return parser(raw)
        except ValueError:
            continue
    raise ValueError(f"Не понял ход: {raw!r}")


def cmd_play(args) -> None:
    coach = _make_coach(args)
    if coach.use_llm and not coach.llm.available():
        print(f"[i] LLM недоступна ({coach.llm.last_error}) — работаю на фактах и шаблонах.")
    opponent = make_opponent(elo=args.elo)
    human = chess.WHITE if args.color.lower() == "white" else chess.BLACK
    board = chess.Board()

    print(f"Играешь {'белыми' if human else 'чёрными'} против {config.OPPONENT} ~{args.elo}.")
    print("Команды: hint, board, undo, quit\n")

    try:
        while not board.is_game_over(claim_draw=True):
            if board.turn != human:
                move = opponent.move(board)
                print(f"Соперник: {board.san(move)}")
                board.push(move)
                continue

            print(board)
            try:
                raw = input("Твой ход: ")
            except (EOFError, KeyboardInterrupt):
                break
            cmd = raw.strip().lower()
            if cmd in ("quit", "exit", "q"):
                break
            if cmd == "board":
                continue
            if cmd == "hint":
                print("  " + coach.hint_position(board, level=1) + "\n")
                continue
            if cmd == "undo":
                for _ in range(2):
                    if board.move_stack:
                        board.pop()
                continue
            try:
                move = _parse_move(board, raw)
            except ValueError as e:
                print(f"  {e}")
                continue

            print(f"\nТвой ход: {board.san(move)}")
            rep = coach.analyse_move(board, move, level=3)
            print(f"  {rep.text}  [{rep.source}, {rep.elapsed_ms} мс]\n")
            board.push(move)
    finally:
        opponent.close()
        coach.engine.close()

    print("\nПартия окончена:", board.result(claim_draw=True))
    if board.is_checkmate():
        print("Мат. " + ("Ты выиграл!" if board.turn != human else "Ты проиграл."))


def _drill_db_path(args):
    """Путь к базе тренажёра из аргументов (db / drill_db_path / path)."""
    return (
        getattr(args, "db", None)
        or getattr(args, "drill_db_path", None)
        or getattr(args, "path", None)
    )


def _drill_total(args):
    """Всего карточек в тренажёре; None, если статистику взять не удалось.

    Ошибка базы не должна ронять разбор партии (как и само сохранение
    карточек в Coach._save_drill_mistake) — поэтому молча возвращаем None.
    """
    try:
        return int(drill.stats(db_path=_drill_db_path(args))["total"])
    except Exception:
        return None


def cmd_review(args) -> None:
    with open(args.pgn, encoding="utf-8") as f:
        game = chess.pgn.read_game(f)
    if game is None:
        print("PGN пустой или не читается.")
        return

    coach = _make_coach(args)
    only_color = None
    if args.me == "white":
        only_color = chess.WHITE
    elif args.me == "black":
        only_color = chess.BLACK
    include_drill = not getattr(args, "no_drill", False)
    # Размер тренажёра ДО разбора — после сравним и скажем, сколько нового
    # пришло. При --no-drill базу ради статистики даже не трогаем.
    before_total = _drill_total(args) if include_drill else None
    print(f"Разбор партии: {game.headers.get('White', '?')} — {game.headers.get('Black', '?')}")
    try:
        review_kwargs = dict(
            level=args.level,
            only_bad=not args.all,
            only_color=only_color,
            include_drill=include_drill,
        )
        # drill_db_path пробрасываем только если путь явно задан: у review
        # есть необязательный --db, а по умолчанию Coach пишет в обычную базу.
        drill_db_path = _drill_db_path(args)
        if drill_db_path is not None:
            review_kwargs["drill_db_path"] = drill_db_path
        reports = coach.review(game, **review_kwargs)
    finally:
        coach.engine.close()

    bad = [r for r in reports if r.grade in ("mistake", "blunder")]
    print(f"\nВсего ходов: {len(reports)}; ошибок/зевков: {len(bad)}.")
    for r in sorted(bad, key=lambda x: -x.winpct_loss)[:3]:
        print(f"  {r.san}: потеря {r.winpct_loss:.0f}% — {r.text}")

    # Сколько новых карточек разбор положил в тренажёр (дубли add_mistake
    # сам отсекает INSERT OR IGNORE, поэтому разница total честная).
    if include_drill and before_total is not None:
        after_total = _drill_total(args)
        if after_total is not None:
            added = max(0, after_total - before_total)
            print(f"В тренажёр добавлено новых карточек: {added}.")

    # Персональный контекст: что болит чаще всего и повторяется ли это снова.
    # На одной-двух карточках «чаще всего» — случайность, поэтому молчим.
    snap = profile.snapshot() or {}
    if snap.get("top_weakness") and int(snap.get("total") or 0) >= 3:
        print(f"Слабое место по разборам: {snap['top_weakness']}.")
    phrase = profile.recent_for_phrase()
    if phrase:
        print(f"Паттерн: {phrase}.")


def _is_best_move(board: chess.Board, move: chess.Move, best_san: str) -> bool:
    """Совпал ли ход пользователя с лучшим (SAN движка может отличаться +/#)."""
    if board.san(move).rstrip("+#") == (best_san or "").rstrip("+#"):
        return True
    for parser in (board.parse_san, board.parse_uci):
        try:
            return move == parser(best_san)
        except Exception:
            continue
    return False


def _next_due_hint(st) -> str | None:
    """Строка «ближайшее повторение», если на сегодня карточек уже нет.

    due_today в drill.stats() включает просроченные (срок <= сегодня),
    поэтому пустой «сегодня» означает только будущие карточки — ближайшая
    дата лежит в next_due. Если и её нет, подсказку не выдумываем.
    """
    if st.get("due_today", st.get("due", 0)):
        return None
    next_due = st.get("next_due") or st.get("next_due_date")
    if next_due:
        return f"На сегодня всё; ближайшее повторение — {next_due}."
    return None


def _print_drill_stats_extra(st) -> None:
    """Расширенная сводка для ``drill --stats`` (шапка уже напечатана)."""
    by_grade = st.get("by_grade") or {}
    # Сначала канонические грейды тренажёра, потом остальные по алфавиту.
    grade_order = [g for g in ("blunder", "mistake", "miss") if g in by_grade]
    grade_order += sorted(g for g in by_grade if g not in grade_order)
    if grade_order:
        grades_text = ", ".join(f"{g} — {by_grade.get(g, 0)}" for g in grade_order)
        print(f"По грейдам: {grades_text}.")
    print(f"На неделю (включая просроченные): {st.get('due_this_week', st.get('due_week', 0))}.")
    avg_ease = st.get("avg_ease", st.get("average_ease"))
    if avg_ease is None:
        print("Средняя лёгкость (ease): — (карточек нет).")
    else:
        print(f"Средняя лёгкость (ease): {avg_ease:.2f}.")
    hint = _next_due_hint(st)
    if hint:
        print(hint)


def _format_minutes(value) -> str:
    """Минуты для плана: 4.0 показываем как «4», 1.5 — как «1.5»."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.1f}".rstrip("0").rstrip(".")


def _format_accuracy(value) -> str:
    """Точность для строки «За неделю…»: None — честное прочерк."""
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return f"{value}%"
    if number.is_integer():
        return f"{int(number)}%"
    return f"{number:.1f}%"


def _report_get(rep, *keys, default=None):
    """Первое встретившееся значение по нескольким именам ключей отчёта."""
    if not isinstance(rep, dict):
        return default
    for key in keys:
        if key in rep:
            return rep[key]
    return default


def _call_with_fallbacks(attempts):
    """Пробует вызовы по очереди (под фейки в тестах), иначе — {}."""
    for attempt in attempts:
        try:
            return attempt()
        except TypeError:
            continue
        except Exception:
            return {}
    return {}


def _call_profile_snapshot(db_path):
    return _call_with_fallbacks([
        lambda: profile.snapshot(db_path=db_path),
        lambda: profile.snapshot(db_path),
        lambda: profile.snapshot(),
    ])


def _call_week_report(db_path):
    return _call_with_fallbacks([
        lambda: drill.week_report(db_path=db_path),
        lambda: drill.week_report(db_path),
        lambda: drill.week_report(),
    ])


def _call_daily_plan(db_path, limit, new_limit):
    return _call_with_fallbacks([
        lambda: drill.daily_plan(db_path=db_path, limit=limit, new_limit=new_limit),
        lambda: drill.daily_plan(db_path, limit, new_limit),
        lambda: drill.daily_plan(db_path=db_path, limit=limit),
        lambda: drill.daily_plan(),
    ])


def _profile_top_weakness(db_path):
    """«Слабое место» одной строкой из profile.snapshot или None."""
    snap = _call_profile_snapshot(db_path)
    if not isinstance(snap, dict):
        return None
    top = snap.get("top_weakness") or snap.get("weakness") or snap.get("top")
    return str(top) if top else None


def _accuracy_of(rep):
    """Точность в процентах из отчёта, терпимо к разным именам ключей."""
    value = _report_get(rep, "accuracy", "accuracy_percent")
    if value is not None:
        return value
    fraction = _report_get(rep, "correct_rate", "rate")
    if fraction is not None:
        try:
            number = float(fraction)
        except (TypeError, ValueError):
            return fraction
        return number * 100 if number <= 1 else number
    return None


def _plural(count, one: str, few: str, many: str) -> str:
    """Русская форма слова по числу: 1 карточка, 2 карточки, 5 карточек."""
    n = abs(int(count))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return few
    return many


def _print_week_progress(db_path) -> None:
    """Строка «За неделю: X повторений, точность Y%» после сессии."""
    rep = _call_week_report(db_path)
    if not isinstance(rep, dict):
        return
    reviews = _report_get(rep, "reviews", "repeated", "total_reviews", "reviewed", default=0)
    print(
        f"За неделю: {reviews} "
        f"{_plural(reviews, 'повторение', 'повторения', 'повторений')}, "
        f"точность {_format_accuracy(_accuracy_of(rep))}."
    )


def _trend_items(rep):
    """Нормализует trend отчёта в список (день, число) для графика."""
    trend = _report_get(rep, "trend", default=[]) or []
    items = []
    for item in trend:
        if isinstance(item, dict):
            day = item.get("date") or item.get("day") or ""
            count = item.get("count")
            if count is None:
                count = item.get("reviews", 0)
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            day, count = item[0], item[1]
        else:
            continue
        try:
            items.append((str(day), int(count)))
        except (TypeError, ValueError):
            continue
    return items


def _print_week_report(db_path) -> None:
    """Отчёт недели для ``drill --report`` (он же --week) из week_report."""
    rep = _call_week_report(db_path)
    if not isinstance(rep, dict):
        rep = {}
    correct = _report_get(rep, "correct", "success", default=0)
    wrong = _report_get(rep, "wrong", "incorrect", "failures", default=0)
    reviews = _report_get(rep, "reviews", "repeated", "total_reviews", "reviewed")
    if reviews is None:
        try:
            reviews = int(correct or 0) + int(wrong or 0)
        except (TypeError, ValueError):
            reviews = 0
    new_cards = _report_get(rep, "new_cards", "new_count", "new", "added", default=0)
    top = _report_get(rep, "top_weakness", "top weakness", "weakness", "top")
    print("Отчёт за неделю:")
    print(f"Повторений: {reviews} (верно — {correct}, неверно — {wrong}).")
    print(f"Точность: {_format_accuracy(_accuracy_of(rep))}.")
    print(f"Новых карточек: {new_cards}.")
    if top:
        text = str(top).rstrip()
        print(f"Топ-слабость: {text}" if text.endswith(".") else f"Топ-слабость: {text}.")
    else:
        print("Топ-слабость: —.")
    print("Повторения по дням:")
    items = _trend_items(rep)
    if not items:
        print("  —")
        return
    max_count = max(count for _, count in items)
    for day, count in items:
        if max_count <= 40:
            bar = "#" * count
        elif count == 0:
            bar = ""
        else:
            bar = "#" * max(1, round(count * 40 / max_count))
        print(f"{day} | {bar} {count}")


def _print_daily_plan(plan, db_path):
    """Печатает план на сегодня и слабое место; возвращает карточки плана.

    Терпимо к фейковым планам из тестов: нет estimate/new_count —
    считаем сами (0.5 мин на карточку, новые по флагу ``is_new``).
    """
    if not isinstance(plan, dict):
        plan = {}
    cards = plan.get("cards") or plan.get("plan") or []
    new_count = plan.get("new_count")
    if new_count is None:
        new_count = plan.get("new")
    if new_count is None:
        new_count = sum(1 for c in cards if isinstance(c, dict) and c.get("is_new"))
    estimate = plan.get("estimate_minutes")
    if estimate is None:
        estimate = plan.get("estimate", 0.5 * len(cards))
    print(
        f"План на сегодня: {len(cards)} "
        f"{_plural(len(cards), 'карточка', 'карточки', 'карточек')} "
        f"(~{_format_minutes(estimate)} мин), из них новых {new_count}."
    )
    top = _profile_top_weakness(db_path)
    if top:
        text = str(top).rstrip()
        print(f"Слабое место: {text}" if text.endswith(".") else f"Слабое место: {text}.")
    return cards


# Sentinel: прямым вызовам _print_drill_summary недельная строка не нужна,
# а из cmd_drill она нужна всегда — даже когда путь к базе не задан (None).
_DRILL_SUMMARY_NO_WEEK = object()


def _print_drill_summary(correct: int, wrong: int, moved: int, db_path=_DRILL_SUMMARY_NO_WEEK) -> None:
    """Короткий итог сессии: верно/неверно и сколько ушло в будущее.

    ``moved`` считаем по факту: успешная карточка получает интервал >= 1
    дня (первая ступень SM-2 по ТЗ проекта — завтра), проваленная остаётся
    на сегодня. Поэтому «на завтра и дальше» — честная формулировка.
    Если путь к базе передан явно (как из cmd_drill) — следом печатается
    строка прогресса за неделю; прямые вызовы без пути её не получают.
    """
    answered = correct + wrong
    if not answered:
        return
    print(f"\nИтог сессии: верно — {correct}, неверно — {wrong} (всего отвечено: {answered}).")
    print(f"Перенеслось на завтра и дальше: {moved}.")
    if db_path is not _DRILL_SUMMARY_NO_WEEK:
        _print_week_progress(db_path)


def cmd_drill(args) -> None:
    """Тренажёр ошибок: повторяем позиции, где раньше ошибались."""
    db_path = (
        getattr(args, "db", None)
        or getattr(args, "db_path", None)
        or getattr(args, "path", None)
    )
    drill.init_db(db_path)
    # --report/--week: только недельный отчёт, без сессии и вопросов.
    if (
        getattr(args, "report", False)
        or getattr(args, "week", False)
        or getattr(args, "week_report", False)
    ):
        _print_week_report(db_path)
        return
    st = drill.stats(db_path=db_path)
    print(f"Карточек всего: {st['total']}; на сегодня: {st['due_today']}.")
    # Фокус — в самом начале сессии (и в --stats): на чём чаще всего сыплемся.
    focus = st.get("focus")
    if focus:
        print(focus)
    if getattr(args, "stats", False):
        _print_drill_stats_extra(st)
        return
    if st["total"] == 0:
        print("База карточек пуста. Набери ошибки из разбора партии:")
        print("  python -m coach review --pgn <файл.pgn>")
        return

    # Дневной план вместо плоского due_cards: просроченные повторения
    # идут первыми, новых — не больше --new-limit (по умолчанию 3).
    # --limit по-прежнему задаёт общий размер сессии.
    limit_arg = getattr(args, "limit", 10)
    new_limit_arg = getattr(args, "new_limit", 3)
    if new_limit_arg is None:
        new_limit_arg = getattr(args, "new_cards_limit", 3)
    plan = _call_daily_plan(db_path, limit_arg, new_limit_arg)
    if not isinstance(plan, dict):
        plan = {}
    cards = _print_daily_plan(plan, db_path)
    if not cards:
        next_due = plan.get("next_due") or plan.get("next_due_date")
        if next_due:
            print(f"На сегодня всё; ближайшее повторение — {next_due}.")
        else:
            hint = _next_due_hint(st)
            if hint:
                print(hint)
            else:
                print("На сегодня всё — карточек на сегодня больше нет. Загляни завтра.")
        return

    correct = wrong = moved = 0
    for idx, card in enumerate(cards, start=1):
        board = chess.Board(card["fen"])
        print(f"\n--- Карточка {idx}/{len(cards)} ---")
        print(board)
        move = None
        while move is None:
            try:
                raw = input("Твой ход: ")
            except (EOFError, KeyboardInterrupt):
                print()
                _print_drill_summary(correct, wrong, moved, db_path=db_path)
                return
            if raw.strip().lower() in ("quit", "exit", "q"):
                _print_drill_summary(correct, wrong, moved, db_path=db_path)
                return
            try:
                move = _parse_move(board, raw)
            except ValueError as e:
                print(f"  {e} Попробуй ещё раз.")

        user_san = board.san(move)
        if _is_best_move(board, move, card["best_san"]):
            correct += 1
            print(f"Верно! {user_san} — лучший ход. Так держать.")
            updated = drill.record_result(card["id"], True, db_path=db_path)
            if updated:
                # Успех всегда двигает карточку в будущее (интервал >= 1).
                if int(updated.get("interval_days") or 0) > 0:
                    moved += 1
                print(
                    f"Следующее повторение — через {updated['interval_days']} дн. "
                    f"({updated['due_at']})."
                )
        else:
            wrong += 1
            print(f"Не то. Ты сыграл {user_san}, а лучший ход — {card['best_san']}.")
            print(f"В партии здесь было сыграно {card['played_san']} ({card.get('grade') or 'ошибка'}).")
            if card.get("best_line"):
                print(f"Лучшая линия: {card['best_line']}")
            drill.record_result(card["id"], False, db_path=db_path)
            print("Карточка остаётся на сегодня — повторим позже.")

    _print_drill_summary(correct, wrong, moved, db_path=db_path)


def cmd_fen(args) -> None:
    board = chess.Board(args.fen)
    coach = _make_coach(args)
    try:
        if not args.move:
            print(coach.hint_position(board, level=3))
            return

        move = _parse_move(board, args.move)
        print(board)
        rep = coach.analyse_move(board, move, level=args.level)
        print(f"\n{board.san(move)} — {rep.grade} | {rep.text}")
        print(f"[{rep.source}, {rep.elapsed_ms} мс]\n")
        if args.json:
            print(__import__("json").dumps(rep.facts, ensure_ascii=False, indent=2))
    finally:
        coach.engine.close()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="coach", description="Локальный шахматный тренер")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--elo", type=int, default=config.USER_ELO, help="твой рейтинг")
        sp.add_argument("--no-llm", action="store_true", help="только факты и шаблоны")
        sp.add_argument("--depth", type=int, default=None, help="глубина Stockfish")

    sp = sub.add_parser("play", help="партия с тренером")
    common(sp)
    sp.add_argument("--color", default="white", choices=["white", "black"])
    sp.add_argument("--llm", action="store_true", help="живые тексты от модели (медленнее)")
    sp.set_defaults(func=cmd_play)

    sp = sub.add_parser("review", help="разбор PGN")
    common(sp)
    sp.add_argument("--pgn", required=True)
    sp.add_argument("--level", type=int, default=3)
    sp.add_argument("--all", action="store_true", help="показывать все ходы, не только ошибки")
    sp.add_argument("--no-drill", action="store_true", help="не сохранять ошибки в тренажёр")
    sp.add_argument("--db", default=None, help="путь к базе карточек тренажёра (по умолчанию data/coach.db)")
    sp.add_argument("--me", default="both", choices=["white", "black", "both"],
                    help="какие ходы разбирать")
    sp.set_defaults(func=cmd_review)

    sp = sub.add_parser("drill", help="тренажёр ошибок (интервальное повторение)")
    sp.add_argument("--limit", type=int, default=10, help="сколько карточек повторять")
    sp.add_argument("--new-limit", type=int, default=3, help="сколько новых карточек брать в дневной план")
    sp.add_argument("--stats", action="store_true", help="только показать статистику")
    sp.add_argument("--report", "--week", "--week-report", dest="report", action="store_true",
                    help="показать отчёт за неделю и выйти")
    sp.add_argument("--db", default=None, help="путь к базе карточек (по умолчанию data/coach.db)")
    sp.set_defaults(func=cmd_drill)

    sp = sub.add_parser("fen", help="разбор одной позиции")
    common(sp)
    sp.add_argument("fen")
    sp.add_argument("--move", default=None, help="ход в SAN или UCI")
    sp.add_argument("--level", type=int, default=3)
    sp.add_argument("--json", action="store_true", help="показать FactSheet")
    sp.set_defaults(func=cmd_fen)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
