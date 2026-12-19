#!/usr/bin/env python3
"""
FastAPI serial bridge that holds the CH340E port open so interactive sessions
and CLI calls (hid-send) can run concurrently without COM port conflicts.
"""

import asyncio
import ctypes
import logging
import signal
import sys
import threading
from collections import deque
from typing import Annotated

import typer
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from rich.console import Console
from rich.logging import RichHandler

from cli.live_console import run_live_key_loop
from cli.protocol import (
    DEFAULT_HTTP_PORT,
    ProtocolError,
    SerialBridge,
    ensure_no_local_loopback,
    find_ch340_port,
    resolve_tcp_target,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(rich_tracebacks=True, show_path=False)],
)
logger = logging.getLogger("hid-bridge")
console = Console()

cli = typer.Typer(
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Shared FastAPI serial bridge for the Arduino HID bridge.",
)


class EventLog:
    """Thread-safe ring buffer of recent keystroke events."""

    def __init__(self, maxlen: int = 500) -> None:
        self._cond = threading.Condition()
        self._events: deque[dict] = deque(maxlen=maxlen)
        self._seq = 0

    @property
    def latest_seq(self) -> int:
        with self._cond:
            return self._seq

    def append(self, source: str, message: str) -> None:
        with self._cond:
            self._seq += 1
            self._events.append({"seq": self._seq, "source": source, "message": message})
            self._cond.notify_all()

    def since(self, seq: int, wait_s: float = 0.0) -> tuple[int, list[dict]]:
        with self._cond:
            if wait_s > 0 and self._seq <= seq:
                self._cond.wait(timeout=wait_s)
            items = [e for e in self._events if e["seq"] > seq]
            return self._seq, items


class CommandRequest(BaseModel):
    raw: str | None = None
    report: str | None = None
    creport: str | None = None
    text: str | None = None
    b64: bool = False
    enter: bool = False
    key: str | None = None
    keys: list[str] = []
    combo: str | None = None
    combos: list[str] = []
    media: str | None = None
    medias: list[str] = []
    delay_ms: int | None = None
    char_delay_ms: int | None = None
    source: str = "cli"


def format_event_message(req: CommandRequest) -> str:
    parts: list[str] = []
    if req.char_delay_ms is not None:
        parts.append(f"[CHAR_DELAY:{req.char_delay_ms}ms]")
    if req.raw is not None:
        parts.append(req.raw)
    if req.report is not None:
        parts.append(f"[REPORT:{req.report}]")
    if req.creport is not None:
        parts.append(f"[CREPORT:{req.creport}]")
    if req.text is not None:
        parts.append(req.text + (" [ENTER]" if req.enter else ""))
    for key in req.keys:
        parts.append(f"[{key.upper()}]")
    if req.key:
        parts.append(f"[{req.key.upper()}]")
    for combo in req.combos:
        parts.append(f"[COMBO:{combo}]")
    if req.combo:
        parts.append(f"[COMBO:{req.combo}]")
    for media in req.medias:
        parts.append(f"[MEDIA:{media.upper()}]")
    if req.media:
        parts.append(f"[MEDIA:{req.media.upper()}]")
    if req.delay_ms is not None:
        parts.append(f"[DELAY:{req.delay_ms}ms]")
    return " ".join(parts)


def dispatch_command(
    bridge: SerialBridge,
    events: EventLog,
    req: CommandRequest,
    io_lock: threading.Lock | None = None,
) -> list[str]:
    responses = bridge.execute(req.model_dump())
    msg = format_event_message(req)
    if msg:
        events.append(req.source, msg)
        if req.source != "live":
            if io_lock is not None:
                with io_lock:
                    console.print(f"\n[cyan][{req.source.upper()}][/cyan] {msg}")
            else:
                logger.info("[%s] %s", req.source.upper(), msg)
    return responses


