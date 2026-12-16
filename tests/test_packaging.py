"""Упаковка для GitHub: выбор ассета Stockfish и поиск движка в config.

Без сети и без запуска Stockfish: проверяются чистые функции.
"""
import importlib.util
from pathlib import Path

import pytest
import requests

from coach import config

ROOT = Path(__file__).resolve().parent.parent


def _load_fetch_module():
    path = ROOT / "scripts" / "fetch_stockfish.py"
    spec = importlib.util.spec_from_file_location("fetch_stockfish", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ASSETS = [
    "stockfish-android-armv8.tar",
    "stockfish-fedora-x86-64.tar",
    "stockfish-macos-mojave-x86-64.tar",
    "stockfish-ubuntu-x86-64-avx2.tar",
    "stockfish-ubuntu-x86-64-sse41-popcnt.tar",
    "stockfish-ubuntu-x86-64.tar",
    "stockfish-windows-x86-64-avx2.zip",
    "stockfish-windows-x86-64-sse41-popcnt.zip",
    "stockfish-windows-x86-64.zip",
    "source-code.zip",
]


def test_pick_asset_windows():
    pick = _load_fetch_module().pick_asset
    assert pick(ASSETS, system="Windows", machine="AMD64") == "stockfish-windows-x86-64-avx2.zip"


def test_pick_asset_linux():
    pick = _load_fetch_module().pick_asset
    assert pick(ASSETS, system="Linux", machine="x86_64") == "stockfish-ubuntu-x86-64-avx2.tar"


def test_pick_asset_macos_falls_back_to_x86_when_only_it_exists():
    pick = _load_fetch_module().pick_asset
    assert pick(ASSETS, system="Darwin", machine="arm64") == "stockfish-macos-mojave-x86-64.tar"
    assert pick([], system="Linux", machine="x86_64") is None


def test_fetch_checks_http_status(tmp_path, monkeypatch):
    """403/500 от GitHub API не маскируются под «нет подходящего ассета»."""
    mod = _load_fetch_module()
    monkeypatch.setattr(mod, "TARGET_DIR", tmp_path / "stockfish")

    class BadResponse:
        status_code = 403

        def raise_for_status(self):
            raise requests.HTTPError("403 Client Error: rate limit exceeded")

        def json(self):  # если статус не проверен, код дошёл бы сюда
            raise AssertionError("json() не должен вызываться при ошибке HTTP")

    monkeypatch.setattr(mod.requests, "get", lambda *a, **kw: BadResponse())
    with pytest.raises(requests.HTTPError):
        mod.install(force=True)


def test_find_stockfish_prefers_env(tmp_path, monkeypatch):
    fake = tmp_path / "my-stockfish"
    monkeypatch.setenv("STOCKFISH_PATH", str(fake))
    assert config._find_stockfish() == fake


def test_find_stockfish_without_env_returns_path(monkeypatch):
    monkeypatch.delenv("STOCKFISH_PATH", raising=False)
    found = config._find_stockfish()
    assert isinstance(found, Path)
    assert found.suffix in (".exe", "") or found.name.startswith("stockfish")
