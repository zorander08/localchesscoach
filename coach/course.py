"""Интерактивный курс основ шахмат: 6 уроков с теорией и практикой.

Каждый урок — последовательность шагов двух типов:
- ``theory`` — короткий текст, по желанию со статичной позицией ``fen``;
- ``task`` — позиция ``fen``, ход-решение (``solutions`` в UCI), подсказка
  и объяснение, которое показывается только после верного хода.

Клиенту (``get_lesson``) решения, SAN-ответ и объяснения не отдаются:
проверка идёт на сервере в ``check_answer``. Прогресс хранится в SQLite
(``data/course.db``): номер следующего незавершённого шага урока. Урок
считается пройденным, когда сохранённый шаг >= числа шагов. Курс работает
без Stockfish и без сети.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import chess

from . import config

DEFAULT_DB = config.DATA_DIR / "course.db"

LESSONS: list[dict] = [
    {
        "id": "basics",
        "title": "Мат, шах и ценность фигур",
        "subtitle": "Как заканчивается партия и зачем считать материал",
        "level": "Новичок",
        "minutes": 5,
        "steps": [
            {
                "type": "theory",
                "title": "Шах, мат и пат",
                "text": (
                    "Партия заканчивается матом: король под шахом, и у него нет ни одного "
                    "спасения — ни убежать, ни закрыться, ни съесть атакующую фигуру. "
                    "Шах — это только нападение на короля, на него нужно ответить. "
                    "Пат — у стороны нет ни одного легального хода, но король не под шахом: "
                    "это ничья, поэтому не спеши отнимать у соперника последние ходы."
                ),
                "fen": "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",
            },
            {
                "type": "theory",
                "title": "Ценность фигур",
                "text": (
                    "Считай материал в пешках: пешка — 1, конь и слон — по 3, ладья — 5, "
                    "ферзь — 9. Король бесценен, его нельзя отдать. Выгодный размен "
                    "поднимает ценность: отдал пешку (1), забрал коня (3) — заработал 2. "
                    "Прежде чем бить, проверь, не побьют ли твою фигуру в ответ."
                ),
            },
            {
                "type": "task",
                "title": "Мат в один ход",
                "prompt": "Ход белых. Найди мат в один ход ладьёй.",
                "fen": "6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1",
                "solutions": ["d1d8"],
                "san": "Rd8#",
                "hint": "Ладья на d1 идёт на восьмую горизонталь: король на g8 заперт своими пешками.",
                "explain": (
                    "Rd8# — мат. Ладья бьёт по всей восьмой горизонтали, а пешки f7, g7 и h7 "
                    "не дают королю уйти. Король не может ни съесть ладью, ни закрыться."
                ),
            },
            {
                "type": "task",
                "title": "Мат на f7",
                "prompt": "Ход белых. Ферзь и слон уже нацелены на f7 — заверши атаку.",
                "fen": "r1bqkb1r/pppp1ppp/2n2n2/4p2Q/2B1P3/2N5/PPPP1PPP/R1B1K1NR w KQkq - 4 4",
                "solutions": ["h5f7"],
                "san": "Qxf7#",
                "hint": "Ферзь с h5 бьёт пешку f7 — её защищает только король, а слон c4 прикрывает ферзя.",
                "explain": (
                    "Qxf7# — мат. Король e8 под шахом ферзя, слон c4 защищает ферзя на f7, "
                    "а поле e7 занято своими же фигурами. Это классический мат в начале партии."
                ),
            },
            {
                "type": "task",
                "title": "Забери ферзя",
                "prompt": "Соперник оставил ферзя под ударом. Каким ходом его забрать?",
                "fen": "4k3/8/8/3q4/8/8/8/3QK3 w - - 0 1",
                "solutions": ["d1d5"],
                "san": "Qxd5",
                "hint": "Твой ферзь стоит на d1, ферзь соперника — на d5. Между ними только пустые поля.",
                "explain": (
                    "Qxd5 забирает ферзя (9 пешек). Перед взятием полезно взглянуть, "
                    "не защищён ли ферзь соперника: здесь его никто не прикрывает."
                ),
            },
        ],
    },
    {
        "id": "development",
        "title": "Дебют: центр и развитие",
        "subtitle": "Три правила, которые работают в начале почти любой партии",
        "level": "Новичок",
        "minutes": 6,
        "steps": [
            {
                "type": "theory",
                "title": "Три правила начала партии",
                "text": (
                    "1) Займи центр пешками: e4 или d4 — оттуда фигуры бьют дальше. "
                    "2) Выводи лёгкие фигуры — коней и слонов — к центру, по одному разу, "
                    "чтобы не терять темпы. 3) Рокируйся: король уходит из центра под защиту "
                    "пешек, а ладьи встают на одну линию. Не выводи ферзя рано — его легко атаковать."
                ),
            },
            {
                "type": "task",
                "title": "Займи центр",
                "prompt": "Сделай хороший ход пешкой в центре: e4 или d4.",
                "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
                "solutions": ["e2e4", "d2d4"],
                "san": "e4 или d4",
                "hint": "Пешки ходят вперёд на одно или два поля. Выбери пешку на вертикали e или d.",
                "explain": (
                    "e4 или d4 — пешка занимает центр и открывает дорогу слону и ферзю. "
                    "Оба хода хороши; главное — не тратить первые ходы на пешки у края доски."
                ),
            },
            {
                "type": "task",
                "title": "Развей коня",
                "prompt": "Выведи коня на сильное центральное поле: g1f3 (Nf3) или b1c3 (Nc3).",
                "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
                "solutions": ["g1f3", "b1c3"],
                "san": "Nf3 или Nc3",
                "hint": "Конь ходит буквой Г. Из начальной позиции с g1 он идёт на f3, с b1 — на c3.",
                "explain": (
                    "Nf3 или Nc3 — конь сразу нападает на пешки e5/d4 и готов к рокировке. "
                    "Сравни с ходом края доски: конь на a3 или h3 почти ничего не контролирует."
                ),
            },
            {
                "type": "task",
                "title": "Сделай рокировку",
                "prompt": "Король и ладья готовы. Защити короля короткой рокировкой.",
                "fen": "r1bqk2r/pppp1ppp/2n2n2/2b1p3/2B1P3/2NP1N2/PPP2PPP/R1BQK2R w KQkq - 5 6",
                "solutions": ["e1g1"],
                "san": "O-O",
                "hint": "Передвинь короля с e1 на g1 и ладью с h1 на f1: это один ход-рокировка.",
                "explain": (
                    "O-O — короткая рокировка. Король ушёл с открытой линии e в безопасный угол, "
                    "ладья h1 встала в игру на f1. Права на рокировку даны в позиции заранее."
                ),
            },
        ],
    },
    {
        "id": "fork",
        "title": "Вилка и двойной удар",
        "subtitle": "Как одной фигурой напасть сразу на две цели",
        "level": "Базовый",
        "minutes": 6,
        "steps": [
            {
                "type": "theory",
                "title": "Что такое вилка",
                "text": (
                    "Вилка — это нападение одной фигурой сразу на две цели. Соперник может "
                    "спасти только одну — вторую ты забираешь. Особенно сильна вилка конём: "
                    "коня трудно прогнать или защитить от него сразу оба поля. "
                    "Ищи вилку с шахом: у соперника нет времени на защиту, он обязан ответить на шах."
                ),
                "fen": "r3k3/8/8/1N6/8/8/8/1K6 w - - 0 1",
            },
            {
                "type": "task",
                "title": "Вилка конём с шахом",
                "prompt": "Ход белых. Найди вилку конём одновременно на короля и ладью.",
                "fen": "r3k3/8/8/1N6/8/8/8/1K6 w - - 0 1",
                "solutions": ["b5c7"],
                "san": "Nc7+",
                "hint": "Из b5 конь может пойти на c7, a7 или d6. На c7 он атакует и короля e8, и ладью a8.",
                "explain": (
                    "Nc7+ — шах и вилка. Король обязан уйти, после чего конь забирает ладью a8. "
                    "Проверяй все поля коня: он один может нападать на две фигуры сразу."
                ),
            },
            {
                "type": "task",
                "title": "Вилка на ферзя",
                "prompt": "Ход белых. Конь на g4 ищет вилку на короля и ферзя.",
                "fen": "4k3/7q/8/8/6N1/8/8/4K3 w - - 0 1",
                "solutions": ["g4f6"],
                "san": "Nf6+",
                "hint": "Конь с g4 ходит на f6, h6, e5, e3, f2, h2. На f6 он бьёт короля e8 и ферзя h7.",
                "explain": (
                    "Nf6+ — вилка. Король e8 под шахом, а ферзь h7 уже под боем коня. "
                    "После ухода короля забирай ферзя — это решает партию."
                ),
            },
            {
                "type": "task",
                "title": "Вилка ладьи и короля",
                "prompt": "Ход белых. Конь на b5 должен напасть на короля f7 и ладью e8.",
                "fen": "4r3/5k2/8/1N6/8/8/8/6K1 w - - 0 1",
                "solutions": ["b5d6"],
                "san": "Nd6+",
                "hint": "Поле d6 бьёт по королю f7 и одновременно нападает на ладью e8.",
                "explain": (
                    "Nd6+ — вилка. Король f7 уходит с шахом, ладья e8 остаётся без защиты. "
                    "Центральные поля коня (d6, e6, f6) часто дают такие вилки."
                ),
            },
            {
                "type": "task",
                "title": "Вилка ферзём",
                "prompt": "Ход белых. Ферзь может напасть на короля и ладью сразу.",
                "fen": "r5k1/8/8/8/8/8/8/3Q2K1 w - - 0 1",
                "solutions": ["d1d5"],
                "san": "Qd5+",
                "hint": "Ферзь с d1 идёт на d5: по диагонали d5–e6–f7–g8 он даёт шах королю g8, а по пятой горизонтали нападает на ладью a8.",
                "explain": (
                    "Qd5+ — шах по диагонали g8 и удар по ладье a8 по пятой горизонтали. "
                    "Король отвечает, а ферзь забирает ладью. Ферзь тоже умеет делать вилки."
                ),
            },
        ],
    },
    {
        "id": "pin",
        "title": "Связка",
        "subtitle": "Пригвоздить фигуру и забрать её",
        "level": "Базовый",
        "minutes": 5,
        "steps": [
            {
                "type": "theory",
                "title": "Что такое связка",
                "text": (
                    "Связка — это нападение на фигуру, которая прикрывает более ценную фигуру "
                    "(обычно короля или ферзя) и не может уйти: иначе под удар попадёт то, что за ней. "
                    "Связанную фигуру можно атаковать пешкой или другой фигурой — она не убежит. "
                    "Слон, ладья и ферзь связывают по линиям; конь не может связывать."
                ),
                "fen": "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
            },
            {
                "type": "task",
                "title": "Свяжи коня",
                "prompt": "Ход белых. Свяжи коня c6 с королём e8 слоном.",
                "fen": "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3",
                "solutions": ["f1b5"],
                "san": "Bb5",
                "hint": "Слон с f1 идёт на b5: линия b5–c6–d7–e8 заканчивается королём соперника.",
                "explain": (
                    "Bb5 — связка. Конь c6 прикрывает короля e8 по диагонали и не может уйти. "
                    "Теперь его можно атаковать пешкой d4–d5 или просто давить по линии."
                ),
            },
            {
                "type": "task",
                "title": "Атакуй связанного коня",
                "prompt": "Конь c6 связан слоном b5. Найди ход пешкой, который нападает на него.",
                "fen": "r1bqkbnr/pppp1ppp/2n5/1B2p3/3PP3/5N2/PPP2PPP/RNBQK2R w KQkq - 0 1",
                "solutions": ["d4d5"],
                "san": "d5",
                "hint": "Пешка d4 может пойти на d5 и напасть на коня c6 с соседнего поля.",
                "explain": (
                    "d5 — пешка нападает на коня c6. Конь связан слоном b5 с королём e8 "
                    "и не может уйти, поэтому белые выигрывают фигуру."
                ),
            },
        ],
    },
    {
        "id": "discovered",
        "title": "Открытое нападение и шах",
        "subtitle": "Увести фигуру и открыть линию для слона или ладьи",
        "level": "Продвинутый",
        "minutes": 6,
        "steps": [
            {
                "type": "theory",
                "title": "Открытое нападение",
                "text": (
                    "Открытое нападение — это когда фигура уходит и открывает линию для "
                    "своей ладьи, слона или ферзя. Если открывается шах королю, это открытый шах: "
                    "соперник обязан ответить на шах и часто теряет фигуру, которую ты только что "
                    "отвёл в безопасное место. Ищи фигуры, стоящие на одной линии с королём соперника."
                ),
                "fen": "7k/5ppp/5N2/8/8/8/1B3PPP/6K1 w - - 0 1",
            },
            {
                "type": "task",
                "title": "Открытый шах конём",
                "prompt": "Конь f6 и ладья e1 уже нацелились на чёрного короля. Найди шах с уходом коня.",
                "fen": "3qk3/8/8/4N3/8/8/8/4R1K1 w - - 0 1",
                "solutions": ["e5c6"],
                "san": "Nc6+",
                "hint": "Конь уходит с e5 на c6: он даёт шах королю e8 и одновременно нападает на ферзя d8.",
                "explain": (
                    "Nc6+ — конь даёт шах и одновременно нападает на ферзя d8. "
                    "Ладья e1 тоже освободилась от коня и бьёт по линии на короля. "
                    "Такой двойной удар выигрывает ферзя."
                ),
            },
            {
                "type": "task",
                "title": "Открой слону диагональ",
                "prompt": "Слон b2 смотрит на короля h8, но конь f6 мешает. Уведи коня так, чтобы открылся шах.",
                "fen": "7k/5ppp/5N2/8/8/8/1B3PPP/6K1 w - - 0 1",
                "solutions": ["f6h5", "f6d5", "f6d7", "f6e4", "f6g4", "f6e8", "f6h7"],
                "san": "Nh5+",
                "hint": "Любой ход коня с f6 открывает диагональ b2–c3–d4–e5–f6–g7–h8. Например, Nh5+.",
                "explain": (
                    "Любой уход коня с f6 открывает слону b2 линию до короля h8 — открытый шах. "
                    "Чёрные обязаны отвечать на шах, а конь тем временем остаётся в безопасности."
                ),
            },
            {
                "type": "task",
                "title": "Форк ферзём",
                "prompt": "Ход белых. Нанеси одновременно шах королю и удар по ладье.",
                "fen": "r5k1/8/8/8/8/8/8/3Q2K1 w - - 0 1",
                "solutions": ["d1d5"],
                "san": "Qd5+",
                "hint": "Ферзь с d1 идёт на d5: по диагонали d5–e6–f7–g8 — шах королю g8, по пятой горизонтали — удар по ладье a8.",
                "explain": (
                    "Qd5+ даёт шах по диагонали g8 и нападает на ладью a8 вдоль пятой горизонтали. "
                    "После ответа короля ладья теряется — двойной удар ферзём."
                ),
            },
        ],
    },
    {
        "id": "endgame",
        "title": "Проходная пешка",
        "subtitle": "Довести пешку до превращения",
        "level": "Базовый",
        "minutes": 5,
        "steps": [
            {
                "type": "theory",
                "title": "Что такое проходная",
                "text": (
                    "Проходная пешка — та, у которой на её вертикали и на соседних файлах нет "
                    "вражеских пешек: она может дойти до последней горизонтали и стать ферзём. "
                    "В эндшпиле проходная — огромное преимущество: поддерживай её королём или ладьёй "
                    "и не давай вражескому королю встать на её пути. "
                    "Пешку на 7-й горизонтали (у белых) двигай вперёд с превращением: e8=Q."
                ),
                "fen": "7k/4P3/8/8/8/8/8/6K1 w - - 0 1",
            },
            {
                "type": "task",
                "title": "Превращение пешки",
                "prompt": "Ход белых. Пешка на e7 уже на седьмой горизонтали — доведи её до ферзя.",
                "fen": "7k/4P3/8/8/8/8/8/6K1 w - - 0 1",
                "solutions": ["e7e8q"],
                "san": "e8=Q+",
                "hint": "Пешка идёт с e7 на e8 и превращается в ферзя: e7e8q в нотации UCI.",
                "explain": (
                    "e7–e8=Q+ превращает пешку в ферзя и даёт шах. Ферзь — самая сильная фигура, "
                    "почти всегда выбирай превращение именно в него."
                ),
            },
            {
                "type": "task",
                "title": "Поддержи проходную",
                "prompt": "Ход белых. Проходная пешка a5 и ладья a1 готовы — сделай ход пешкой вперёд.",
                "fen": "6k1/8/1p6/P7/8/8/8/R5K1 w - - 0 1",
                "solutions": ["a5a6"],
                "san": "a6",
                "hint": "Ладья a1 поддерживает пешку по вертикали a. Пешка с a5 идёт на a6.",
                "explain": (
                    "a6 — пешка продвигается к превращению, ладья a1 прикрывает её сзади. "
                    "Чёрная пешка b6 пытается остановить её, но ладья и король помогут пешке пройти."
                ),
            },
        ],
    },
]


# ------------------------------------------------------------------ данные
def _db_path(db_path=None) -> Path:
    return Path(db_path) if db_path is not None else DEFAULT_DB


@contextmanager
def _connect(db_path=None):
    """Соединение с фиксированным закрытием.

    sqlite3.Connection как контекстный менеджер делает commit/rollback,
    но НЕ закрывает файл: на Windows открытое соединение держит блокировку
    и не даёт удалить/пересоздать базу. Поэтому закрываем явно.
    """
    path = _db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS course_progress (
                lesson_id TEXT PRIMARY KEY,
                step INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """
        )
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _find(lesson_id: str) -> dict:
    for lesson in LESSONS:
        if lesson["id"] == lesson_id:
            return lesson
    raise KeyError(lesson_id)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _progress_map(db_path=None) -> dict[str, int]:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT lesson_id, step FROM course_progress").fetchall()
    return {str(r["lesson_id"]): int(r["step"]) for r in rows}


