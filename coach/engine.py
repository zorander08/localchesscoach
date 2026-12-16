"""Обёртка над Stockfish: оценка, лучшие линии, ход соперника."""
from __future__ import annotations

import chess
import chess.engine
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generic, TypeVar

from . import config
from .winpct import cp_to_winpct

MATE_CP = 9000

# Сколько результатов анализа держим в LRU-кеше Engine (см. AnalysisCache).
ANALYSIS_CACHE_SIZE = 128


@dataclass
class Line:
    rank: int
    cp: int | None            # сантипешки с точки зрения стороны, чей ход
    mate: int | None          # мат в N (положительный = мы ставим мат)
    pv: list[chess.Move]

    @property
    def score_cp(self) -> int:
        """Единая числовая оценка: мат конвертируем в большие сантипешки."""
        if self.mate is not None:
            sign = 1 if self.mate > 0 else -1
            return sign * (MATE_CP - min(abs(self.mate), 100) * 10)
        return self.cp or 0

    @property
    def is_mate(self) -> bool:
        return self.mate is not None


@dataclass
class Analysis:
    fen: str
    turn: chess.Color
    depth: int
    lines: list[Line] = field(default_factory=list)

    @property
    def best(self) -> Line | None:
        return self.lines[0] if self.lines else None

    def eval_cp(self, rank: int = 0) -> int:
        if rank >= len(self.lines):
            return 0
        return self.lines[rank].score_cp


_K = TypeVar("_K")
_V = TypeVar("_V")


class AnalysisCache(Generic[_K, _V]):
    """LRU-кеш ограниченного размера, без зависимости от Stockfish.

    get() обновляет «свежесть» ключа, put() при переполнении вытесняет
    самый давний (наименее недавно использованный) ключ. maxsize=0 —
    кеш отключён: put() ничего не хранит.

    Кеш хранит ссылки как есть; изоляцию от мутаций вызывающего кода
    обеспечивает Engine: он кладёт в кеш и возвращает копии Analysis
    (см. _copy_analysis). Не потокобезопасен — в вебе Engine дёргается
    только из одного потока JOBS.
    """

    def __init__(self, maxsize: int = ANALYSIS_CACHE_SIZE):
        if maxsize < 0:
            raise ValueError(f"maxsize не может быть отрицательным: {maxsize}")
        self.maxsize = maxsize
        self._store: OrderedDict[_K, _V] = OrderedDict()

    def get(self, key: _K, default: _V | None = None) -> _V | None:
        """Значение по ключу (станет самым свежим) или default при промахе."""
        try:
            value = self._store[key]
        except KeyError:
            return default
        self._store.move_to_end(key)
        return value

    def put(self, key: _K, value: _V) -> None:
        """Записывает значение; при переполнении вытесняет самый давний ключ."""
        if self.maxsize == 0:
            return
        if key in self._store:
            self._store.move_to_end(key)
        self._store[key] = value
        while len(self._store) > self.maxsize:
            self._store.popitem(last=False)  # самый давний ключ — в начале

    def clear(self) -> None:
        """Полностью сбрасывает кеш."""
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


def _copy_analysis(analysis: Analysis) -> Analysis:
    """Копия Analysis, достаточная, чтобы мутации вызывающего кода не портили кеш.

    Новые объекты Line и новые списки pv/lines; chess.Move неизменяемы,
    поэтому их можно разделять между копиями.
    """
    return Analysis(
        fen=analysis.fen,
        turn=analysis.turn,
        depth=analysis.depth,
        lines=[
            Line(rank=line.rank, cp=line.cp, mate=line.mate, pv=list(line.pv))
            for line in analysis.lines
        ],
    )