def create_app(
    bridge: SerialBridge,
    events: EventLog,
    io_lock: threading.Lock | None = None,
) -> FastAPI:
    app = FastAPI(title="Arduino HID Bridge Daemon", version="0.2.0")

    @app.get("/health")
    def health() -> dict:
        return {"ok": True, "port": bridge.port, "latest_seq": events.latest_seq}

    @app.get("/events")
    async def get_events(
        since: int = Query(0, ge=0),
        wait: float = Query(0.5, ge=0.0, le=5.0),
    ) -> dict:
        latest, items = await asyncio.to_thread(events.since, since, wait)
        return {"ok": True, "latest_seq": latest, "events": items}

    @app.post("/cmd")
    def post_cmd(req: CommandRequest) -> dict:
        try:
            responses = dispatch_command(bridge, events, req, io_lock=io_lock)
            return {"ok": True, "responses": responses}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except ProtocolError as exc:
            raise HTTPException(status_code=502, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    return app


def _wait_for_server_exit(
    server: uvicorn.Server,
    server_thread: threading.Thread,
) -> None:
    """Wait until uvicorn finishes or the user requests shutdown via signal/key."""
    stop_event = threading.Event()
    prev_handlers: dict[int, object] = {}

    def _on_signal(_signum: int, _frame: object) -> None:
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                prev_handlers[int(sig)] = signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    console_handler = None
    kernel32 = None
    console_check = None
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleCtrlHandler(None, False)
            handler_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

            def _win_ctrl_handler(ctrl_type: int) -> bool:
                if ctrl_type in (0, 1, 2):  # CTRL_C_EVENT, CTRL_BREAK_EVENT, CTRL_CLOSE_EVENT
                    stop_event.set()
                    return True
                return False

            console_handler = handler_type(_win_ctrl_handler)
            kernel32.SetConsoleCtrlHandler(console_handler, True)
        except Exception:
            console_handler = None

        if sys.stdin is not None and sys.stdin.isatty():
            try:
                import msvcrt

                def _poll_tty_exit() -> bool:
                    while msvcrt.kbhit():
                        ch = msvcrt.getwch()
                        if ch in ("\x00", "\xe0"):
                            if msvcrt.kbhit():
                                msvcrt.getwch()
                            continue
                        if ch in ("q", "Q", "\x1d", "\x03"):
                            return True
                    return False

                console_check = _poll_tty_exit
            except Exception:
                console_check = None

    try:
        while server_thread.is_alive() and not stop_event.is_set():
            if console_check is not None and console_check():
                stop_event.set()
                break
            stop_event.wait(timeout=0.1)
    finally:
        if kernel32 is not None and console_handler is not None:
            try:
                kernel32.SetConsoleCtrlHandler(console_handler, False)
            except Exception:
                pass
        for sig_num, handler in prev_handlers.items():
            try:
                signal.signal(sig_num, handler)
            except (ValueError, OSError):
                pass
        server.should_exit = True
        server_thread.join(timeout=1.0)
        if server_thread.is_alive():
            server.force_exit = True
            server_thread.join(timeout=0.5)


@cli.command()
def run(
    port: Annotated[
        str | None, typer.Option("--port", help="COM port (auto-detects CH340 if omitted).")
    ] = None,
    tcp: Annotated[
        str | None,
        typer.Option("--tcp", help="Optional ESP8266 TCP bridge (HOST or HOST:PORT, default port 2323)."),
    ] = None,
    mode: Annotated[
        str | None,
        typer.Option("--mode", help="Override config.toml mode: 'ch340' or 'tcp'."),
    ] = None,
    http_port: Annotated[
        int, typer.Option("--http-port", help="Local HTTP port.")
    ] = DEFAULT_HTTP_PORT,
    live: Annotated[
        bool, typer.Option("--live", "-l", help="Run interactive live key forwarding in this terminal.")
    ] = False,
    allow_loopback: Annotated[
        bool,
        typer.Option(
            "--allow-loopback",
            help="Allow --live even when a Pro Micro USB HID board is plugged into this PC.",
        ),
    ] = False,
) -> None:
    if live:
        try:
            ensure_no_local_loopback(allow_loopback, "--live")
        except ProtocolError as exc:
            logger.error("%s", exc)
            raise typer.Exit(code=2)

    try:
        tcp_target = resolve_tcp_target(mode=mode, tcp=tcp, port=port)
    except ValueError as exc:
        logger.error("%s", exc)
        raise typer.Exit(code=2)

    if tcp_target:
        try:
            bridge = SerialBridge.from_tcp(tcp_target)
        except (ProtocolError, ValueError) as exc:
            logger.error("%s", exc)
            raise typer.Exit(code=1)
        target_label = bridge.port
    else:
        com_port = port or find_ch340_port()
        if not com_port:
            logger.error("Could not auto-detect CH340 COM port. Pass --port COMx (or --tcp HOST:2323).")
            raise typer.Exit(code=1)
        try:
            bridge = SerialBridge(com_port)
        except ProtocolError as exc:
            logger.error("%s", exc)
            raise typer.Exit(code=1)
        target_label = com_port
    events = EventLog()
    io_lock = threading.Lock() if live else None
    app = create_app(bridge, events, io_lock=io_lock)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=http_port, log_level="warning")
    )
    # Run signal handling on the main thread so Ctrl+C/Break/q always stops promptly on Windows.
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    logger.info("HID bridge listening on http://127.0.0.1:%d -> %s", http_port, target_label)
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()
    try:
        if live:
            run_live_key_loop(
                lambda payload: dispatch_command(
                    bridge, events, CommandRequest(**payload, source="live"), io_lock=io_lock
                ),
                io_lock,
            )
        else:
            logger.info("Press Ctrl+C, Ctrl+], or q to stop.")
            _wait_for_server_exit(server, server_thread)
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        server_thread.join(timeout=1.0)
        if server_thread.is_alive():
            server.force_exit = True
            server_thread.join(timeout=0.5)
        bridge.close()


if __name__ == "__main__":
    cli()
