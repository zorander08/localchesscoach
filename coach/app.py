"""Запуск приложения в отдельном окне (pywebview).

    python -m coach.app

Если pywebview не установлен — откроется в браузере.
"""
from __future__ import annotations

import socket
import threading
import time

import uvicorn

from . import web

HOST = "127.0.0.1"


def _free_port(start: int = 8765) -> int:
    for port in range(start, start + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((HOST, port))
                return port
            except OSError:
                continue
    raise RuntimeError("нет свободного порта")


def _serve(app, port: int) -> None:
    uvicorn.run(app, host=HOST, port=port, log_level="warning")


def _wait_ready(port: int) -> bool:
    for _ in range(300):
        try:
            with socket.create_connection((HOST, port), 0.1):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def main() -> None:
    port = _free_port()
    threading.Thread(target=_serve, args=(web.app, port), daemon=True).start()
    url = f"http://{HOST}:{port}/"
    if not _wait_ready(port):
        print("Сервер не запустился")
        return

    try:
        import webview
    except ImportError:
        webview = None

    if webview is not None:
        window = webview.create_window(
            "ChessCoach",
            url,
            width=1320,
            height=880,
            min_size=(1024, 720),
            background_color="#262421",
        )

        def _on_closed():
            try:
                web.SESSION.close()
            except Exception:
                pass

        try:
            window.events.closed += _on_closed
        except Exception:
            pass
        webview.start()
    else:
        import webbrowser

        print(f"pywebview не установлен (pip install pywebview). Открываю в браузере: {url}")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
