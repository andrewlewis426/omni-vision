"""omni-vision in its own window (no browser).

The server runs on a background thread with its own asyncio loop; the window
(pywebview: Edge WebView2 on Windows, WebKit on macOS) owns the main thread.
Closing the window stops everything.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time

log = logging.getLogger("omni_vision.desktop")


def _port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def run_windowed(cfg: dict, make, title: str = "omni-vision") -> None:
    """`make(stop)` returns the coroutine that runs the app until `stop` is set."""
    try:
        import webview
    except ImportError:
        raise SystemExit("The desktop window needs pywebview:  pip install -r requirements.txt")

    host = "127.0.0.1" if cfg["http_host"] in ("0.0.0.0", "") else cfg["http_host"]
    url = f"http://{host}:{cfg['http_port']}/"
    cfg["open_browser"] = False

    if _port_open(host, cfg["http_port"]):
        # Already running (a second double-click): just open another window on it.
        log.info("omni-vision is already running on %s; opening a window on it", url)
        webview.create_window(title, url, width=1440, height=940, min_size=(900, 600))
        webview.start()
        return

    state: dict = {"loop": None, "stop": None, "error": None}

    def server():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        state["loop"], state["stop"] = loop, asyncio.Event()
        try:
            loop.run_until_complete(make(state["stop"]))
        except Exception as e:  # noqa: BLE001 - shown in the window
            log.exception("server stopped")
            state["error"] = e
        finally:
            loop.close()

    th = threading.Thread(target=server, name="omni-vision-server", daemon=True)
    th.start()
    deadline = time.monotonic() + 20
    while not _port_open(host, cfg["http_port"]):
        if not th.is_alive() or time.monotonic() > deadline:
            err = state["error"] or "the server did not start in time"
            raise SystemExit(f"omni-vision could not start: {err}")
        time.sleep(0.1)

    win = webview.create_window(title, url, width=1440, height=940, min_size=(900, 600))

    def watch():  # close the window if the server dies on its own
        th.join()
        try:
            win.destroy()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=watch, daemon=True).start()
    webview.start()

    loop, stop = state["loop"], state["stop"]
    if loop and stop and th.is_alive():
        loop.call_soon_threadsafe(stop.set)
        th.join(timeout=10)
