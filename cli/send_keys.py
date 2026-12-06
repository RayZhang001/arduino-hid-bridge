#!/usr/bin/env python3
"""
Send keyboard commands to the ATmega32U4 Pro Micro HID bridge over CH340E UART.
Automatically routes through hid_daemon if running, or opens the COM port directly.
"""

import json
import logging
import time
import urllib.request
from pathlib import Path
from typing import Annotated

import serial
import serial.tools.list_ports
import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

BAUD_RATE = 115200
MAX_TEXT_CHUNK = 200
DEFAULT_DAEMON_URL = "http://127.0.0.1:8766"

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


def find_ch340_port() -> str | None:
    """Auto-detect a CH340/USB-Serial COM port."""
    ports = list(serial.tools.list_ports.comports())
    for p in ports:
        desc = (p.description or "").lower()
        hwid = (p.hwid or "").lower()
        if "ch340" in desc or "ch341" in desc or "1a86:7523" in hwid or "1a86:5523" in hwid:
            return p.device
    if len(ports) == 1:
        return ports[0].device
    return None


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
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_cmd(ser: serial.Serial, cmd: str, timeout_s: float = 5.0) -> str:
    """Send one newline-terminated command and wait for a single-line response."""
    ser.write((cmd + "\n").encode("utf-8"))
    ser.flush()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        line = ser.readline().decode("utf-8", errors="replace").strip()
        if line:
            return line
    return ""


def send_text(ser: serial.Serial, text: str) -> None:
    """Send text in safe chunks so the 512-byte MCU buffer never overflows."""
    for i in range(0, len(text), MAX_TEXT_CHUNK):
        chunk = text[i : i + MAX_TEXT_CHUNK]
        resp = send_cmd(ser, f"TEXT:{chunk}", timeout_s=10.0)
        if resp and resp != "OK":
            raise RuntimeError(f"MCU returned {resp!r} for TEXT chunk")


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
        str, typer.Option("--daemon-url", help="hid_daemon URL.")
    ] = DEFAULT_DAEMON_URL,
    direct: Annotated[
        bool, typer.Option("--direct", help="Bypass hid_daemon even if running.")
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

    if not direct and daemon_is_running(daemon_url):
        if ping:
            res = post_daemon(daemon_url, {"raw": "PING"})
            resp = (res.get("responses") or [""])[0]
            console.print(resp or "NO_RESPONSE")
            if resp != "PONG":
                raise typer.Exit(code=2)
            return

        if text is not None:
            post_daemon(daemon_url, {"text": text, "enter": enter})

        if keys:
            post_daemon(daemon_url, {"keys": keys})

        if file is not None:
            for line in file.read_text(encoding="utf-8").splitlines():
                post_daemon(daemon_url, {"text": line, "enter": True})
                time.sleep(line_delay)
        return

    resolved_port = port or find_ch340_port()
    if not resolved_port:
        logger.error("Could not auto-detect serial port. Use --list-ports and pass --port COMx.")
        raise typer.Exit(code=1)

    with serial.Serial(resolved_port, BAUD_RATE, timeout=0.5) as ser:
        ser.reset_input_buffer()

        if ping:
            resp = send_cmd(ser, "PING")
            console.print(resp or "NO_RESPONSE")
            if resp != "PONG":
                raise typer.Exit(code=2)
            return

        if text is not None:
            send_text(ser, text)
            if enter:
                resp = send_cmd(ser, "KEY:ENTER")
                if resp and resp != "OK":
                    logger.error("MCU error: %s", resp)
                    raise typer.Exit(code=2)

        for k in keys:
            resp = send_cmd(ser, f"KEY:{k.upper()}")
            if resp and resp != "OK":
                logger.error("MCU error: %s", resp)
                raise typer.Exit(code=2)

        if file is not None:
            for line in file.read_text(encoding="utf-8").splitlines():
                if line:
                    send_text(ser, line)
                resp = send_cmd(ser, "KEY:ENTER")
                if resp and resp != "OK":
                    logger.error("MCU error: %s", resp)
                    raise typer.Exit(code=2)
                time.sleep(line_delay)


if __name__ == "__main__":
    cli()
