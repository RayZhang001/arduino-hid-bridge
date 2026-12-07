#!/usr/bin/env python3
"""
Send keyboard commands to the ATmega32U4 Pro Micro HID bridge over CH340E UART.
Automatically routes through hid-bridge if running, or opens the COM port directly.
"""

import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated

import serial.tools.list_ports
import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from cli.protocol import (
    DEFAULT_DAEMON_URL,
    ProtocolError,
    SerialBridge,
    estimate_http_timeout_s,
    find_ch340_port,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(rich_tracebacks=True, show_path=False)],
)
logger = logging.getLogger("hid-send")
console = Console()

cli = typer.Typer(
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Send keystrokes to the Pro Micro HID bridge via CH340E serial.",
)


def daemon_is_running(daemon_url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{daemon_url}/health", timeout=0.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def post_daemon(daemon_url: str, payload: dict) -> dict:
    payload = {**payload, "source": "cli"}
    req = urllib.request.Request(
        f"{daemon_url}/cmd",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    timeout_s = estimate_http_timeout_s(payload)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        detail = body
        try:
            detail = json.loads(body).get("detail", body)
        except Exception:
            pass
        raise ProtocolError(f"Daemon HTTP {exc.code}: {detail}") from exc


def print_ports() -> None:
    table = Table(title="Serial Ports")
    table.add_column("Port", style="cyan")
    table.add_column("Description")
    table.add_column("Hardware ID", style="dim")
    for p in serial.tools.list_ports.comports():
        table.add_row(p.device, p.description or "-", p.hwid or "-")
    console.print(table)


@cli.command()
def send(
    port: Annotated[
        str | None, typer.Option("--port", help="COM port (e.g. COM9). Auto-detects CH340 if omitted.")
    ] = None,
    daemon_url: Annotated[
        str, typer.Option("--daemon-url", help="hid-bridge URL.")
    ] = DEFAULT_DAEMON_URL,
    direct: Annotated[
        bool, typer.Option("--direct", help="Bypass hid-bridge even if running.")
    ] = False,
    list_ports: Annotated[
        bool, typer.Option("--list-ports", help="List available serial ports and exit.")
    ] = False,
    ping: Annotated[
        bool, typer.Option("--ping", help="Send PING and expect PONG.")
    ] = False,
    text: Annotated[
        str | None, typer.Option("--text", help="Text string to type.")
    ] = None,
    enter: Annotated[
        bool, typer.Option("--enter", help="Press ENTER after --text.")
    ] = False,
    key: Annotated[
        list[str] | None, typer.Option("--key", help="Special key/combo (e.g. ENTER, CTRL_C, TAB).")
    ] = None,
    file: Annotated[
        Path | None, typer.Option("--file", help="Text/script file to type line by line.")
    ] = None,
    line_delay: Annotated[
        float, typer.Option("--line-delay", help="Seconds to wait between lines in --file mode.")
    ] = 0.15,
) -> None:
    keys = key or []

    if list_ports:
        print_ports()
        raise typer.Exit()

    bridge: SerialBridge | None = None
    use_daemon = not direct and daemon_is_running(daemon_url)

    def _dispatch(payload: dict) -> dict:
        nonlocal bridge
        if use_daemon:
            return post_daemon(daemon_url, payload)
        if bridge is None:
            resolved_port = port or find_ch340_port()
            if not resolved_port:
                logger.error(
                    "Could not auto-detect serial port. Use --list-ports and pass --port COMx."
                )
                raise typer.Exit(code=1)
            bridge = SerialBridge(resolved_port)
        return {"ok": True, "responses": bridge.execute(payload)}

    try:
        if ping:
            res = _dispatch({"raw": "PING"})
            resp = (res.get("responses") or [""])[0]
            console.print(resp or "NO_RESPONSE")
            if resp != "PONG":
                raise typer.Exit(code=2)
            return

        if text is not None:
            _dispatch({"text": text, "enter": enter})

        if keys:
            _dispatch({"keys": keys})

        if file is not None:
            for line in file.read_text(encoding="utf-8").splitlines():
                _dispatch({"text": line, "enter": True})
                time.sleep(line_delay)
    except (ProtocolError, ValueError) as exc:
        logger.error("MCU/bridge error: %s", exc)
        raise typer.Exit(code=2)
    finally:
        if bridge is not None:
            bridge.close()


if __name__ == "__main__":
    cli()
