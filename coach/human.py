"""Соперник-человек: Maia-3 (если установлена) или Stockfish с ограничением силы."""
from __future__ import annotations

import chess
import chess.engine

from . import config


class HumanOpponent:
    """UCI-движок Maia-3. Ставится так:

        git clone https://github.com/CSSLab/maia3 && cd maia3 && pip install .
        maia3-cache --model maia3-5m

    и в конфиге OPPONENT=maia.
    """

    def __init__(self, path: str | None = None, elo: int | None = None):
        self.path = path or config.MAIA_PATH
        self.elo = elo or config.OPPONENT_ELO
        self.engine = chess.engine.SimpleEngine.popen_uci(self.path, timeout=120)
        for opt, value in (("Elo", self.elo), ("SelfElo", self.elo), ("OppoElo", self.elo)):
            try:
                self.engine.configure({opt: value})
            except chess.engine.EngineError:
                pass

    def move(self, board: chess.Board) -> chess.Move:
        result = self.engine.play(board, chess.engine.Limit(time=0.3))
        return result.move

    def close(self) -> None:
        try:
            self.engine.quit()
        except Exception:
            pass


def make_opponent(kind: str | None = None, elo: int | None = None):
    """Возвращает объект с методом .move(board) и .close()."""
    from .engine import Sparring

    kind = (kind or config.OPPONENT).lower()
    if kind == "maia":
        try:
            return HumanOpponent(elo=elo)
        except Exception as e:  # noqa: BLE001
            print(f"[!] Maia не запустилась ({e}), играем против Stockfish.")
    return Sparring(elo=elo)
