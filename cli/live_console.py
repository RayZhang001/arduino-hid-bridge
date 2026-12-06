#!/usr/bin/env python3
"""
Interactive live keyboard console that forwards keystrokes to the target PC
via hid_daemon.py and streams external CLI commands in real time.
"""

import json
import logging
import msvcrt
import sys
import threading
import time
import urllib.request
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler

DEFAULT_URL = "http://127.0.0.1:8766"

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
    help="Live interactive keyboard forwarder via hid_daemon.",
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
    "S": "DELETE",
    ";": "F1",
    "<": "F2",
    "B": "F8",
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
                        console.print(f"\n[cyan][{ev.get('source', 'CLI').upper()}][/cyan] {ev['message']}")
        except Exception:
            time.sleep(0.3)


@cli.command()
def live(
    url: Annotated[
        str, typer.Option("--url", help="hid_daemon base URL.")
    ] = DEFAULT_URL,
) -> None:
    try:
        health = check_daemon(url)
    except Exception as exc:
        logger.error("Cannot reach hid_daemon at %s (%s). Start hid-daemon first.", url, exc)
        raise typer.Exit(code=1)

    console.print(f"[green]Connected[/green] to hid_daemon ({url} -> {health.get('port')}).")
    console.print("Live key forwarding active. External commands stream here automatically.")
    console.print("Arrows/Enter/Tab/Esc/Backspace/Ctrl+C forwarded. Press [bold]Ctrl+][/bold] to exit.\n")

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
                    post_cmd(url, {"key": key_name})
                    with io_lock:
                        sys.stdout.write(f"[{key_name}]")
                        sys.stdout.flush()
                continue

            if ch == "\r":
                post_cmd(url, {"key": "ENTER"})
                with io_lock:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
            elif ch == "\t":
                post_cmd(url, {"key": "TAB"})
                with io_lock:
                    sys.stdout.write("[TAB]")
                    sys.stdout.flush()
            elif ch == "\x1b":
                post_cmd(url, {"key": "ESC"})
                with io_lock:
                    sys.stdout.write("[ESC]")
                    sys.stdout.flush()
            elif ch == "\x08":
                post_cmd(url, {"key": "BACKSPACE"})
                with io_lock:
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
            elif ch == "\x03":
                post_cmd(url, {"key": "CTRL_C"})
                with io_lock:
                    sys.stdout.write("[CTRL_C]\n")
                    sys.stdout.flush()
            elif ch >= " ":
                post_cmd(url, {"text": ch})
                with io_lock:
                    sys.stdout.write(ch)
                    sys.stdout.flush()
    finally:
        stop_event.set()


if __name__ == "__main__":
    cli()
