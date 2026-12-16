"""Тесты LRU-кеша анализа (без Stockfish: движок в тестах не запускаем)."""
import pytest

from coach.engine import ANALYSIS_CACHE_SIZE, AnalysisCache


def _key(fen: str, multipv: int = 1, depth: int | None = 16):
    """Ключ в том же виде, что строит Engine.analyse."""
    return (fen, multipv, (None, depth))


def test_get_miss():
    cache = AnalysisCache(maxsize=4)
    assert cache.get("нет-такого") is None
    assert cache.get("нет-такого", default="запас") == "запас"
    assert len(cache) == 0


def test_put_get():
    cache = AnalysisCache(maxsize=4)
    cache.put(_key("fen-a"), "оценка-a")
    cache.put(_key("fen-b"), "оценка-b")
    assert cache.get(_key("fen-a")) == "оценка-a"
    assert cache.get(_key("fen-b")) == "оценка-b"
    assert len(cache) == 2


def test_keys_differ_by_multipv_and_depth():
    # та же позиция, но другой multipv/глубина — другая запись кеша
    cache = AnalysisCache(maxsize=8)
    cache.put(_key("fen", multipv=1, depth=16), "multipv1")
    cache.put(_key("fen", multipv=3, depth=16), "multipv3")
    cache.put(_key("fen", multipv=1, depth=12), "depth12")
    assert cache.get(_key("fen", multipv=1, depth=16)) == "multipv1"
    assert cache.get(_key("fen", multipv=3, depth=16)) == "multipv3"
    assert cache.get(_key("fen", multipv=1, depth=12)) == "depth12"
    assert len(cache) == 3


def test_put_same_key_updates_without_growth():
    cache = AnalysisCache(maxsize=4)
    cache.put("k", "старое")
    cache.put("k", "новое")
    assert cache.get("k") == "новое"
    assert len(cache) == 1


def test_overflow_evicts_oldest():
    cache = AnalysisCache(maxsize=2)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("c", 3)  # переполнение: вытесняется самый давний "a"
    assert cache.get("a") is None
    assert cache.get("b") == 2
    assert cache.get("c") == 3
    assert len(cache) == 2


def test_get_refreshes_recency():
    cache = AnalysisCache(maxsize=2)
    cache.put("a", 1)
    cache.put("b", 2)
    assert cache.get("a") == 1  # "a" теперь самый свежий, "b" — самый давний
    cache.put("c", 3)  # вытесняется "b", а не "a"
    assert cache.get("a") == 1
    assert cache.get("b") is None
    assert cache.get("c") == 3


def test_put_existing_refreshes_recency():
    cache = AnalysisCache(maxsize=2)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("a", 10)  # обновление тоже делает ключ самым свежим
    cache.put("c", 3)  # вытесняется "b"
    assert cache.get("a") == 10
    assert cache.get("b") is None
    assert cache.get("c") == 3
    assert len(cache) == 2


def test_clear_resets_cache():
    cache = AnalysisCache(maxsize=4)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.clear()
    assert len(cache) == 0
    assert cache.get("a") is None
    assert cache.get("b") is None
    # после сброса кеш продолжает работать
    cache.put("a", 10)
    assert cache.get("a") == 10
    assert len(cache) == 1


def test_zero_maxsize_disables_cache():
    cache = AnalysisCache(maxsize=0)
    cache.put("a", 1)
    assert cache.get("a") is None
    assert len(cache) == 0


def test_negative_maxsize_rejected():
    with pytest.raises(ValueError):
        AnalysisCache(maxsize=-1)


def test_default_maxsize_is_constant():
    cache = AnalysisCache()
    assert cache.maxsize == ANALYSIS_CACHE_SIZE
    assert 64 <= cache.maxsize <= 128