def _clamp_step(lesson: dict, step) -> int:
    try:
        value = int(step)
    except (TypeError, ValueError):
        value = 0
    return max(0, min(value, len(lesson["steps"])))


# ------------------------------------------------------------------ API курса
def list_lessons(db_path=None) -> dict:
    """Список уроков с прогрессом и строка «Пройдено X из Y уроков»."""
    done_map = _progress_map(db_path)
    out = []
    completed = 0
    next_lesson = None
    for lesson in LESSONS:
        total = len(lesson["steps"])
        step = _clamp_step(lesson, done_map.get(lesson["id"], 0))
        done = total > 0 and step >= total
        if done:
            completed += 1
        elif next_lesson is None:
            next_lesson = lesson["id"]
        tasks = sum(1 for s in lesson["steps"] if s.get("type") == "task")
        out.append(
            {
                "id": lesson["id"],
                "title": lesson["title"],
                "subtitle": lesson.get("subtitle", ""),
                "level": lesson.get("level", ""),
                "minutes": lesson.get("minutes", 0),
                "steps_count": total,
                "tasks_count": tasks,
                "step": step,
                "done": done,
                "percent": int(round(100 * step / total)) if total else 0,
            }
        )
    return {
        "lessons": out,
        "total": len(out),
        "completed": completed,
        "summary": f"Пройдено {completed} из {len(out)} уроков",
        "next_lesson": next_lesson,
    }


