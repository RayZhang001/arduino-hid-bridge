#!/usr/bin/env python3
"""
Interactive live keyboard console that forwards keystrokes to the target PC
via hid-bridge and streams external CLI commands in real time.
"""

import json
import logging
import msvcrt
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler

from cli.protocol import DEFAULT_DAEMON_URL, ProtocolError, ensure_no_local_loopback

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(rich_tracebacks=True, show_path=False)],
)
logger = logging.getLogger("hid-live")
console = Console()

cli = typer.Typer(
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Live interactive keyboard forwarder via hid-bridge.",
)

EXTENDED_KEY_MAP = {
    "H": "UP",
    "P": "DOWN",
    "K": "LEFT",
    "M": "RIGHT",
    "G": "HOME",
    "O": "END",
    "I": "PAGEUP",
    "Q": "PAGEDOWN",
    "R": "INSERT",
    "S": "DELETE",
    ";": "F1",
    "<": "F2",
    "=": "F3",
    ">": "F4",
    "?": "F5",
    "@": "F6",
    "A": "F7",
    "B": "F8",
    "C": "F9",
    "D": "F10",
    "\x85": "F11",
    "\x86": "F12",
}


def post_cmd(base_url: str, payload: dict) -> dict:
    payload = {**payload, "source": "live"}
    req = urllib.request.Request(
        f"{base_url}/cmd",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_daemon(base_url: str) -> dict:
    with urllib.request.urlopen(f"{base_url}/health", timeout=2) as resp:
        return json.loads(resp.read().decode("utf-8"))


def stream_external_events(
    base_url: str, start_seq: int, stop_event: threading.Event, io_lock: threading.Lock
) -> None:
    seq = start_seq
    while not stop_event.is_set():
        try:
            url = f"{base_url}/events?since={seq}&wait=0.5"
            with urllib.request.urlopen(url, timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            for ev in data.get("events", []):
                seq = max(seq, int(ev["seq"]))
                if ev.get("source") != "live":
                    with io_lock:
                        console.print(
                            f"\n[cyan][{ev.get('source', 'CLI').upper()}][/cyan] {ev['message']}"
                        )
        except Exception:
            time.sleep(0.3)


def run_live_key_loop(
    send_fn: Callable[[dict], object],
    io_lock: threading.Lock,
) -> None:
    """Read keystrokes from the local Windows console and forward them via send_fn."""
    console.print("Live key forwarding active. External commands stream here automatically.")
    console.print(
        "Arrows/Enter/Tab/Esc/Backspace/Ctrl+C forwarded. Press [bold]Ctrl+][/bold] to exit.\n"
    )

    while True:
        ch = msvcrt.getwch()

        if ch == "\x1d":  # Ctrl+]
            with io_lock:
                console.print("\n[yellow]Exiting live console.[/yellow]")
            break

        if ch in ("\x00", "\xe0"):
            code = msvcrt.getwch()
            key_name = EXTENDED_KEY_MAP.get(code)
            if key_name:
                send_fn({"key": key_name})
                with io_lock:
                    sys.stdout.write(f"[{key_name}]")
                    sys.stdout.flush()
            continue

        if ch == "\r":
            send_fn({"key": "ENTER"})
            with io_lock:
                sys.stdout.write("\n")
                sys.stdout.flush()
        elif ch == "\t":
            send_fn({"key": "TAB"})
            with io_lock:
                sys.stdout.write("[TAB]")
                sys.stdout.flush()
        elif ch == "\x1b":
            send_fn({"key": "ESC"})
            with io_lock:
                sys.stdout.write("[ESC]")
                sys.stdout.flush()
        elif ch == "\x08":
            send_fn({"key": "BACKSPACE"})
            with io_lock:
                sys.stdout.write("\b \b")
                sys.stdout.flush()
        elif ch == "\x03":
            send_fn({"key": "CTRL_C"})
            with io_lock:
                sys.stdout.write("[CTRL_C]\n")
                sys.stdout.flush()
        elif ch >= " ":
            send_fn({"text": ch})
            with io_lock:
                sys.stdout.write(ch)
                sys.stdout.flush()


@cli.command()
def live(
    url: Annotated[
        str, typer.Option("--url", help="hid-bridge base URL.")
    ] = DEFAULT_DAEMON_URL,
    allow_loopback: Annotated[
        bool,
        typer.Option(
            "--allow-loopback",
            help="Allow live forwarding even when a Pro Micro USB HID board is plugged into this PC.",
        ),
    ] = False,
) -> None:
    try:
        ensure_no_local_loopback(allow_loopback, "hid-live")
    except ProtocolError as exc:
        logger.error("%s", exc)
        raise typer.Exit(code=2)

    try:
        health = check_daemon(url)
    except Exception as exc:
        logger.error("Cannot reach hid-bridge at %s (%s). Start hid-bridge first.", url, exc)
        raise typer.Exit(code=1)

    console.print(f"[green]Connected[/green] to hid-bridge ({url} -> {health.get('port')}).")

    io_lock = threading.Lock()
    stop_event = threading.Event()
    start_seq = int(health.get("latest_seq", 0))
    t = threading.Thread(
        target=stream_external_events,
        args=(url, start_seq, stop_event, io_lock),
        daemon=True,
    )
    t.start()

    try:
        run_live_key_loop(lambda payload: post_cmd(url, payload), io_lock)
    finally:
        stop_event.set()


if __name__ == "__main__":
    cli()
