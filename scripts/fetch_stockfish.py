"""Скачивает Stockfish с GitHub Releases в engines/stockfish/.

    python scripts/fetch_stockfish.py            # поставить/обновить движок
    python scripts/fetch_stockfish.py --check    # только показать, что нашлось
    python scripts/fetch_stockfish.py --force    # перекачать поверх

Скрипт ничего не ломает в проекте: кладёт ОДИН бинарник в engines/stockfish/
(эта папка в .gitignore) и печатает, какую переменную окружения выставить,
если путь нестандартный. Работает на Windows, Linux и macOS; зависит только
от requests, который уже есть в requirements.txt.

Имена ассетов у Stockfish меняются от релиза к релизу, поэтому выбор идёт
по подстрокам (см. pick_asset) — это единственная «умная» часть и она
покрыта тестами.
"""
from __future__ import annotations

import argparse
import io
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
TARGET_DIR = ROOT / "engines" / "stockfish"
RELEASES_API = "https://api.github.com/repos/official-stockfish/Stockfish/releases/latest"
TIMEOUT = 60

# Приоритет архитектур: avx2 быстрее, но не на всех CPU; ниже — безопасные.
_WINDOWS_ORDER = ("windows-x86-64-avx2", "windows-x86-64", "windows")
_LINUX_ORDER = (
    "ubuntu-x86-64-avx2",
    "ubuntu-x86-64-sse41-popcnt",
    "ubuntu-x86-64",
    "linux",
)


def _norm(text: str) -> str:
    return text.lower().replace("_", "-")


def pick_asset(names, system: str | None = None, machine: str | None = None) -> str | None:
    """Выбирает имя ассета под платформу. Чистая функция — удобно тестировать.

    names   — имена файлов из GitHub Release;
    system  — platform.system(): Windows / Linux / Darwin (по умолчанию текущая);
    machine — platform.machine(): AMD64 / x86_64 / arm64.
    """
    system = (system or platform.system()).lower()
    machine = (machine or platform.machine()).lower()
    available = [(n, _norm(n)) for n in names]
    if not available:
        return None

    if system.startswith("win"):
        allowed = _WINDOWS_ORDER
        suffix_ok = (".zip",)
    elif system == "darwin":
        is_arm = "arm" in machine or "aarch" in machine
        allowed = (
            ("macos-mojave-arm64", "macos-arm64", "macos-x86-64", "macos")
            if is_arm
            else ("macos-mojave-x86-64", "macos-x86-64", "macos")
        )
        suffix_ok = (".tar", ".zip")
    else:
        allowed = _LINUX_ORDER
        suffix_ok = (".tar", ".zip")

    for marker in allowed:
        for name, low in available:
            if low.endswith(suffix_ok) and marker in low:
                return name
    # запасной вариант: любой архив с «stockfish»
    for name, low in available:
        if "stockfish" in low and low.endswith((".zip", ".tar")):
            return name
    return None


def _download(url: str, dest: Path) -> None:
    with requests.get(url, stream=True, timeout=TIMEOUT) as r:
        r.raise_for_status()
        with dest.open("wb") as fh:
            for chunk in r.iter_content(chunk_size=1 << 16):
                if chunk:
                    fh.write(chunk)


def _extract_binary(archive: Path, workdir: Path) -> Path:
    """Распаковывает архив и возвращает путь к бинарнику Stockfish."""
    out = workdir / "unpacked"
    out.mkdir(parents=True, exist_ok=True)
    if archive.suffix.lower() == ".zip":
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(out)
    else:
        with tarfile.open(archive) as tf:
            tf.extractall(out)
    wanted = "stockfish.exe" if os.name == "nt" else "stockfish"
    candidates = [p for p in out.rglob("*") if p.is_file() and p.name.lower() in (wanted, "stockfish")]
    if not candidates:
        raise RuntimeError("в архиве не нашёлся бинарник Stockfish — проверь имя ассета")
    # Самый большой файл — обычно сам движок, а не README/CITATION.
    return max(candidates, key=lambda p: p.stat().st_size)


def install(force: bool = False, check_only: bool = False) -> Path | None:
    TARGET_DIR.mkdir(parents=True, exist_ok=True)
    existing = [p for p in TARGET_DIR.iterdir() if p.is_file() and os.access(p, os.X_OK)]
    if os.name == "nt":
        existing = [p for p in TARGET_DIR.iterdir() if p.suffix.lower() == ".exe"]
    if existing and not force:
        print(f"Stockfish уже на месте: {existing[0]}")
        print("Перекачать: python scripts/fetch_stockfish.py --force")
        return existing[0]

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "chesscoach-setup"}
    print("Спрашиваю GitHub Releases…")
    response = requests.get(RELEASES_API, headers=headers, timeout=TIMEOUT)
    # Явная проверка статуса: иначе лимит запросов GitHub (403) или 500
    # превращаются в невнятную ошибку JSON или «не нашёл ассет».
    response.raise_for_status()
    data = response.json()
    names = [a.get("name", "") for a in data.get("assets", [])]
    asset = pick_asset(names)
    if asset is None:
        raise SystemExit(f"Не нашёл подходящий ассет. Что было: {', '.join(names)}")
    url = next(a["browser_download_url"] for a in data["assets"] if a["name"] == asset)
    print(f"Скачиваю {asset} ({data.get('tag_name', '?')})…")

    with tempfile.TemporaryDirectory(prefix="chesscoach-sf-") as tmp:
        tmpdir = Path(tmp)
        archive = tmpdir / asset
        _download(url, archive)
        if check_only:
            print(f"Скачался бы {asset} из {url}")
            return None
        binary = _extract_binary(archive, tmpdir)
        target = TARGET_DIR / ("stockfish.exe" if os.name == "nt" else "stockfish")
        shutil.copy2(binary, target)
        if os.name != "nt":
            target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Готово: {target}")
    print("coach/config.py найдёт его сам — запускай: python -m coach.web")
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Скачать Stockfish в engines/stockfish/")
    parser.add_argument("--force", action="store_true", help="перекачать, даже если бинарник есть")
    parser.add_argument("--check", action="store_true", help="только проверить выбор ассета")
    args = parser.parse_args(argv)
    try:
        install(force=args.force, check_only=args.check)
    except requests.RequestException as exc:
        print(f"Сеть недоступна: {exc}", file=sys.stderr)
        print("Скачай архив вручную: https://github.com/official-stockfish/Stockfish/releases", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