def get_lesson(lesson_id: str, db_path=None) -> dict:
    """Урок для клиента: без solutions, san и explain у задач."""
    lesson = _find(lesson_id)
    total = len(lesson["steps"])
    saved = _progress_map(db_path).get(lesson_id, 0)
    step = _clamp_step(lesson, saved)
    public_steps = []
    for index, item in enumerate(lesson["steps"]):
        kind = item.get("type", "theory")
        step_out = {"index": index, "type": kind, "title": item.get("title", "")}
        if item.get("fen"):
            step_out["fen"] = item["fen"]
        if kind == "task":
            step_out["prompt"] = item.get("prompt", "")
            step_out["hint"] = item.get("hint", "")
        else:
            step_out["text"] = item.get("text", "")
        public_steps.append(step_out)
    return {
        "id": lesson["id"],
        "title": lesson["title"],
        "subtitle": lesson.get("subtitle", ""),
        "level": lesson.get("level", ""),
        "minutes": lesson.get("minutes", 0),
        "steps": public_steps,
        "steps_count": total,
        "step": step,
        "done": total > 0 and step >= total,
    }


def check_answer(lesson_id: str, step_index: int, uci: str, db_path=None) -> dict:
    """Проверяет ход в задании урока. Ничего не сохраняет в прогресс."""
    lesson = _find(lesson_id)
    steps = lesson["steps"]
    try:
        index = int(step_index)
    except (TypeError, ValueError):
        raise ValueError("некорректный номер шага")
    if index < 0 or index >= len(steps):
        raise ValueError("такого шага в уроке нет")
    step = steps[index]
    if step.get("type") != "task":
        raise ValueError("этот шаг не является заданием")
    board = chess.Board(step["fen"])
    try:
        move = chess.Move.from_uci(str(uci or "").strip().lower())
    except ValueError:
        raise ValueError("ход должен быть в формате uci")
    if move not in board.legal_moves:
        raise ValueError("такой ход здесь нелегален")
    tried = board.san(move)
    uci_norm = move.uci()
    solutions = {str(s).lower() for s in step.get("solutions", [])}
    correct = uci_norm in solutions
    best_san = step.get("san") or next(iter(step.get("solutions", [])), "")
    if correct:
        explain = str(step.get("explain", "") or "")
        # Если объяснение уже начинается с хода («Rd8# — мат.»), не повторяем SAN.
        if explain.startswith(str(best_san)):
            text = f"Верно. {explain}".strip()
        else:
            text = f"Верно: {best_san}. {explain}".strip()
        result = {
            "correct": True,
            "played_san": tried,
            "best_san": best_san,
            "title": "Верно",
            "text": text,
            "explain": step.get("explain", ""),
        }
    else:
        hint = step.get("hint", "")
        text = f"Пока не то: {tried}. {hint}".strip()
        result = {
            "correct": False,
            "played_san": tried,
            "best_san": best_san,
            "hint": hint,
            "title": "Неверно",
            "text": text,
        }
    # Завершён ли урок этим шагом (для кнопки «Завершить» на клиенте).
    result["last_step"] = index == len(steps) - 1
    return result


