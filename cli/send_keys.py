#!/usr/bin/env python3
"""
Send keyboard commands to the ATmega32U4 Pro Micro HID bridge over CH340E UART.
Automatically routes through hid-bridge if running, or opens the COM port directly.
"""

import base64
import binascii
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
    resolve_tcp_target,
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
    ctx: typer.Context,
    port: Annotated[
        str | None, typer.Option("--port", help="COM port (e.g. COM9). Auto-detects CH340 if omitted.")
    ] = None,
    tcp: Annotated[
        str | None,
        typer.Option("--tcp", help="Optional ESP8266 TCP bridge (HOST or HOST:PORT, default port 2323)."),
    ] = None,
    mode: Annotated[
        str | None,
        typer.Option("--mode", help="Override config.toml mode: 'ch340' or 'tcp'."),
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
        str | None, typer.Option("--text", help="Text string to type (auto-encodes control chars via B64).")
    ] = None,
    text_b64: Annotated[
        str | None,
        typer.Option("--text-b64", help="Base64-encoded UTF-8 text to type (safe for complex quoting)."),
    ] = None,
    b64: Annotated[
        bool, typer.Option("--b64", help="Force B64: wire encoding when sending --text.")
    ] = False,
    enter: Annotated[
        bool, typer.Option("--enter", help="Press ENTER after --text / --text-b64.")
    ] = False,
    key: Annotated[
        list[str] | None, typer.Option("--key", help="Special key/preset (e.g. ENTER, F4, CTRL_C).")
    ] = None,
    combo: Annotated[
        list[str] | None,
        typer.Option("--combo", help="Generic modifier combo (e.g. CTRL+ALT+DEL, ALT+F4, WIN+x)."),
    ] = None,
    media: Annotated[
        list[str] | None,
        typer.Option("--media", help="Consumer/media key (e.g. MUTE, VOL_UP, VOL_DOWN, PLAY_PAUSE, NEXT, PREV)."),
    ] = None,
    delay_ms: Annotated[
        int | None, typer.Option("--delay-ms", help="Pause on the MCU (0-10000 ms).")
    ] = None,
    char_delay: Annotated[
        int | None, typer.Option("--char-delay", help="Per-character typing delay on MCU (0-500 ms).")
    ] = None,
    file: Annotated[
        Path | None, typer.Option("--file", help="Text/script file to type line by line.")
    ] = None,
    line_delay: Annotated[
        float, typer.Option("--line-delay", help="Seconds to wait between lines in --file mode.")
    ] = 0.15,
) -> None:
    keys = key or []
    combos = combo or []
    medias = media or []

    if list_ports:
        print_ports()
        raise typer.Exit()

    if text is not None and text_b64 is not None:
        logger.error("Pass either --text or --text-b64, not both.")
        raise typer.Exit(code=2)

    if text_b64 is not None:
        try:
            text = base64.b64decode(text_b64.encode("ascii"), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError) as exc:
            logger.error("Invalid --text-b64 payload: %s", exc)
            raise typer.Exit(code=2)

    has_action = any(
        [
            ping,
            text is not None,
            keys,
            combos,
            medias,
            delay_ms is not None,
            char_delay is not None,
            file is not None,
        ]
    )
    if not has_action:
        typer.echo(ctx.get_help())
        raise typer.Exit()

    bridge: SerialBridge | None = None
    try:
        tcp_target = resolve_tcp_target(mode=mode, tcp=tcp, port=port)
    except ValueError as exc:
        logger.error("%s", exc)
        raise typer.Exit(code=2)
    explicit_override = bool(port or tcp or mode)
    use_daemon = not direct and not explicit_override and daemon_is_running(daemon_url)

    def _dispatch(payload: dict) -> dict:
        nonlocal bridge
        if use_daemon:
            return post_daemon(daemon_url, payload)
        if bridge is None:
            if tcp_target:
                bridge = SerialBridge.from_tcp(tcp_target)
            else:
                resolved_port = port or find_ch340_port()
                if not resolved_port:
                    logger.error(
                        "Could not auto-detect CH340 port. Use --list-ports and pass --port COMx (or --mode tcp / --tcp HOST:2323)."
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

        if file is not None:
            if char_delay is not None:
                _dispatch({"char_delay_ms": char_delay})
            for line in file.read_text(encoding="utf-8").splitlines():
                _dispatch({"text": line, "b64": b64, "enter": True})
                time.sleep(line_delay)
            if keys or combos or medias or delay_ms is not None:
                _dispatch({"keys": keys, "combos": combos, "medias": medias, "delay_ms": delay_ms})
            return

        payload: dict = {}
        if char_delay is not None:
            payload["char_delay_ms"] = char_delay
        if text is not None:
            payload["text"] = text
            payload["b64"] = b64
            payload["enter"] = enter
        if keys:
            payload["keys"] = keys
        if combos:
            payload["combos"] = combos
        if medias:
            payload["medias"] = medias
        if delay_ms is not None:
            payload["delay_ms"] = delay_ms
        _dispatch(payload)
    except (ProtocolError, ValueError) as exc:
        logger.error("MCU/bridge error: %s", exc)
        raise typer.Exit(code=2)
    finally:
        if bridge is not None:
            bridge.close()


if __name__ == "__main__":
    cli()