class Engine:
    """Один процесс Stockfish на всё приложение."""

    def __init__(
        self,
        path: str | Path | None = None,
        threads: int | None = None,
        hash_mb: int | None = None,
        cache_size: int | None = None,
    ):
        # кеш создаём до запуска Stockfish: невалидный размер упадёт сразу
        self._cache: AnalysisCache[tuple, Analysis] = AnalysisCache(
            ANALYSIS_CACHE_SIZE if cache_size is None else cache_size
        )
        # Временная быстрая глубина для анализов без явного depth (см. quick_depth).
        self._depth_override: int | None = None
        path = Path(path or config.STOCKFISH_PATH)
        if not path.exists():
            raise FileNotFoundError(
                f"Stockfish не найден: {path}\n"
                "Поставь движок одной командой: python scripts/fetch_stockfish.py\n"
                "Или скачай релиз https://github.com/official-stockfish/Stockfish/releases "
                "и укажи путь в STOCKFISH_PATH."
            )
        self.engine = chess.engine.SimpleEngine.popen_uci(str(path))
        try:
            self.engine.configure(
                {
                    "Threads": threads or config.SF_THREADS,
                    "Hash": hash_mb or config.SF_HASH_MB,
                }
            )
        except chess.engine.EngineError:
            pass  # не все сборки поддерживают опции

    # ------------------------------------------------------------------
    def _limit(self, depth: int | None = None) -> chess.engine.Limit:
        """Лимит поиска: явная глубина > quick_depth() > SF_MOVETIME > SF_DEPTH.

        Limit(depth=...) — поиск ровно на глубину полуходов:
        https://python-chess.readthedocs.io/en/latest/engine.html
        """
        if depth is not None:
            return chess.engine.Limit(depth=depth)
        if self._depth_override is not None:
            return chess.engine.Limit(depth=self._depth_override)
        if config.SF_MOVETIME > 0:
            return chess.engine.Limit(time=config.SF_MOVETIME)
        return chess.engine.Limit(depth=config.SF_DEPTH)

    @contextmanager
    def quick_depth(self, depth: int | None = None) -> Iterator[None]:
        """Временный контекст быстрой глубины для вызовов без параметра depth.

        Нужен вебу для подсказок: Coach.hint_position внутри зовёт
        Engine.analyse(board, multipv=...) без depth, а coach.py — чужая зона.
        В вебе Engine дёргается только из одного потока JOBS, поэтому
        переопределение не пересекается с разбором; вложенные контексты
        восстанавливаются корректно. По документации python-chess SimpleEngine
        потокобезопасен, но новая команда отменяет предыдущую — параллельные
        анализы всё равно нельзя, нас спасает сериализация в JOBS.
        """
        prev = self._depth_override
        self._depth_override = config.SF_QUICK_DEPTH if depth is None else depth
        try:
            yield
        finally:
            self._depth_override = prev

    def analyse(
        self, board: chess.Board, multipv: int = 3, depth: int | None = None
    ) -> Analysis:
        """Анализ позиции; повторные запросы берутся из LRU-кеша.

        depth=None — глубина из _limit() (SF_DEPTH или SF_MOVETIME);
        явный depth (интерактивная оценка SF_QUICK_DEPTH) важнее и времени.
        Ключ — (fen, multipv, (time, depth) из _limit()): одна и та же
        позиция в вебе считается несколько раз за цикл (state() после
        хода, подсказка, «спроси тренера»), а вызов Stockfish — самый
        дорогой в приложении. Быстрые и полные оценки одной позиции лежат
        в кеше раздельно, а позиция после хода N (она же перед ходом N+1
        в разборе) переиспользуется между плитами. В кеш кладётся копия,
        наружу возвращается копия, чтобы вызывающий код не мог случайно
        испортить кеш мутацией списков lines/pv.
        """
        fen = board.fen()
        limit = self._limit(depth)
        key = (fen, multipv, (limit.time, limit.depth))
        cached = self._cache.get(key)
        if cached is not None:
            return _copy_analysis(cached)
        try:
            self.engine.configure({"UCI_LimitStrength": False})
        except chess.engine.EngineError:
            pass
        infos = self.engine.analyse(board, limit, multipv=multipv)
        if isinstance(infos, dict):
            infos = [infos]
        lines: list[Line] = []
        for i, info in enumerate(infos, start=1):
            score = info["score"].pov(board.turn)
            lines.append(
                Line(
                    rank=info.get("multipv", i),
                    cp=None if score.is_mate() else score.score(),
                    mate=score.mate() if score.is_mate() else None,
                    pv=list(info.get("pv", [])),
                )
            )
        depth = max((i.get("depth", 0) for i in infos), default=0)
        result = Analysis(fen=fen, turn=board.turn, depth=depth, lines=lines)
        self._cache.put(key, _copy_analysis(result))
        return result

    # ------------------------------------------------------------------
    def opponent_move(self, board: chess.Board, elo: int | None = None) -> chess.Move:
        """Ход соперника-человека (Stockfish с ограничением силы)."""
        elo = elo or config.OPPONENT_ELO
        elo = max(1320, min(3190, elo))
        self.engine.configure({"UCI_LimitStrength": True, "UCI_Elo": elo})
        result = self.engine.play(board, chess.engine.Limit(time=0.2))
        return result.move

    def close(self) -> None:
        self._cache.clear()
        try:
            self.engine.quit()
        except Exception:
            pass

    def __enter__(self) -> "Engine":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Sparring:
    """Отдельный процесс Stockfish с ограничением силы.

    Нужен, чтобы режим «играй как 1400» не портил оценки анализатора:
    UCI_LimitStrength ухудшает и игру, и оценку позиции.
    """

    def __init__(self, elo: int | None = None, path: str | Path | None = None):
        path = Path(path or config.STOCKFISH_PATH)
        self.elo = elo or config.OPPONENT_ELO
        self.engine = chess.engine.SimpleEngine.popen_uci(str(path))
        if self.elo >= 1320:
            # штатный калиброванный режим Stockfish
            self.opts: dict = {"UCI_LimitStrength": True, "UCI_Elo": min(3190, int(self.elo))}
        else:
            # UCI_Elo ниже 1320 не умеет: ослабляем через Skill Level
            self.opts = {"Skill Level": max(0, min(20, round((self.elo - 800) / 100)))}
        try:
            self.engine.configure(self.opts)
        except chess.engine.EngineError:
            pass

    # ------------------------------------------------------------------
    def _full_strength(self, board: chess.Board, depth: int) -> chess.engine.Info:
        self.engine.configure({"UCI_LimitStrength": False, "Skill Level": 20})
        try:
            return self.engine.analyse(board, chess.engine.Limit(depth=depth))
        finally:
            self.engine.configure(self.opts)

    def move(self, board: chess.Board, time: float | None = None) -> chess.Move:
        t = time if time is not None else (0.5 if self.elo >= 1800 else 0.3)
        result = self.engine.play(board, chess.engine.Limit(time=t))
        mv = result.move
        if mv is None:
            return mv
        # страховка от грубых зевков: ослабленная игра не должна отдавать фигуры просто так
        if self.elo < 2600:
            try:
                info_best = self._full_strength(board, depth=12)
                pv = info_best.get("pv") or []
                best = pv[0] if pv else None
                score_best = info_best.get("score")
                if best is not None and score_best is not None:
                    after = board.copy(stack=False)
                    after.push(mv)
                    info_after = self._full_strength(after, depth=10)
                    score_after = info_after.get("score")
                    if score_after is not None:
                        wp_best = cp_to_winpct(score_best.pov(board.turn).score(mate_score=MATE_CP))
                        wp_chosen = cp_to_winpct(score_after.pov(board.turn).score(mate_score=MATE_CP))
                        if wp_best - wp_chosen >= 20:
                            mv = best
            except chess.engine.EngineError:
                pass
        return mv

    def close(self) -> None:
        try:
            self.engine.quit()
        except Exception:
            pass
