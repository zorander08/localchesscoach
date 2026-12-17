"""Импорт базы задач Lichess Puzzle Database в локальный SQLite.

Использование: python scripts/fetch_puzzles.py [--input export.csv.zst] [--limit N]
Данные CC0: https://database.lichess.org/
"""
from __future__ import annotations
import argparse
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from coach.puzzles import DEFAULT_DB, import_csv
URL = "https://database.lichess.org/lichess_db_puzzle.csv.zst"


def download(url, dest: Path) -> Path:
    """Скачивает файл с проверкой HTTP-статуса и прогрессом (раз в 10%)."""
    request = urllib.request.Request(url, headers={"User-Agent": "ChessCoach/1.0"})
    with urllib.request.urlopen(request) as response:
        status = getattr(response, "status", 200)
        if status != 200:
            raise RuntimeError(f"сервер вернул HTTP {status}")
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        next_mark = 0.1
        with open(dest, "wb") as out:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if total:
                    share = done / total
                    if share >= next_mark:
                        print(f"  скачано {min(100, int(share * 100))}%")
                        next_mark = share + 0.1
    return dest


def main(argv=None):
    parser = argparse.ArgumentParser(description="Импортировать тактические задачи Lichess (CC0)")
    parser.add_argument("--input", type=Path, help="локальный .csv/.csv.zst файл (по умолчанию скачать базу)")
    parser.add_argument("--limit", type=int, help="ограничить число строк CSV для тестового импорта")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="путь к SQLite базе")
    args = parser.parse_args(argv)
    source = args.input
    tmp = None
    try:
        if source is None:
            tmp = tempfile.TemporaryDirectory(prefix="chesscoach-puzzles-")
            source = Path(tmp.name) / "puzzles.csv.zst"
            print("Скачиваю базу задач Lichess…")
            download(URL, source)
        if source.suffix == ".zst":
            try:
                import zstandard
                stream = zstandard.open(source, "rt", encoding="utf-8", newline="")
            except ImportError:
                if not shutil.which("zstd"):
                    raise RuntimeError("Для .zst установите `python -m pip install zstandard` или системную утилиту zstd.")
                proc = subprocess.Popen(["zstd", "-dc", str(source)], stdout=subprocess.PIPE, text=True, encoding="utf-8")
                stream = proc.stdout
            count = import_csv(stream, args.db, limit=args.limit)
            stream.close()
            if 'proc' in locals():
                code = proc.wait()
                # При --limit читатель намеренно останавливается раньше EOF;
                # zstd может завершиться SIGPIPE после закрытия stdout.
                if code != 0 and args.limit is None:
                    raise RuntimeError("Распаковка zstd завершилась с ошибкой")
        else:
            count = import_csv(source, args.db, limit=args.limit)
        print(f"Добавлено задач: {count}; база: {args.db}")
        return 0
    except Exception as exc:
        print(f"Ошибка импорта: {exc}", file=sys.stderr)
        return 1
    finally:
        if tmp:
            tmp.cleanup()

if __name__ == "__main__":
    raise SystemExit(main())
