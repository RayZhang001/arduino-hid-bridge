#!/usr/bin/env python3
"""
FastAPI serial bridge that holds the CH340E port open so interactive sessions
and CLI calls (hid-send) can run concurrently without COM port conflicts.
"""

import asyncio
import logging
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
from cli.protocol import DEFAULT_HTTP_PORT, ProtocolError, SerialBridge, find_ch340_port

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
    text: str | None = None
    b64: bool = False
    enter: bool = False
    key: str | None = None
    keys: list[str] = []
    combo: str | None = None
    combos: list[str] = []
    delay_ms: int | None = None
    char_delay_ms: int | None = None
    source: str = "cli"


def format_event_message(req: CommandRequest) -> str:
    parts: list[str] = []
    if req.char_delay_ms is not None:
        parts.append(f"[CHAR_DELAY:{req.char_delay_ms}ms]")
    if req.raw is not None:
        parts.append(req.raw)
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


@cli.command()
def run(
    port: Annotated[
        str | None, typer.Option("--port", help="COM port (auto-detects CH340 if omitted).")
    ] = None,
    http_port: Annotated[
        int, typer.Option("--http-port", help="Local HTTP port.")
    ] = DEFAULT_HTTP_PORT,
    live: Annotated[
        bool, typer.Option("--live", "-l", help="Run interactive live key forwarding in this terminal.")
    ] = False,
) -> None:
    com_port = port or find_ch340_port()
    if not com_port:
        logger.error("Could not auto-detect CH340 COM port. Pass --port COMx.")
        raise typer.Exit(code=1)

    try:
        bridge = SerialBridge(com_port)
    except ProtocolError as exc:
        logger.error("%s", exc)
        raise typer.Exit(code=1)
    events = EventLog()
    io_lock = threading.Lock() if live else None
    app = create_app(bridge, events, io_lock=io_lock)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=http_port, log_level="warning")
    )

    logger.info("HID bridge listening on http://127.0.0.1:%d -> %s", http_port, com_port)
    try:
        if live:
            threading.Thread(target=server.run, daemon=True).start()
            run_live_key_loop(
                lambda payload: dispatch_command(
                    bridge, events, CommandRequest(**payload, source="live"), io_lock=io_lock
                ),
                io_lock,
            )
        else:
            server.run()
    except KeyboardInterrupt:
        pass
    finally:
        server.should_exit = True
        bridge.close()


if __name__ == "__main__":
    cli()
