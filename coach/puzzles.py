"""Импорт и решение задач Lichess без движка и сетевых зависимостей.

Исходные данные Lichess Puzzle Database распространяются по CC0:
https://database.lichess.org/
"""
from __future__ import annotations

import csv
import random
import sqlite3
import threading
import uuid
from pathlib import Path

import chess

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "puzzles.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS puzzles (
 puzzle_id TEXT PRIMARY KEY, fen TEXT NOT NULL, moves TEXT NOT NULL,
 rating INTEGER NOT NULL, popularity INTEGER NOT NULL, themes TEXT NOT NULL,
 game_url TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS puzzles_rating ON puzzles(rating, popularity DESC);
"""


def _rows(source):
    if hasattr(source, "read"):
        yield from csv.DictReader(source)
    elif isinstance(source, (str, Path)):
        with open(source, encoding="utf-8-sig", newline="") as stream:
            yield from csv.DictReader(stream)
    else:
        yield from source


def import_csv(source, db_path=DEFAULT_DB, batch_size=1000, limit=None):
    """Импортирует CSV-строки; повторный импорт безопасен по PuzzleId."""
    if batch_size < 1:
        raise ValueError("batch_size должен быть положительным")
    if limit is not None and limit < 0:
        raise ValueError("limit не может быть отрицательным")
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    inserted = 0
    scanned = 0
    try:
        conn.executescript(SCHEMA)
        batch = []
        for row in _rows(source):
            if limit is not None and scanned >= limit:
                break
            scanned += 1
            try:
                item = (row["PuzzleId"], row["FEN"], row["Moves"], int(row["Rating"]),
                        int(row.get("Popularity", 0) or 0), row.get("Themes", ""),
                        row.get("GameUrl", ""))
                if not item[0] or len(item[2].split()) < 2:
                    continue
                # Validate imported positions/solution up front, fail with row context.
                board = chess.Board(item[1])
                if not board.is_valid():
                    raise ValueError("invalid FEN position")
                for uci in item[2].split():
                    move = chess.Move.from_uci(uci)
                    if move not in board.legal_moves:
                        raise ValueError(f"illegal solution move {uci}")
                    board.push(move)
                batch.append(item)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"Некорректная строка задачи {row.get('PuzzleId', '?')}: {exc}") from exc
            if len(batch) >= batch_size:
                cursor = conn.executemany("INSERT OR IGNORE INTO puzzles VALUES (?,?,?,?,?,?,?)", batch)
                inserted += cursor.rowcount
                batch.clear()
        if batch:
            cursor = conn.executemany("INSERT OR IGNORE INTO puzzles VALUES (?,?,?,?,?,?,?)", batch)
            inserted += cursor.rowcount
        conn.commit()
        return inserted
    finally:
        conn.close()


def get_puzzle(db_path=DEFAULT_DB, rating_min=0, rating_max=4000, theme=None):
    path = Path(db_path)
    if not path.exists():
        return None
    clauses, args = ["rating BETWEEN ? AND ?"], [rating_min, rating_max]
    if theme:
        # % и _ в названии темы — обычные символы, а не шаблоны LIKE.
        escaped = theme.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("(' ' || themes || ' ') LIKE ? ESCAPE '\\'")
        args.append(f"% {escaped} %")
    try:
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM puzzles WHERE " + " AND ".join(clauses) +
                                " ORDER BY popularity DESC LIMIT 30", args).fetchall()
            return dict(random.choice(rows)) if rows else None
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        # Нет базы или повреждённая база: UI покажет объяснимое пустое состояние.
        return None


def has_puzzles(db_path=DEFAULT_DB) -> bool:
    """Есть ли в базе хотя бы одна задача (для отличания «пусто» и «не нашлось»)."""
    path = Path(db_path)
    if not path.exists():
        return False
    try:
        conn = sqlite3.connect(path)
        try:
            return conn.execute("SELECT 1 FROM puzzles LIMIT 1").fetchone() is not None
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False


class PuzzleService:
    """Хранит ход решения в памяти по случайному токену, без глобального движка."""
    def __init__(self, db_path=DEFAULT_DB):
        self.db_path = Path(db_path)
        self.sessions = {}
        self.lock = threading.Lock()

    def has_puzzles(self) -> bool:
        return has_puzzles(self.db_path)

    def next(self, rating_min=0, rating_max=4000, theme=None):
        item = get_puzzle(self.db_path, rating_min, rating_max, theme)
        if item is None:
            return None
        moves = item["moves"].split()
        board = chess.Board(item["fen"])
        setup = chess.Move.from_uci(moves[0])
        if setup not in board.legal_moves:
            return None
        board.push(setup)
        token = uuid.uuid4().hex
        with self.lock:
            while len(self.sessions) >= 32:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[token] = {"item": item, "moves": moves, "index": 1, "board": board}
        return {"token": token, "fen": board.fen(), "rating": item["rating"],
                "themes": item["themes"], "game_url": item["game_url"]}

    def answer(self, token, uci):
        with self.lock:
            state = self.sessions.get(token)
            if state is None:
                return None
            board, moves, idx = state["board"], state["moves"], state["index"]
            try:
                move = chess.Move.from_uci(uci)
            except ValueError:
                return {"correct": False, "complete": False, "error": "invalid"}
            if move not in board.legal_moves:
                return {"correct": False, "complete": False, "error": "illegal"}
            expected = chess.Move.from_uci(moves[idx]) if idx < len(moves) else None
            mate_in_one = "mateIn1" in state["item"]["themes"].split()
            # Mate-in-one permits any legal mating move, not merely the stored line.
            copy = board.copy()
            copy.push(move)
            if expected != move and not (mate_in_one and copy.is_checkmate()):
                return {"correct": False, "complete": False, "error": "wrong"}
            board.push(move)
            state["index"] = idx + 1
            if board.is_checkmate() or state["index"] >= len(moves):
                del self.sessions[token]
                return {"correct": True, "complete": True, "fen": board.fen()}
            # The opponent's reply is at the next even index; apply and return it.
            reply = chess.Move.from_uci(moves[state["index"]])
            if reply in board.legal_moves:
                san = board.san(reply)
                board.push(reply)
                state["index"] += 1
            else:
                san = ""
            if state["index"] >= len(moves):
                del self.sessions[token]
                return {"correct": True, "complete": True, "fen": board.fen(), "reply": san}
            return {"correct": True, "complete": False, "fen": board.fen(), "reply": san}
