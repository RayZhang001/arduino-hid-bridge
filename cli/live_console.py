#!/usr/bin/env python3
"""
Interactive live keyboard console that forwards keystrokes to the target PC
via hid_daemon.py and streams external CLI commands in real time.
"""

import argparse
import json
import msvcrt
import sys
import threading
import time
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8766"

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


def stream_agent_events(base_url: str, start_seq: int, stop_event: threading.Event, io_lock: threading.Lock) -> None:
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
                        sys.stdout.write(f"\n[AGENT] {ev['message']}\n")
                        sys.stdout.flush()
        except Exception:
            time.sleep(0.3)


def main() -> int:
    parser = argparse.ArgumentParser(description="Live interactive keyboard forwarder via hid_daemon.")
    parser.add_argument("--url", default=DEFAULT_URL, help=f"Daemon URL (default: {DEFAULT_URL}).")
    args = parser.parse_args()

    try:
        health = check_daemon(args.url)
    except Exception as exc:
        print(f"Cannot reach hid_daemon at {args.url} ({exc}). Start hid_daemon.py first.", file=sys.stderr)
        return 1

    print(f"Connected to hid_daemon ({args.url} -> {health.get('port')}).")
    print("Live key forwarding active. Agent commands will stream here as [AGENT] ...")
    print("Arrows/Enter/Tab/Esc/Backspace/Ctrl+C are sent to target PC. Press Ctrl+] to exit.\n")

    io_lock = threading.Lock()
    stop_event = threading.Event()
    start_seq = int(health.get("latest_seq", 0))
    t = threading.Thread(
        target=stream_agent_events,
        args=(args.url, start_seq, stop_event, io_lock),
        daemon=True,
    )
    t.start()

    try:
        while True:
            ch = msvcrt.getwch()

            # Ctrl+] (0x1d) exits cleanly
            if ch == "\x1d":
                with io_lock:
                    print("\nExiting live console.")
                break

            # Extended key prefix (arrows, F-keys, Home/End/Del)
            if ch in ("\x00", "\xe0"):
                code = msvcrt.getwch()
                key_name = EXTENDED_KEY_MAP.get(code)
                if key_name:
                    post_cmd(args.url, {"key": key_name})
                    with io_lock:
                        sys.stdout.write(f"[{key_name}]")
                        sys.stdout.flush()
                continue

            if ch == "\r":
                post_cmd(args.url, {"key": "ENTER"})
                with io_lock:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
            elif ch == "\t":
                post_cmd(args.url, {"key": "TAB"})
                with io_lock:
                    sys.stdout.write("[TAB]")
                    sys.stdout.flush()
            elif ch == "\x1b":
                post_cmd(args.url, {"key": "ESC"})
                with io_lock:
                    sys.stdout.write("[ESC]")
                    sys.stdout.flush()
            elif ch == "\x08":
                post_cmd(args.url, {"key": "BACKSPACE"})
                with io_lock:
                    sys.stdout.write("\b \b")
                    sys.stdout.flush()
            elif ch == "\x03":
                post_cmd(args.url, {"key": "CTRL_C"})
                with io_lock:
                    sys.stdout.write("[CTRL_C]\n")
                    sys.stdout.flush()
            elif ch >= " ":
                post_cmd(args.url, {"text": ch})
                with io_lock:
                    sys.stdout.write(ch)
                    sys.stdout.flush()
    finally:
        stop_event.set()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