def progress(db_path=None) -> dict[str, int]:
    """Сырой прогресс: {lesson_id: сохранённый шаг}."""
    return _progress_map(db_path)


def save_progress(lesson_id: str, step: int, db_path=None) -> dict:
    """Сохраняет шаг урока (зажимается 0..len(steps)). 0 — начать заново."""
    lesson = _find(lesson_id)
    value = _clamp_step(lesson, step)
    total = len(lesson["steps"])
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO course_progress(lesson_id, step, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(lesson_id) DO UPDATE SET step = excluded.step, updated_at = excluded.updated_at
            """,
            (lesson_id, value, _now()),
        )
    return {
        "lesson_id": lesson_id,
        "step": value,
        "steps_count": total,
        "done": total > 0 and value >= total,
    }


def reset_progress(lesson_id: str | None = None, db_path=None) -> dict:
    """Сбрасывает прогресс одного урока или всего курса."""
    if lesson_id is not None and not any(l["id"] == lesson_id for l in LESSONS):
        raise KeyError(lesson_id)
    with _connect(db_path) as conn:
        if lesson_id is None:
            conn.execute("DELETE FROM course_progress")
        else:
            conn.execute("DELETE FROM course_progress WHERE lesson_id = ?", (lesson_id,))
    return list_lessons(db_path)
