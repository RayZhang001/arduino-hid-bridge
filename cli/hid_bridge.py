#!/usr/bin/env python3
"""
FastAPI serial bridge that holds the CH340E port open so interactive sessions
and CLI calls (hid-send) can run concurrently without COM port conflicts.
"""

import asyncio
import logging
import threading
import time
from collections import deque
from typing import Annotated

import serial
import serial.tools.list_ports
import typer
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel
from rich.console import Console
from rich.logging import RichHandler

from cli.live_console import run_live_key_loop

BAUD_RATE = 115200
MAX_TEXT_CHUNK = 200
DEFAULT_HTTP_PORT = 8766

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


def find_ch340_port() -> str | None:
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        desc = (p.description or "").lower()
        hwid = (p.hwid or "").lower()
        if "ch340" in desc or "ch341" in desc or "1a86:7523" in hwid or "1a86:5523" in hwid:
            return p.device
    if len(ports) == 1:
        return ports[0].device
    return None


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
    enter: bool = False
    key: str | None = None
    keys: list[str] = []
    source: str = "cli"


class SerialBridge:
    """Thread-safe wrapper around the CH340E serial port."""

    def __init__(self, port: str, baud: int = BAUD_RATE) -> None:
        self.port = port
        self._lock = threading.Lock()
        self._ser = serial.Serial(port, baud, timeout=0.5)
        self._ser.reset_input_buffer()

    def send_raw(self, cmd: str, timeout_s: float = 5.0) -> str:
        with self._lock:
            self._ser.write((cmd + "\n").encode("utf-8"))
            self._ser.flush()
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline:
                line = self._ser.readline().decode("utf-8", errors="replace").strip()
                if line:
                    return line
            return ""

    def send_text(self, text: str) -> list[str]:
        responses = []
        for i in range(0, len(text), MAX_TEXT_CHUNK):
            chunk = text[i : i + MAX_TEXT_CHUNK]
            resp = self.send_raw(f"TEXT:{chunk}", timeout_s=10.0)
            responses.append(resp)
            if resp and resp != "OK":
                raise RuntimeError(f"MCU returned {resp!r} for TEXT chunk")
        return responses

    def execute(self, req: CommandRequest) -> list[str]:
        responses: list[str] = []
        if req.raw is not None:
            responses.append(self.send_raw(req.raw))
        if req.text is not None:
            responses.extend(self.send_text(req.text))
            if req.enter:
                responses.append(self.send_raw("KEY:ENTER"))
        for key in req.keys:
            responses.append(self.send_raw(f"KEY:{key.upper()}"))
        if req.key:
            responses.append(self.send_raw(f"KEY:{req.key.upper()}"))
        return responses

    def close(self) -> None:
        with self._lock:
            self._ser.close()


def format_event_message(req: CommandRequest) -> str:
    parts: list[str] = []
    if req.raw is not None:
        parts.append(req.raw)
    if req.text is not None:
        parts.append(req.text + (" [ENTER]" if req.enter else ""))
    for key in req.keys:
        parts.append(f"[{key.upper()}]")
    if req.key:
        parts.append(f"[{req.key.upper()}]")
    return " ".join(parts)


def dispatch_command(
    bridge: SerialBridge,
    events: EventLog,
    req: CommandRequest,
    io_lock: threading.Lock | None = None,
) -> list[str]:
    responses = bridge.execute(req)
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

    bridge = SerialBridge(com_port)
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
